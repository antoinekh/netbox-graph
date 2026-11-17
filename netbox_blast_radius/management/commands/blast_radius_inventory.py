from collections import Counter

from circuits.models import Circuit, CircuitTermination
from dcim.models import Cable, CablePath, Device, PowerFeed, PowerOutlet, PowerPanel, PowerPort
from django.core.management.base import BaseCommand
from extras.choices import CustomFieldTypeChoices
from extras.models import CustomField
from ipam.models import IPAddress
from tenancy.models import ContactAssignment
from virtualization.models import Cluster, VirtualMachine
from vpn.models import L2VPN, L2VPNTermination, Tunnel, TunnelTermination


class Command(BaseCommand):
    help = "Print what the demo data contains, layer by layer, to check what the blast radius can show"

    def section(self, title: str) -> None:
        self.stdout.write(self.style.MIGRATE_HEADING(f"\n{title}"))

    def counter(self, label: str, counts: Counter) -> None:
        self.stdout.write(f"  {label}:")
        for key, count in counts.most_common():
            self.stdout.write(f"    {count:4}  {key}")

    def handle(self, *args, **options) -> None:
        self.section("Devices")
        devices = Device.objects.select_related("role", "site")
        self.stdout.write(f"  total: {devices.count()}")
        self.counter("per role", Counter(d.role.slug for d in devices))
        self.counter("per site", Counter(d.site.name for d in devices))

        self.section("Cables and paths")
        paths = CablePath.objects.all()
        self.stdout.write(f"  cables: {Cable.objects.count()}")
        self.stdout.write(f"  cable paths: {paths.count()}, complete: {paths.filter(is_complete=True).count()}")
        self.stdout.write(f"  circuit terminations with a cable: {CircuitTermination.objects.filter(cable__isnull=False).count()}")

        self.section("Power")
        self.stdout.write(f"  panels: {PowerPanel.objects.count()}, feeds: {PowerFeed.objects.count()}")
        self.stdout.write(f"  feeds with a cable: {PowerFeed.objects.filter(cable__isnull=False).count()}")
        self.stdout.write(f"  power ports: {PowerPort.objects.count()}, with a cable: {PowerPort.objects.filter(cable__isnull=False).count()}")
        self.stdout.write(f"  power outlets: {PowerOutlet.objects.count()}, with a cable: {PowerOutlet.objects.filter(cable__isnull=False).count()}")
        pdus = Device.objects.filter(power_outlet_count__gt=0)
        self.stdout.write(f"  devices with power outlets (PDUs): {pdus.count()}")

        self.section("Virtualization")
        self.stdout.write(f"  clusters: {Cluster.objects.count()}, with host devices: {Cluster.objects.filter(devices__isnull=False).distinct().count()}")
        self.stdout.write(f"  VMs: {VirtualMachine.objects.count()}, pinned to a device: {VirtualMachine.objects.filter(device__isnull=False).count()}")

        self.section("VPN")
        self.stdout.write(f"  tunnels: {Tunnel.objects.count()}, terminations: {TunnelTermination.objects.count()}")
        self.counter("tunnel termination roles", Counter(TunnelTermination.objects.values_list("role", flat=True)))
        self.stdout.write(f"  L2VPNs: {L2VPN.objects.count()}, terminations: {L2VPNTermination.objects.count()}")

        self.section("IPAM")
        ips = IPAddress.objects.all()
        self.stdout.write(f"  IP addresses: {ips.count()}, assigned: {ips.filter(assigned_object_id__isnull=False).count()}")

        self.section("Circuits")
        self.stdout.write(f"  circuits: {Circuit.objects.count()}, terminations: {CircuitTermination.objects.count()}")

        self.section("Contacts")
        assignments = ContactAssignment.objects.select_related("object_type")
        self.stdout.write(f"  contact assignments: {assignments.count()}")
        self.counter("per object type", Counter(str(a.object_type) for a in assignments))

        self.section("Custom fields")
        object_fields = CustomField.objects.filter(
            type__in=(CustomFieldTypeChoices.TYPE_OBJECT, CustomFieldTypeChoices.TYPE_MULTIOBJECT)
        )
        self.stdout.write(f"  custom fields: {CustomField.objects.count()}, object/multi-object: {object_fields.count()}")
        for field in object_fields:
            self.stdout.write(f"    {field.name} ({field.type}) -> {field.related_object_type}")
