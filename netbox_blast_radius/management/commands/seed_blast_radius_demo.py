from dataclasses import dataclass

from circuits.models import Circuit
from core.models import ObjectType
from dcim.choices import InterfaceModeChoices, InterfaceTypeChoices
from dcim.models import (
    Cable,
    Device,
    DeviceRole,
    DeviceType,
    Interface,
    InterfaceTemplate,
    Manufacturer,
    PowerFeed,
    PowerPanel,
    PowerPortTemplate,
    Site,
)
from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand
from django.db import models, transaction
from extras.choices import CustomFieldTypeChoices, JournalEntryKindChoices
from extras.models import CustomField, JournalEntry, Tag
from ipam.models import VLAN, IPAddress
from tenancy.models import Contact, ContactAssignment, ContactRole, Tenant
from users.models import User
from virtualization.models import Cluster, ClusterType, VirtualMachine, VMInterface
from vpn.choices import L2VPNTypeChoices, TunnelEncapsulationChoices, TunnelTerminationRoleChoices
from vpn.models import L2VPN, L2VPNTermination, Tunnel, TunnelGroup, TunnelTermination

DEMO_TAG = "blast-radius-demo"
HUB_SITE = "DM-Scranton"
PEER_SITES = ("DM-Stamford", "DM-Yonkers")
VOICE_SITES = ("DM-Scranton", "DM-Stamford", "DM-Nashua")
VOICE_VID = 200
CORE_SWITCH_FEEDS = {
    "ncsu-coreswitch1": {"PSU0": "P1-3A", "PSU1": "P2-3B"},
    "ncsu-coreswitch2": {"PSU0": "P1-4A", "PSU1": "P2-4B"},
}
NCSU_DARK_FIBERS = ("319031", "350927", "398282")
SCRANTON_HOSTS = {"dmi01-scranton-esx01": ("GigabitEthernet1/0/10", "Outlet 3"), "dmi01-scranton-esx02": ("GigabitEthernet1/0/11", "Outlet 4")}
SCRANTON_VMS = {
    "dm-erp01": "10.112.161.10/24",
    "dm-mail01": "10.112.161.11/24",
    "dm-files01": "10.112.161.12/24",
    "dm-voip01": "10.112.162.10/24",
}
PINNED_VM = ("dm-erp01", "dmi01-scranton-esx01")


@dataclass(frozen=True)
class ApplicationField:
    """A field of the `application` custom object type: one of each kind of object field."""

    name: str
    type: str
    targets: tuple[type[models.Model], ...]
    polymorphic: bool = False


APPLICATION_FIELDS = (
    ApplicationField("site", "object", (Site,)),
    ApplicationField("servers", "multiobject", (VirtualMachine,)),
    ApplicationField("frontend", "object", (VirtualMachine, Device), polymorphic=True),
    ApplicationField("backends", "multiobject", (IPAddress, VirtualMachine, VLAN), polymorphic=True),
)


class Command(BaseCommand):
    help = "Add a small, realistic set of objects on top of the demo data so every blast radius layer has content (idempotent)"

    def handle(self, *args, **options) -> None:
        self.created: list[models.Model] = []
        with transaction.atomic():
            self.tag, _ = Tag.objects.get_or_create(slug=DEMO_TAG, defaults={"name": DEMO_TAG, "color": "ff5722"})
            self.tenant = Tenant.objects.get(name="Dunder-Mifflin, Inc.")
            self.hub_router = self.router(HUB_SITE)

            self.seed_power()
            self.seed_virtualization()
            self.seed_vpn()
            self.seed_l2vpn()
            self.seed_contacts()
            self.seed_custom_field()
            self.seed_journal()
            if apps.is_installed("netbox_custom_objects"):
                self.seed_custom_objects()

        for obj in self.created:
            self.stdout.write(f"  created {obj._meta.verbose_name}: {obj}")
        self.stdout.write(self.style.SUCCESS(f"{len(self.created)} objects created"))

    #
    # Helpers
    #

    def ensure(self, model_class: type[models.Model], lookup: dict, /, **defaults) -> models.Model:
        obj = model_class.objects.filter(**lookup).first()
        if obj is not None:
            return obj
        obj = model_class(**lookup, **defaults)
        obj.full_clean()
        obj.save()
        if hasattr(obj, "tags"):
            obj.tags.add(self.tag)
        self.created.append(obj)
        return obj

    def ensure_cable(self, a_end: models.Model, b_end: models.Model) -> None:
        if a_end.cable_id or b_end.cable_id:
            if a_end.cable_id != b_end.cable_id:
                self.stderr.write(f"  skipped cable {a_end} - {b_end}: one end is already cabled elsewhere")
            return
        cable = Cable(a_terminations=[a_end], b_terminations=[b_end], status="connected")
        cable.full_clean()
        cable.save()
        cable.tags.add(self.tag)
        self.created.append(cable)

    def ensure_contact(self, obj: models.Model, contact: Contact, role_name: str) -> None:
        self.ensure(
            ContactAssignment,
            {
                "object_type": ContentType.objects.get_for_model(obj),
                "object_id": obj.pk,
                "contact": contact,
                "role": ContactRole.objects.get(name=role_name),
            },
        )

    def router(self, site_name: str) -> Device:
        return Device.objects.get(site__name=site_name, role__slug="router")

    def access_switch(self, site_name: str) -> Device:
        return Device.objects.get(site__name=site_name, role__slug="access-switch")

    def dm_sites(self) -> list[Site]:
        return list(Site.objects.filter(name__startswith="DM-", devices__role__slug="router").order_by("name"))

    #
    # Layers
    #

    def seed_power(self) -> None:
        # Campus core switches get an A feed and a B feed from two panels, so one panel can fail without impact.
        for device_name, psu_feeds in CORE_SWITCH_FEEDS.items():
            device = Device.objects.get(name=device_name)
            for psu_name, feed_name in psu_feeds.items():
                self.ensure_cable(PowerFeed.objects.get(name=feed_name), device.powerports.get(name=psu_name))

        # The HQ comms closet has a single utility feed for its PDU: one power chain with no redundancy.
        site = Site.objects.get(name=HUB_SITE)
        pdu = Device.objects.get(site=site, role__slug="pdu")
        panel = self.ensure(PowerPanel, {"site": site, "name": "Scranton Utility Panel"})
        feed = self.ensure(PowerFeed, {"power_panel": panel, "name": "Scranton Feed A"}, rack=pdu.rack, tenant=self.tenant)
        self.ensure_cable(feed, pdu.powerports.get(name="Input"))

    def seed_virtualization(self) -> None:
        site = Site.objects.get(name=HUB_SITE)
        switch = self.access_switch(HUB_SITE)
        pdu = Device.objects.get(site=site, role__slug="pdu")

        manufacturer = Manufacturer.objects.get(name="Generic")
        device_type = self.ensure(DeviceType, {"manufacturer": manufacturer, "slug": "virtualization-host-1u"}, model="Virtualization Host 1U")
        for name in ("eth0", "eth1"):
            self.ensure(InterfaceTemplate, {"device_type": device_type, "name": name}, type=InterfaceTypeChoices.TYPE_1GE_FIXED)
        self.ensure(PowerPortTemplate, {"device_type": device_type, "name": "PSU0"})
        role = self.ensure(DeviceRole, {"slug": "hypervisor"}, name="Hypervisor", color="3f51b5")

        cluster_type = self.ensure(ClusterType, {"slug": "vmware-vsphere"}, name="VMware vSphere")
        cluster = self.ensure(Cluster, {"name": "DM-Scranton-vSphere"}, type=cluster_type, scope=site, tenant=self.tenant)

        for host_name, (switch_port, outlet) in SCRANTON_HOSTS.items():
            host = self.ensure(
                Device,
                {"name": host_name, "site": site},
                device_type=device_type,
                role=role,
                rack=pdu.rack,
                tenant=self.tenant,
                cluster=cluster,
            )
            self.ensure_cable(host.interfaces.get(name="eth0"), switch.interfaces.get(name=switch_port))
            self.ensure_cable(pdu.poweroutlets.get(name=outlet), host.powerports.get(name="PSU0"))

        pinned_vm, pinned_host = PINNED_VM
        for vm_name, address in SCRANTON_VMS.items():
            device = Device.objects.get(name=pinned_host) if vm_name == pinned_vm else None
            vm = self.ensure(VirtualMachine, {"name": vm_name, "cluster": cluster}, site=site, device=device, tenant=self.tenant)
            vm_interface = self.ensure(VMInterface, {"virtual_machine": vm, "name": "eth0"})
            self.ensure_ip(address, vm_interface)

    def ensure_ip(self, address: str, interface: models.Model) -> IPAddress:
        return self.ensure(
            IPAddress,
            {"address": address, "assigned_object_type": ContentType.objects.get_for_model(interface), "assigned_object_id": interface.pk},
            tenant=self.tenant,
        )

    def tunnel_interface(self, router: Device, name: str, address: str) -> Interface:
        interface = self.ensure(Interface, {"device": router, "name": name}, type=InterfaceTypeChoices.TYPE_VIRTUAL)
        self.ensure_ip(address, interface)
        return interface

    def outside_ip(self, router: Device, index: int) -> IPAddress:
        return self.ensure_ip(f"203.0.113.{index}/24", router.interfaces.get(name="GigabitEthernet0/0/1"))

    def ensure_termination(self, tunnel: Tunnel, interface: Interface, role: str, outside_ip: IPAddress) -> None:
        self.ensure(
            TunnelTermination,
            {"termination_type": ContentType.objects.get_for_model(interface), "termination_id": interface.pk},
            tunnel=tunnel,
            role=role,
            outside_ip=outside_ip,
        )

    def seed_vpn(self) -> None:
        group = self.ensure(TunnelGroup, {"slug": "dm-wan"}, name="DM WAN")

        # One DMVPN cloud: Scranton is the hub, every other branch is a spoke.
        dmvpn = self.ensure(
            Tunnel,
            {"name": "DMVPN-DM"},
            group=group,
            status="active",
            encapsulation=TunnelEncapsulationChoices.ENCAP_IPSEC_TRANSPORT,
            tunnel_id=100,
            tenant=self.tenant,
        )
        outside_ips: dict[str, IPAddress] = {}
        for index, site in enumerate(self.dm_sites(), start=1):
            router = self.router(site.name)
            outside_ips[site.name] = self.outside_ip(router, index)
            is_hub = router == self.hub_router
            address = "10.255.0.1/24" if is_hub else f"10.255.0.{10 + index}/24"
            role = TunnelTerminationRoleChoices.ROLE_HUB if is_hub else TunnelTerminationRoleChoices.ROLE_SPOKE
            self.ensure_termination(dmvpn, self.tunnel_interface(router, "Tunnel0", address), role, outside_ips[site.name])

        # One point-to-point IPsec tunnel between two branches, with no hub.
        peer_tunnel = self.ensure(
            Tunnel,
            {"name": "Stamford-Yonkers"},
            group=group,
            status="active",
            encapsulation=TunnelEncapsulationChoices.ENCAP_IPSEC_TUNNEL,
            tunnel_id=200,
            tenant=self.tenant,
        )
        for index, site_name in enumerate(PEER_SITES, start=1):
            interface = self.tunnel_interface(self.router(site_name), "Tunnel1", f"10.255.1.{index}/30")
            self.ensure_termination(peer_tunnel, interface, TunnelTerminationRoleChoices.ROLE_PEER, outside_ips[site_name])

    def seed_l2vpn(self) -> None:
        l2vpn = self.ensure(
            L2VPN,
            {"slug": "dm-voice"},
            name="DM-Voice",
            type=L2VPNTypeChoices.TYPE_VPLS,
            status="active",
            identifier=VOICE_VID,
            tenant=self.tenant,
        )
        for site_name in VOICE_SITES:
            vlan = VLAN.objects.get(site__name=site_name, vid=VOICE_VID)
            self.ensure(
                L2VPNTermination,
                {"assigned_object_type": ContentType.objects.get_for_model(vlan), "assigned_object_id": vlan.pk},
                l2vpn=l2vpn,
            )
            # The voice VLAN is trunked on the router-to-switch link, so the VLAN depends on both devices.
            for interface in (
                self.router(site_name).interfaces.get(name="GigabitEthernet0/1/0"),
                self.access_switch(site_name).interfaces.get(name="GigabitEthernet1/0/1"),
            ):
                if interface.mode != InterfaceModeChoices.MODE_TAGGED:
                    interface.mode = InterfaceModeChoices.MODE_TAGGED
                    interface.save()
                interface.tagged_vlans.add(vlan)

    def seed_contacts(self) -> None:
        dwight = Contact.objects.get(name="Dwight Schrute")
        pam = Contact.objects.get(name="Pamela Halpert")
        michael = Contact.objects.get(name="Michael Scott")
        ncsu_noc = self.ensure(Contact, {"name": "NCSU Network Operations"}, email="noc@ncsu.example.edu")
        level3_noc = self.ensure(Contact, {"name": "Level 3 NOC"}, email="noc@level3.example.net")

        self.ensure_contact(self.hub_router, dwight, "Operational")
        self.ensure_contact(Cluster.objects.get(name="DM-Scranton-vSphere"), pam, "Administrative")
        self.ensure_contact(Tunnel.objects.get(name="DMVPN-DM"), michael, "Administrative")
        for name in CORE_SWITCH_FEEDS:
            self.ensure_contact(Device.objects.get(name=name), ncsu_noc, "Operational")
        for cid in NCSU_DARK_FIBERS:
            self.ensure_contact(Circuit.objects.get(cid=cid), ncsu_noc, "Operational")
        for circuit in Circuit.objects.filter(provider__name="Level 3"):
            self.ensure_contact(circuit, level3_noc, "Operational")

    def seed_custom_field(self) -> None:
        device_type = ContentType.objects.get_for_model(Device)
        field = self.ensure(
            CustomField,
            {"name": "wan_hub"},
            label="WAN hub",
            type=CustomFieldTypeChoices.TYPE_OBJECT,
            related_object_type=device_type,
        )
        field.object_types.add(device_type)
        for site in self.dm_sites():
            router = self.router(site.name)
            if router != self.hub_router and router.custom_field_data.get("wan_hub") != self.hub_router.pk:
                router.custom_field_data["wan_hub"] = self.hub_router.pk
                router.save()

    def seed_journal(self) -> None:
        self.ensure(
            JournalEntry,
            {
                "assigned_object_type": ContentType.objects.get_for_model(Device),
                "assigned_object_id": self.hub_router.pk,
                "comments": "PSU replaced. The comms closet still has a single utility feed.",
            },
            kind=JournalEntryKindChoices.KIND_WARNING,
            created_by=User.objects.get(username="admin"),
        )

    def seed_custom_objects(self) -> None:
        """Two applications whose links use the four kinds of custom object fields."""
        from netbox_custom_objects.models import CustomObjectType, CustomObjectTypeField

        application_type = self.ensure(
            CustomObjectType,
            {"slug": "application"},
            name="application",
            verbose_name="Application",
            verbose_name_plural="Applications",
        )
        self.ensure(CustomObjectTypeField, {"custom_object_type": application_type, "name": "name"}, type="text", primary=True)
        for spec in APPLICATION_FIELDS:
            field = self.ensure(
                CustomObjectTypeField,
                {"custom_object_type": application_type, "name": spec.name},
                type=spec.type,
                is_polymorphic=spec.polymorphic,
                related_object_type=None if spec.polymorphic else ObjectType.objects.get_for_model(spec.targets[0]),
            )
            if spec.polymorphic:
                field.related_object_types.set([ObjectType.objects.get_for_model(target) for target in spec.targets])

        application = application_type.get_model()
        site = Site.objects.get(name=HUB_SITE)
        vms = {vm.name: vm for vm in VirtualMachine.objects.filter(name__in=SCRANTON_VMS)}
        voice_vlan = VLAN.objects.get(vid=VOICE_VID, site=site)
        erp = self.ensure(application, {"name": "ERP"}, site=site, frontend=vms["dm-erp01"])
        erp.servers.set([vms["dm-erp01"], vms["dm-files01"]])
        erp.backends.set([IPAddress.objects.get(address=SCRANTON_VMS["dm-files01"]), vms["dm-mail01"]])
        voice = self.ensure(application, {"name": "Voice"}, site=site, frontend=self.hub_router)
        voice.servers.set([vms["dm-voip01"]])
        voice.backends.set([voice_vlan])
