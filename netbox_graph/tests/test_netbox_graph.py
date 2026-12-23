import uuid
from dataclasses import replace
from io import StringIO
from unittest import skipUnless
from unittest.mock import patch

from core.choices import JobStatusChoices, ObjectChangeActionChoices
from core.models import ObjectChange, ObjectType
from dcim.models import (
    Cable,
    Device,
    DeviceBay,
    DeviceRole,
    FrontPort,
    Interface,
    InterfaceTemplate,
    Manufacturer,
    PortMapping,
    PowerFeed,
    PowerOutlet,
    PowerPanel,
    PowerPort,
    Rack,
    RearPort,
    Site,
)
from django.apps import apps
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.management import CommandError, call_command
from django.db import connection, connections
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from extras.choices import CustomFieldTypeChoices
from extras.models import CustomField, Tag
from ipam.models import VLAN, FHRPGroup, FHRPGroupAssignment, IPAddress, Prefix
from netbox.search.backends import search_backend
from tenancy.models import Contact, ContactAssignment, ContactRole
from users.models import ObjectPermission
from utilities.testing import TestCase as NetBoxTestCase
from utilities.testing.utils import create_test_device
from virtualization.models import Cluster, ClusterType, VirtualMachine
from vpn.choices import TunnelTerminationRoleChoices
from vpn.models import L2VPN, L2VPNTermination, Tunnel, TunnelTermination

from netbox_graph.cache import GRAPH, Batch, Update, choose_update, read_changes
from netbox_graph.graph import build_graph
from netbox_graph.impact import Explorer, Limits, resolve_types
from netbox_graph.jobs import SinglePointsOfFailureJob, latest_result, request_run
from netbox_graph.management.commands.netbox_graph import Command
from netbox_graph.relations import EdgeClass, RelationKind, discover_relations
from netbox_graph.settings import get_settings
from netbox_graph.simulation import Simulation, State, Topology, simulate_failure, single_points_of_failure


class TestCase(NetBoxTestCase):
    """Test data is not written to the change log, so each test starts from a graph built on its own data."""

    def setUp(self):
        super().setUp()
        GRAPH.invalidate()


def log_change(obj, action: str, user) -> None:
    """Write the change log entry that NetBox writes for a change made in the UI or the API."""
    change = obj.to_objectchange(action)
    change.user = user
    change.request_id = uuid.uuid4()
    change.save()


def make_device(name: str, role_slug: str, site: Site | None = None) -> Device:
    device = create_test_device(name, site=site)
    device.role, _ = DeviceRole.objects.get_or_create(slug=role_slug, defaults={"name": role_slug})
    device.save()
    return device


def make_interface(device: Device, name: str) -> Interface:
    return Interface.objects.create(device=device, name=name, type="1000base-t")


def connect(a: Device, b: Device) -> Cable:
    """Cable a new interface of `a` to a new interface of `b`."""
    index = Interface.objects.count()  # two devices with a different number of interfaces would get the same name twice
    cable = Cable(a_terminations=[make_interface(a, f"eth{index}")], b_terminations=[make_interface(b, f"eth{index + 1}")])
    cable.save()
    return cable


def impacted_names(report, model: str) -> set[str]:
    return {impact.name for impact in report.impacted if impact.model == model}


def assign_contact(obj, name: str) -> ContactAssignment:
    role, _ = ContactRole.objects.get_or_create(slug="operational", defaults={"name": "Operational"})
    return ContactAssignment.objects.create(object=obj, contact=Contact.objects.create(name=name), role=role)


def count_queries(function) -> int:
    with CaptureQueriesContext(connection) as queries:
        function()
    return len(queries)


class RelationDiscoveryTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.device = make_device("router", "router")
        cls.interface = make_interface(cls.device, "eth0")
        IPAddress.objects.create(address="192.0.2.1/24", assigned_object=cls.interface)
        ContactAssignment.objects.create(
            object=cls.device,
            contact=Contact.objects.create(name="NOC"),
            role=ContactRole.objects.create(name="Operational", slug="operational"),
        )
        device_type = ContentType.objects.get_for_model(Device)
        field = CustomField.objects.create(name="wan_hub", type=CustomFieldTypeChoices.TYPE_OBJECT, related_object_type=device_type)
        field.object_types.add(device_type)
        cls.spoke = make_device("spoke", "router")
        cls.spoke.custom_field_data["wan_hub"] = cls.device.pk
        cls.spoke.save()

    def test_finds_the_four_storage_patterns(self):
        relations = {(r.kind, r.edge_class, str(r.obj)) for r in discover_relations(self.device)}

        self.assertIn((RelationKind.FORWARD, EdgeClass.CONTEXT, "Site 1"), relations)
        self.assertIn((RelationKind.REVERSE, EdgeClass.IMPACT, "eth0"), relations)
        self.assertIn((RelationKind.GENERIC, EdgeClass.IMPACT, "192.0.2.1/24"), relations)
        self.assertIn((RelationKind.GENERIC, EdgeClass.CONTEXT, "NOC"), relations)
        self.assertIn((RelationKind.CUSTOM_FIELD, EdgeClass.CONTEXT, "spoke"), relations)

    def test_generic_relation_on_a_component_names_the_component(self):
        ip_relation = next(r for r in discover_relations(self.device) if str(r.obj) == "192.0.2.1/24")

        self.assertEqual(ip_relation.via, self.interface)

    def test_forward_custom_field(self):
        relations = {(r.kind, str(r.obj)) for r in discover_relations(self.spoke)}

        self.assertIn((RelationKind.CUSTOM_FIELD, "router"), relations)

    def test_finds_generic_keys_from_the_model_metadata(self):
        Prefix.objects.create(prefix="198.51.100.0/24", scope=self.device.site)

        relations = {(r.kind, str(r.obj)) for r in discover_relations(self.device.site)}

        self.assertIn((RelationKind.GENERIC, "198.51.100.0/24"), relations)

    def test_finds_reverse_fields_without_an_accessor(self):
        address = IPAddress.objects.get(address="192.0.2.1/24")
        self.device.primary_ip4 = address
        self.device.save()

        relations = {(r.kind, r.label, str(r.obj)) for r in discover_relations(address)}

        self.assertIn((RelationKind.REVERSE, "device (primary ip4)", "router"), relations)

    def test_the_number_of_queries_does_not_grow_with_the_number_of_relations(self):
        before = count_queries(lambda: discover_relations(self.device))
        for index in range(5):
            IPAddress.objects.create(address=f"192.0.2.{index + 10}/24", assigned_object=make_interface(self.device, f"v{index}"))

        self.assertEqual(count_queries(lambda: discover_relations(self.device)), before)


class RedundantTopology:
    """core1 and core2 are roots; access is dual-homed to both; leaf hangs off access only."""

    @classmethod
    def setUpTestData(cls):
        cls.core1 = make_device("core1", "core-switch")
        cls.core2 = make_device("core2", "core-switch")
        cls.access = make_device("access", "access-switch")
        cls.leaf = make_device("leaf", "access-switch")
        cls.uplink1 = connect(cls.access, cls.core1)
        connect(cls.access, cls.core2)
        connect(cls.leaf, cls.access)


class RedundancyTest(RedundantTopology, TestCase):

    def test_dual_homed_device_survives_one_core(self):
        report = simulate_failure([self.core1])

        self.assertEqual(impacted_names(report, "dcim.device"), set())

    def test_dual_homed_device_survives_one_uplink(self):
        report = simulate_failure([self.uplink1])

        self.assertEqual(impacted_names(report, "dcim.device"), set())

    def test_both_cores_isolate_everything_below(self):
        report = simulate_failure([self.core1, self.core2])

        self.assertEqual(impacted_names(report, "dcim.device"), {"access", "leaf"})

    def test_single_homed_device_follows_its_uplink(self):
        report = simulate_failure([self.access])

        self.assertEqual(impacted_names(report, "dcim.device"), {"leaf"})


class ChangeImpactTest(RedundantTopology, TestCase):
    """Same topology as the failure tests: a change ignores redundancy, a failure does not."""

    def dependent_names(self, obj) -> set[str]:
        return {item.asset.name for item in Explorer().change_impact(obj).dependents if item.asset.model == "dcim.device"}

    def test_change_on_one_core_impacts_dual_homed_device(self):
        self.assertEqual(self.dependent_names(self.core1), {"access", "leaf"})

    def test_change_on_a_leaf_impacts_nothing_upstream(self):
        impact = Explorer().change_impact(self.leaf)

        self.assertEqual(impact.dependents, [])
        self.assertEqual({item.asset.name for item in impact.dependencies if item.asset.model == "dcim.device"}, {"access", "core1", "core2"})

    def test_a_device_depends_on_what_it_references(self):
        impact = Explorer().change_impact(self.leaf, Limits(target_models=frozenset({"dcim.site", "dcim.devicetype", "dcim.manufacturer"})))

        self.assertEqual({item.asset.name for item in impact.dependencies}, {"Site 1", "Device Type 1", "Manufacturer 1"})

    def test_layer_filter_follows_only_those_layers(self):
        site = self.core1.site

        everything = Explorer().change_impact(site, Limits(target_models=frozenset({"dcim.device"})))
        cabling_only = Explorer().change_impact(site, Limits(target_models=frozenset({"dcim.device"}), layers=frozenset({"physical"})))

        self.assertEqual({item.asset.name for item in everything.dependents}, {"core1", "core2", "access", "leaf"})
        self.assertEqual(cabling_only.dependents, [])

    def test_components_of_an_impacted_device_are_part_of_it(self):
        site = self.core1.site

        listed = {item.asset.model for item in Explorer().change_impact(site).dependents}
        asked = {item.asset.model for item in Explorer().change_impact(site, Limits(target_models=frozenset({"dcim.interface"}))).dependents}

        self.assertNotIn("dcim.interface", listed)
        self.assertEqual(asked, {"dcim.interface"})

    def test_impacted_asset_keeps_the_path_that_explains_it(self):
        leaf = next(item for item in Explorer().change_impact(self.core1).dependents if item.asset.name == "leaf")

        self.assertEqual([step.asset.name for step in leaf.path], ["access", "leaf"])

    def test_max_depth_stops_the_search(self):
        impact = Explorer().change_impact(self.core1, Limits(max_depth=1))

        self.assertEqual({item.asset.name for item in impact.dependents}, {"access"})

    def test_max_results_keeps_the_closest_and_says_so(self):
        impact = Explorer().change_impact(self.core1, Limits(max_results=1))

        self.assertEqual([item.asset.name for item in impact.dependents], ["access"])
        self.assertTrue(impact.dependents_truncated)

    def test_target_types_filter_the_results_not_the_search(self):
        impact = Explorer().change_impact(self.core1, Limits(target_models=frozenset({"dcim.device"})))

        self.assertEqual({item.asset.model for item in impact.dependents}, {"dcim.device"})
        self.assertEqual({item.asset.name for item in impact.dependents}, {"access", "leaf"})

    def test_path_between_dependent_objects_is_oriented(self):
        connection = Explorer().paths_between(self.leaf, self.core1)

        self.assertEqual(connection.kind, "depends")
        self.assertEqual((connection.start.name, connection.end.name), ("core1", "leaf"))

    def test_path_between_independent_objects_is_a_link(self):
        connection = Explorer().paths_between(self.core1, self.core2)

        self.assertEqual(connection.kind, "linked")
        self.assertEqual(connection.end.name, "core2")

    def test_equal_searches_list_the_paths_in_the_same_order(self):
        # Six distribution switches link the same two access switches: six paths of the same length.
        left, right = make_device("left", "access-switch"), make_device("right", "access-switch")
        for index in range(6):
            switch = make_device(f"dist{index}", "tor-switch")
            for end in (self.core1, left, right):
                connect(switch, end)
        graph = build_graph()

        answers = {Explorer(graph).paths_between(left, right).keys for _ in range(5)}

        self.assertEqual(len(answers), 1)
        self.assertEqual(len(answers.pop()), 6)

    def test_a_dependency_path_does_not_build_the_undirected_views(self):
        explorer = Explorer()

        self.assertEqual(explorer.paths_between(self.leaf, self.core1).kind, "depends")

        self.assertFalse({"linked", "referenced", "everything"} & set(vars(explorer)))

    def test_contacts_of_an_object_outside_the_curated_layers_are_listed(self):
        rack = Rack.objects.create(name="R1", site=self.core1.site)
        assign_contact(rack, "Facilities")

        impact = Explorer().change_impact(rack)

        self.assertEqual([(c.asset.name, c.reason) for c in impact.contacts], [("Facilities", "Operational contact of rack R1")])

    def test_a_custom_field_that_names_a_deleted_device_does_not_break_the_graph(self):
        old = make_device("old", "router")
        CustomField.objects.create(
            name="peer", type=CustomFieldTypeChoices.TYPE_OBJECT, related_object_type=ContentType.objects.get_for_model(Device)
        ).object_types.add(ContentType.objects.get_for_model(Device))
        self.leaf.custom_field_data["peer"] = old.pk
        self.leaf.save()
        key = f"dcim.device:{old.pk}"
        old.delete()

        explorer = Explorer()

        self.assertIn(f"{key} (missing)", {item.asset.name for item in explorer.change_impact(self.leaf).dependencies})
        self.assertEqual(impacted_names(simulate_failure([self.access], explorer.topology), "dcim.device"), {"leaf"})

    def test_a_contact_of_a_deleted_device_does_not_break_the_graph(self):
        assignment = assign_contact(self.leaf, "NOC")
        ContactAssignment.objects.filter(pk=assignment.pk).update(object_id=self.leaf.pk + 1000)

        self.assertEqual(Explorer().change_impact(self.leaf).contacts, [])

    def test_a_part_belongs_to_its_device_and_not_to_another_device_it_names(self):
        bay = DeviceBay.objects.create(device=self.core1, name="Bay 1", installed_device=self.leaf)
        field = CustomField.objects.create(
            name="peer", type=CustomFieldTypeChoices.TYPE_OBJECT, related_object_type=ContentType.objects.get_for_model(Device)
        )
        field.object_types.add(ContentType.objects.get_for_model(Interface))
        interface = make_interface(self.core1, "lo0")
        interface.custom_field_data["peer"] = self.leaf.pk
        interface.save()

        explorer = Explorer()

        self.assertEqual(explorer.asset(f"dcim.devicebay:{bay.pk}").name, "core1 Bay 1")
        self.assertEqual(explorer.asset(f"dcim.interface:{interface.pk}").name, "core1 lo0")


class WhatIfTest(RedundantTopology, TestCase):
    """Any object that can fail: a place fails its devices, a port fails its cable."""

    def test_a_site_fails_every_device_in_it(self):
        report = simulate_failure([self.core1.site])

        self.assertEqual({impact.name for impact in report.failed}, {"core1", "core2", "access", "leaf"})
        self.assertEqual({impact.reason for impact in report.failed}, {"in site Site 1"})

    def test_a_port_fails_its_cable(self):
        report = simulate_failure([Interface.objects.get(pk=self.uplink1.a_terminations[0].pk)])

        self.assertEqual([impact.key for impact in report.failed], [f"dcim.cable:{self.uplink1.pk}"])
        self.assertEqual(impacted_names(report, "dcim.device"), set())

    def test_a_port_without_a_cable_cannot_fail(self):
        with self.assertRaisesMessage(ValueError, "has no cable"):
            simulate_failure([make_interface(self.leaf, "spare")])

    def test_an_object_outside_the_curated_layers_can_fail(self):
        vlan = VLAN.objects.create(vid=10, name="users", site=self.core1.site)
        self.add_permissions("dcim.view_device", "ipam.view_vlan")

        response = self.client.get(reverse("plugins:netbox_graph:what_if"), {"objects": [f"ipam.vlan:{vlan.pk}"]})

        self.assertEqual(response.status_code, 200)
        self.assertEqual([impact.name for impact in response.context["report"].failed], [str(vlan)])

    def test_a_contact_is_drawn_with_its_own_object_only(self):
        assign_contact(self.core1.site, "Facilities")
        noc = assign_contact(self.core1, "NOC").contact
        ContactAssignment.objects.create(object=self.core2, contact=noc, role=ContactRole.objects.get(slug="operational"))

        visual = simulate_failure([self.core2]).visual

        # `core1` is out of the drawing, and `access`, its drawn neighbour, is not an object of this contact.
        linked = {edge["target"] for edge in visual["edges"] if edge["source"] == f"tenancy.contact:{noc.pk}"}
        self.assertEqual(linked, {f"dcim.device:{self.core2.pk}"})

    def test_search_keeps_the_objects_that_can_fail_when_other_types_match_too(self):
        self.add_permissions("dcim.view_manufacturer", "vpn.view_tunnel")
        tunnel = Tunnel.objects.create(name="zeta", status="active", encapsulation="gre")
        search_backend.cache([tunnel])
        search_backend.cache([Manufacturer.objects.create(name="zeta", slug="zeta")])  # NetBox lists this type first

        with patch("netbox.search.backends.MAX_RESULTS", 1):
            results = self.client.get(reverse("plugins-api:netbox_graph-api:objects"), {"q": "zeta", "failable": "true"}).json()["results"]

        self.assertEqual([result["id"] for result in results], [f"vpn.tunnel:{tunnel.pk}"])

    def test_search_offers_the_objects_that_can_fail(self):
        self.add_permissions("dcim.view_device", "dcim.view_site")
        url = reverse("plugins-api:netbox_graph-api:objects")
        # NetBox fills its search index when a transaction commits, which a test transaction never does.
        search_backend.cache([self.core1.site])
        search_backend.cache([self.core1])

        results = self.client.get(url, {"q": "1", "failable": "true"}).json()["results"]

        self.assertIn({"id": f"dcim.site:{self.core1.site.pk}", "display": "Site 1 (site)"}, [{"id": r["id"], "display": r["display"]} for r in results])
        self.assertIn(f"dcim.device:{self.core1.pk}", [r["id"] for r in results])

    def test_page_draws_healthy_neighbours_and_contacts(self):
        ContactAssignment.objects.create(
            object=self.core1,
            contact=Contact.objects.create(name="NOC"),
            role=ContactRole.objects.create(name="Operational", slug="operational"),
        )
        self.add_permissions("dcim.view_device", "tenancy.view_contact")
        url = reverse("plugins:netbox_graph:what_if")

        response = self.client.get(url, {"objects": [f"dcim.device:{self.core1.pk}"]})

        drawn = {(node["label"], node["state"]) for node in response.context["report"].visual["nodes"]}
        self.assertTrue({("core1", "failed"), ("access", "ok"), ("NOC", "notify")} <= drawn)
        self.assertContains(response, 'data-state="ok"')

    def test_page_simulates_the_selected_objects(self):
        self.add_permissions("dcim.view_device", "dcim.view_site")
        url = reverse("plugins:netbox_graph:what_if")

        response = self.client.get(url, {"objects": [f"dcim.device:{self.core1.pk}", f"dcim.device:{self.core2.pk}"]})

        self.assertEqual(response.status_code, 200)
        self.assertEqual({impact.name for impact in response.context["report"].impacted if impact.model == "dcim.device"}, {"access", "leaf"})


class TunnelPropagationTest(TestCase):
    """One hub-and-spoke tunnel (hub, spoke1, spoke2) and one peer tunnel (spoke1, spoke2)."""

    @classmethod
    def setUpTestData(cls):
        cls.hub = make_device("hub", "router")
        cls.spoke1 = make_device("spoke1", "router")
        cls.spoke2 = make_device("spoke2", "router")
        dmvpn = Tunnel.objects.create(name="dmvpn", status="active", encapsulation="ipsec-transport")
        peer = Tunnel.objects.create(name="peer", status="active", encapsulation="ipsec-tunnel")
        for device, role in ((cls.hub, "hub"), (cls.spoke1, "spoke"), (cls.spoke2, "spoke")):
            TunnelTermination.objects.create(tunnel=dmvpn, role=role, termination=make_interface(device, "Tunnel0"))
        for device in (cls.spoke1, cls.spoke2):
            TunnelTermination.objects.create(tunnel=peer, role=TunnelTerminationRoleChoices.ROLE_PEER, termination=make_interface(device, "Tunnel1"))

    def tunnel_states(self, report) -> dict[str, State]:
        return {impact.name: impact.state for impact in report.impacted if impact.model == "vpn.tunnel"}

    def test_hub_down_takes_every_spoke_down(self):
        states = self.tunnel_states(simulate_failure([self.hub]))

        self.assertEqual(states, {"dmvpn": State.DOWN})

    def dependent_names(self, obj) -> set[str]:
        return {item.asset.name for item in Explorer().change_impact(obj).dependents}

    def test_change_on_hub_reaches_every_spoke(self):
        self.assertTrue({"spoke1 Tunnel0", "spoke2 Tunnel0", "dmvpn"} <= self.dependent_names(self.hub))

    def test_change_on_spoke_reaches_the_tunnel_and_its_peer_but_not_other_spokes(self):
        names = self.dependent_names(self.spoke1)

        self.assertIn("dmvpn", names)
        self.assertIn("spoke2 Tunnel1", names)
        self.assertNotIn("spoke2 Tunnel0", names)
        self.assertNotIn("hub Tunnel0", names)

    def test_an_answer_does_not_name_a_tunnel_the_user_may_not_view(self):
        self.add_permissions("dcim.view_device", "dcim.view_interface")
        url = reverse("plugins-api:netbox_graph-api:impact")

        response = self.client.get(url, {"object": f"dcim.device:{self.hub.pk}", "types": "interface"})

        self.assertEqual({item["name"] for item in response.json()["impacted"]}, {"spoke1 Tunnel0", "spoke2 Tunnel0"})
        self.assertNotContains(response, "dmvpn")

    def test_a_termination_without_an_interface_is_left_out(self):
        tunnel = Tunnel.objects.create(name="planned", status="planned", encapsulation="gre")
        TunnelTermination.objects.create(tunnel=tunnel, role="peer", termination_type=ContentType.objects.get_for_model(Interface))

        self.assertIn("spoke1 Tunnel0", self.dependent_names(self.hub))

    def test_spoke_down_only_degrades_the_hub_tunnel(self):
        states = self.tunnel_states(simulate_failure([self.spoke1]))

        self.assertEqual(states, {"dmvpn": State.DEGRADED, "peer": State.DOWN})


class FhrpGroupTest(TestCase):
    """Two routers share the virtual IP of an FHRP group: the address belongs to the group, not to one interface."""

    def test_a_change_on_the_group_reaches_its_virtual_ip(self):
        interface = make_interface(make_device("router", "router"), "eth0")
        group = FHRPGroup.objects.create(group_id=10, protocol="vrrp2")
        FHRPGroupAssignment.objects.create(group=group, interface=interface, priority=100)
        IPAddress.objects.create(address="192.0.2.1/24", assigned_object=group)

        impact = Explorer().change_impact(group)

        self.assertIn(("ipam.ipaddress", "192.0.2.1/24", 1), {(item.asset.model, item.asset.name, item.hops) for item in impact.dependents})


class BuildQueriesTest(TestCase):
    """The build reads the database in bulk: more objects do not mean more queries."""

    @staticmethod
    def add_objects(name: str) -> None:
        site = Site.objects.create(name=name, slug=name)
        device = make_device(name, "router", site=site)
        Device.objects.create(site=site, role=device.role, device_type=device.device_type)
        vlan = VLAN.objects.create(vid=10, name=name, site=site)
        make_interface(device, "eth0").tagged_vlans.add(vlan)
        L2VPNTermination.objects.create(l2vpn=L2VPN.objects.create(name=name, slug=name, type="vxlan-evpn"), assigned_object=vlan)

    def test_the_number_of_queries_does_not_grow_with_the_network(self):
        self.add_objects("one")
        build_graph()  # fills the content type cache
        before = count_queries(build_graph)
        self.add_objects("two")
        self.add_objects("three")

        self.assertEqual(count_queries(build_graph), before)

    def test_the_build_reads_one_state_of_the_database(self):
        levels = []

        def record_isolation(_graph):
            with connection.cursor() as cursor:
                cursor.execute("SHOW transaction_isolation")
                levels.append(cursor.fetchone()[0])

        # The transaction of the test is open already, so the build runs on a connection of its own.
        test_connection = connections["default"]
        connections["default"] = own_connection = test_connection.copy()
        try:
            with patch("netbox_graph.graph._add_physical_layer", record_isolation):
                build_graph()
        finally:
            own_connection.close()
            connections["default"] = test_connection

        self.assertEqual(levels, ["repeatable read"])


class SinglePointsOfFailureTest(RedundantTopology, TestCase):
    def test_a_power_cable_does_not_make_the_network_cable_redundant(self):
        uplink = connect(make_device("leaf2", "access-switch"), self.access)
        leaf2 = Device.objects.get(name="leaf2")
        outlet, port = PowerOutlet.objects.create(device=self.access, name="out"), PowerPort.objects.create(device=leaf2, name="PSU0")
        Cable(a_terminations=[outlet], b_terminations=[port]).save()

        self.assertIn(f"dcim.cable:{uplink.pk}", {spof.key for spof in single_points_of_failure()})


class PowerTest(TestCase):
    """A switch fed by an A feed and a B feed from two panels."""

    @classmethod
    def setUpTestData(cls):
        cls.switch = make_device("switch", "core-switch")
        site = cls.switch.site
        cls.panel_a = PowerPanel.objects.create(site=site, name="Panel A")
        cls.panel_b = PowerPanel.objects.create(site=site, name="Panel B")
        for panel, port_name in ((cls.panel_a, "PSU0"), (cls.panel_b, "PSU1")):
            feed = PowerFeed.objects.create(power_panel=panel, name=f"{panel.name} feed")
            Cable(a_terminations=[feed], b_terminations=[PowerPort.objects.create(device=cls.switch, name=port_name)]).save()

    def test_one_panel_is_not_enough_to_drop_the_switch(self):
        report = simulate_failure([self.panel_a])

        self.assertEqual(impacted_names(report, "dcim.device"), set())

    def test_a_state_only_gets_worse(self):
        simulation = Simulation(Topology(build_graph()), set(), {})
        key = f"dcim.device:{self.switch.pk}"

        simulation.add(key, State.DEGRADED, "first")
        simulation.add(key, State.DOWN, "second")
        simulation.add(key, State.DEGRADED, "third")

        self.assertEqual((simulation.impacted[key].state, simulation.impacted[key].reason), (State.DOWN, "second"))

    def test_both_panels_drop_the_switch(self):
        report = simulate_failure([self.panel_a, self.panel_b])

        self.assertEqual(impacted_names(report, "dcim.device"), {"switch"})

    def test_a_failure_reason_hides_the_objects_the_user_may_not_view(self):
        self.add_permissions("dcim.view_device", "dcim.view_powerpanel")
        url = reverse("plugins-api:netbox_graph-api:failure")

        response = self.client.get(url, {"objects": [f"dcim.powerpanel:{self.panel_a.pk}", f"dcim.powerpanel:{self.panel_b.pk}"]})

        (switch,) = response.json()["impacted"]["physical"]["dcim.device"]
        self.assertEqual(switch["reason"], "no power (fed by hidden object, hidden object)")


class SinglePointsOfFailureJobTest(TestCase):
    """A switch on a single feed: the panel and the feed are single points of failure."""

    @classmethod
    def setUpTestData(cls):
        switch = make_device("switch", "core-switch")
        panel = PowerPanel.objects.create(site=switch.site, name="Panel A")
        feed = PowerFeed.objects.create(power_panel=panel, name="Feed A")
        Cable(a_terminations=[feed], b_terminations=[PowerPort.objects.create(device=switch, name="PSU0")]).save()

    def url(self) -> str:
        return reverse("plugins:netbox_graph:spof")

    def test_page_shows_the_last_run_of_the_job(self):
        self.add_permissions("dcim.view_device", "dcim.view_powerpanel", "dcim.view_powerfeed")
        self.assertEqual(self.client.get(self.url()).context["rows"], [])

        SinglePointsOfFailureJob.enqueue(immediate=True)

        names = {row.spof.name for row in self.client.get(self.url()).context["rows"]}
        self.assertEqual(names, {"Panel A", "Feed A"})

    def test_only_the_last_results_are_kept(self):
        runs = [SinglePointsOfFailureJob.enqueue(immediate=True) for _ in range(4)]
        for run in runs:
            run.refresh_from_db()

        self.assertEqual([run.data is None for run in runs], [True, True, False, False])
        self.assertEqual(latest_result()[0], runs[-1])

    def test_running_the_job_needs_the_job_permission(self):
        self.add_permissions("dcim.view_device")
        with patch.object(SinglePointsOfFailureJob, "enqueue") as enqueue:
            self.assertEqual(self.client.post(self.url()).status_code, 403)
            self.add_permissions("core.add_job")
            self.assertEqual(self.client.post(self.url()).status_code, 302)

        enqueue.assert_called_once()

    def test_a_second_request_reuses_the_waiting_run(self):
        first = request_run(self.user)

        self.assertEqual(request_run(self.user).pk, first.pk)
        self.assertEqual(SinglePointsOfFailureJob.get_jobs().filter(status=JobStatusChoices.STATUS_PENDING).count(), 1)

    def test_page_shows_a_run_that_failed_after_the_result(self):
        self.add_permissions("dcim.view_device")
        SinglePointsOfFailureJob.enqueue(immediate=True)
        failed = SinglePointsOfFailureJob.enqueue()
        failed.terminate(status=JobStatusChoices.STATUS_ERRORED, error="worker lost")

        response = self.client.get(self.url())

        self.assertEqual(response.context["failed_run"], failed)
        self.assertContains(response, "worker lost")


class ImpactAndFailureApiTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.device = make_device("router", "router")

    def get(self, name: str, params: dict):
        return self.client.get(reverse(f"plugins-api:netbox_graph-api:{name}"), params)

    def test_an_object_the_user_may_not_view_is_not_found(self):
        self.assertEqual(self.get("impact", {"object": f"dcim.device:{self.device.pk}"}).status_code, 404)

    def test_returns_the_change_impact_with_view_permission(self):
        self.add_permissions("dcim.view_device")

        response = self.get("impact", {"object": f"dcim.device:{self.device.pk}"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["source"]["name"], "router")

    def test_simulates_the_failure_of_the_objects(self):
        self.add_permissions("dcim.view_device")

        response = self.get("failure", {"objects": [f"dcim.device:{self.device.pk}"]})

        self.assertEqual(response.status_code, 200)
        self.assertEqual([impact["name"] for impact in response.json()["failed"]], ["router"])

    def test_failure_rejects_an_object_that_cannot_fail(self):
        self.add_permissions("dcim.view_manufacturer")

        response = self.get("failure", {"objects": [f"dcim.manufacturer:{self.device.device_type.manufacturer_id}"]})

        self.assertEqual(response.status_code, 400)


class DependenciesApiTest(TestCase):
    """Dependency mode over the API: the target types filter the results, not the paths."""

    @classmethod
    def setUpTestData(cls):
        cls.core = make_device("core", "core-switch")
        cls.access = make_device("access", "access-switch")
        connect(cls.access, cls.core)
        cls.address = IPAddress.objects.create(address="192.0.2.10/24", assigned_object=make_interface(cls.access, "vlan10"))

    def test_returns_only_the_target_types_with_their_paths(self):
        self.add_permissions("dcim.view_device", "dcim.view_interface", "ipam.view_ipaddress")
        url = reverse("plugins-api:netbox_graph-api:dependencies")

        response = self.client.get(url, {"source": f"dcim.device:{self.core.pk}", "types": "ipam.ipaddress"})

        self.assertEqual(response.status_code, 200)
        result = response.json()["results"]
        self.assertEqual([item["name"] for item in result], ["192.0.2.10/24"])
        self.assertEqual([step["asset"]["name"] for step in result[0]["path"]], ["access", "access vlan10", "192.0.2.10/24"])

    def test_default_max_results_applies_and_zero_lifts_it(self):
        self.add_permissions("dcim.view_device", "dcim.view_interface", "ipam.view_ipaddress")
        url = reverse("plugins-api:netbox_graph-api:dependencies")
        source = f"dcim.device:{self.core.pk}"
        config = {**settings.PLUGINS_CONFIG["netbox_graph"], "default_max_results": 1}

        with override_settings(PLUGINS_CONFIG={**settings.PLUGINS_CONFIG, "netbox_graph": config}):
            limited = self.client.get(url, {"source": source}).json()
            everything = self.client.get(url, {"source": source, "max_results": 0}).json()

        self.assertEqual((limited["count"], limited["truncated"]), (1, True))
        self.assertGreater(everything["count"], 1)
        self.assertFalse(everything["truncated"])

    def test_hides_objects_the_user_may_not_view(self):
        self.add_permissions("dcim.view_device")
        url = reverse("plugins-api:netbox_graph-api:dependencies")

        response = self.client.get(url, {"source": f"dcim.device:{self.core.pk}", "types": "ipam.ipaddress"})

        self.assertEqual(response.json()["results"], [])

    def test_hides_the_path_steps_the_user_may_not_view(self):
        self.add_permissions("dcim.view_device", "ipam.view_ipaddress")
        url = reverse("plugins-api:netbox_graph-api:dependencies")

        response = self.client.get(url, {"source": f"dcim.device:{self.core.pk}", "types": "ipam.ipaddress"})

        path = response.json()["results"][0]["path"]
        self.assertEqual([step["asset"]["name"] for step in path], ["access", "hidden object", "192.0.2.10/24"])

    def test_hides_the_port_names_of_a_device_the_user_may_not_view(self):
        permission = ObjectPermission.objects.create(name="core only", actions=["view"], constraints={"name": "core"})
        permission.object_types.add(ObjectType.objects.get_for_model(Device))
        permission.users.add(self.user)
        self.add_permissions("ipam.view_ipaddress")
        url = reverse("plugins-api:netbox_graph-api:dependencies")

        response = self.client.get(url, {"source": f"dcim.device:{self.core.pk}", "types": "ipam.ipaddress"})

        path = response.json()["results"][0]["path"]
        self.assertEqual([(step["asset"]["name"], step["label"]) for step in path[:2]], [("hidden object", ""), ("hidden object", "")])

    def test_change_impact_hides_the_path_steps_the_user_may_not_view(self):
        self.add_permissions("dcim.view_device", "ipam.view_ipaddress")
        url = reverse("plugins-api:netbox_graph-api:impact")

        response = self.client.get(url, {"object": f"dcim.device:{self.core.pk}", "types": "ipam.ipaddress"})

        path = response.json()["impacted"][0]["path"]
        self.assertEqual([step["asset"]["name"] for step in path], ["access", "hidden object", "192.0.2.10/24"])

    def test_an_ip_address_source_is_drawn(self):
        visual = Explorer().change_impact(self.address).visual

        self.assertIn(f"ipam.ipaddress:{self.address.pk}", {node["id"] for node in visual["nodes"]})

    def test_path_rejects_a_bad_number(self):
        self.add_permissions("dcim.view_device")
        url = reverse("plugins-api:netbox_graph-api:path")

        for bad in ({"max_hops": "ten"}, {"max_hops": 31}, {"max_paths": -1}, {"max_paths": 101}):
            with self.subTest(bad=bad):
                response = self.client.get(url, {"a": f"dcim.device:{self.core.pk}", "b": f"dcim.device:{self.access.pk}", **bad})

                self.assertEqual(response.status_code, 400)

    def test_impact_rejects_a_bad_limit_or_key(self):
        self.add_permissions("dcim.view_device")
        url = reverse("plugins-api:netbox_graph-api:impact")
        key = f"dcim.device:{self.core.pk}"

        for bad in ({"object": key, "max_depth": 0}, {"object": key, "max_results": -1}, {"object": "dcim.device:core"}, {"object": "core"}):
            with self.subTest(bad=bad):
                self.assertEqual(self.client.get(url, bad).status_code, 400)

    def test_search_rejects_a_bad_limit(self):
        self.add_permissions("dcim.view_device")

        response = self.client.get(reverse("plugins-api:netbox_graph-api:objects"), {"q": "core", "limit": "all"})

        self.assertEqual(response.status_code, 400)


class CommandTest(TestCase):
    def test_a_failure_that_cannot_happen_is_a_command_error(self):
        interface = make_interface(make_device("router", "router"), "eth0")

        with self.assertRaisesMessage(CommandError, "has no cable"):
            call_command("netbox_graph", f"dcim.interface:{interface.pk}", "--failure", stdout=StringIO())

    def test_an_object_is_found_by_name_before_its_id(self):
        router = make_device("router", "router")
        named_like_an_id = make_device(str(router.pk), "router")

        self.assertEqual(Command().resolve(f"device:{router.pk}"), named_like_an_id)
        self.assertEqual(Command().resolve(f"dcim.device:{named_like_an_id.pk}"), named_like_an_id)
        self.assertEqual(Command().resolve("router"), router)


class ImpactTabTest(RedundantTopology, TestCase):
    def test_type_filter_keeps_the_path_objects_in_the_graph(self):
        self.add_permissions("dcim.view_device")
        url = reverse("dcim:device_impact", kwargs={"pk": self.core1.pk})

        response = self.client.get(url, {"target_types": "dcim.device", "max_depth": 1})

        self.assertEqual(response.status_code, 200)
        impact = response.context["impact"]
        self.assertEqual([item.asset.name for item in impact.dependents], ["access"])
        self.assertEqual({node["label"] for node in impact.visual["nodes"]}, {"core1", "access"})

    def test_a_result_without_a_page_has_no_link(self):
        template = InterfaceTemplate.objects.create(device_type=self.core1.device_type, name="eth0", type="1000base-t")
        self.add_permissions("dcim.view_manufacturer", "dcim.view_interfacetemplate")
        url = reverse("dcim:manufacturer_impact", kwargs={"pk": self.core1.device_type.manufacturer_id})

        response = self.client.get(url, {"target_types": "dcim.interfacetemplate"})

        self.assertIn(template.name, [item.asset.name.split()[-1] for item in response.context["impact"].dependents])
        self.assertNotContains(response, 'href=""')

    def test_panel_rows_name_the_site(self):
        self.add_permissions("dcim.view_device")
        url = reverse("dcim:device_impact", kwargs={"pk": self.core1.pk})

        response = self.client.get(url)

        impacted = response.context["graph_sections"][0]
        self.assertEqual({(row.name, row.site) for row in impacted.rows}, {("access", self.access.site.name), ("leaf", self.leaf.site.name)})


class GraphCacheTest(RedundantTopology, TestCase):
    """The graph is built once, then follows the change log."""

    def dependents(self, obj, model: str) -> set[str]:
        with GRAPH.explorer() as explorer:
            if not explorer.contains(obj):
                return set()
            return {item.asset.name for item in explorer.change_impact(obj).dependents if item.asset.model == model}

    def test_a_logged_change_updates_the_graph_without_a_build(self):
        site = self.core1.site
        self.assertEqual(self.dependents(site, "ipam.prefix"), set())
        builds = GRAPH.builds

        prefix = Prefix.objects.create(prefix="198.51.100.0/24", scope=site)
        log_change(prefix, ObjectChangeActionChoices.ACTION_CREATE, self.user)

        self.assertEqual(self.dependents(site, "ipam.prefix"), {"198.51.100.0/24"})
        self.assertEqual(GRAPH.builds, builds)

    def test_a_logged_delete_removes_the_object(self):
        prefix = Prefix.objects.create(prefix="198.51.100.0/24", scope=self.core1.site)
        self.assertEqual(self.dependents(self.core1.site, "ipam.prefix"), {"198.51.100.0/24"})

        log_change(prefix, ObjectChangeActionChoices.ACTION_DELETE, self.user)
        prefix.delete()

        self.assertEqual(self.dependents(self.core1.site, "ipam.prefix"), set())

    def test_a_logged_tag_change_reads_the_tag_assignments_of_the_object(self):
        tag = Tag.objects.create(name="pci", slug="pci")
        self.assertEqual(self.dependents(tag, "dcim.device"), set())

        self.leaf.tags.add(tag)
        log_change(self.leaf, ObjectChangeActionChoices.ACTION_UPDATE, self.user)

        self.assertEqual(self.dependents(tag, "dcim.device"), {"leaf"})

    def test_a_logged_cable_rebuilds_the_curated_layers(self):
        self.assertEqual(self.dependents(self.core1, "dcim.device"), {"access", "leaf"})
        builds = GRAPH.builds

        cable = connect(make_device("leaf2", "access-switch"), self.access)
        log_change(cable, ObjectChangeActionChoices.ACTION_CREATE, self.user)

        self.assertEqual(self.dependents(self.core1, "dcim.device"), {"access", "leaf", "leaf2"})
        self.assertEqual(GRAPH.builds, builds)

    def test_a_change_that_commits_late_is_applied(self):
        site = self.core1.site
        self.dependents(site, "ipam.prefix")
        late = Prefix.objects.create(prefix="198.51.100.0/24", scope=site)
        log_change(late, ObjectChangeActionChoices.ACTION_CREATE, self.user)
        log_change(Prefix.objects.create(prefix="203.0.113.0/24", scope=site), ObjectChangeActionChoices.ACTION_CREATE, self.user)
        # The first change gets the lower key but commits after the second one is read.
        change = ObjectChange.objects.filter(changed_object_id=late.pk, changed_object_type=ContentType.objects.get_for_model(Prefix)).get()
        late_pk = change.pk
        change.delete()

        self.assertEqual(self.dependents(site, "ipam.prefix"), {"203.0.113.0/24"})
        change.pk = late_pk
        change.save(force_insert=True)
        self.assertEqual(self.dependents(site, "ipam.prefix"), {"198.51.100.0/24", "203.0.113.0/24"})

    def test_a_logged_rename_shows_the_new_name(self):
        prefix = Prefix.objects.create(prefix="198.51.100.0/24", scope=self.core1.site)
        self.assertEqual(self.dependents(self.core1.site, "ipam.prefix"), {"198.51.100.0/24"})

        prefix.prefix = "198.51.100.0/25"
        prefix.save()
        log_change(prefix, ObjectChangeActionChoices.ACTION_UPDATE, self.user)

        self.assertEqual(self.dependents(self.core1.site, "ipam.prefix"), {"198.51.100.0/25"})

    def test_a_logged_contact_role_rename_shows_the_new_name(self):
        role = assign_contact(self.core1, "NOC").role

        def reasons() -> list[str]:
            with GRAPH.explorer() as explorer:
                return [contact.reason for contact in explorer.change_impact(self.core1).contacts]

        self.assertEqual(reasons(), ["Operational contact of device core1"])
        role.name = "Emergency"
        role.save()
        log_change(role, ObjectChangeActionChoices.ACTION_UPDATE, self.user)

        self.assertEqual(reasons(), ["Emergency contact of device core1"])

    def test_a_change_that_fails_halfway_drops_the_graph(self):
        self.dependents(self.core1.site, "ipam.prefix")
        log_change(Prefix.objects.create(prefix="198.51.100.0/24", scope=self.core1.site), ObjectChangeActionChoices.ACTION_CREATE, self.user)
        builds = GRAPH.builds

        with patch.object(Explorer, "_derive_references", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.dependents(self.core1.site, "ipam.prefix")

        self.assertEqual(self.dependents(self.core1.site, "ipam.prefix"), {"198.51.100.0/24"})
        self.assertEqual(GRAPH.builds, builds + 1)

    def test_one_rule_chooses_how_the_graph_follows_the_change_log(self):
        settings = get_settings()
        changes = read_changes([])
        curated = replace(changes, curated=True)
        schema = replace(changes, schema=True)
        row = [(1, 1, 1, ObjectChangeActionChoices.ACTION_UPDATE)]
        cases = [
            (None, Update.FULL),
            (Batch([], changes, 0, []), Update.NONE),
            (Batch(row, changes, 1, []), Update.REFERENCES),
            (Batch(row, curated, 1, []), Update.CURATED),
            (Batch(row, schema, 1, []), Update.FULL),
            (Batch(row * (settings.graph_max_changes + 1), changes, 1, []), Update.FULL),
            (Batch(row, changes, 1, [(1, 1)] * (settings.graph_max_changes + 1)), Update.FULL),
        ]
        for batch, update in cases:
            with self.subTest(batch=batch, update=update):
                self.assertEqual(choose_update(batch, settings), update)

    def test_an_unlogged_change_waits_for_the_next_build(self):
        self.dependents(self.core1.site, "ipam.prefix")
        Prefix.objects.create(prefix="198.51.100.0/24", scope=self.core1.site)

        self.assertEqual(self.dependents(self.core1.site, "ipam.prefix"), set())
        GRAPH.invalidate()
        self.assertEqual(self.dependents(self.core1.site, "ipam.prefix"), {"198.51.100.0/24"})


class ReferencesTest(TestCase):
    """Every stored link is an edge: the holder depends on what it references."""

    @classmethod
    def setUpTestData(cls):
        cls.hub = make_device("hub", "router")
        cls.spoke = make_device("spoke", "router")
        cls.tag = Tag.objects.create(name="pci", slug="pci")
        cls.spoke.tags.add(cls.tag)
        device_type = ContentType.objects.get_for_model(Device)
        field = CustomField.objects.create(name="wan_hub", type=CustomFieldTypeChoices.TYPE_OBJECT, related_object_type=device_type)
        field.object_types.add(device_type)
        cls.spoke.custom_field_data["wan_hub"] = cls.hub.pk
        cls.spoke.save()
        cls.prefix = Prefix.objects.create(prefix="198.51.100.0/24", scope=cls.hub.site)

    def dependent_names(self, obj, model: str) -> set[str]:
        return {item.asset.name for item in Explorer().change_impact(obj).dependents if item.asset.model == model}

    def test_change_on_a_tag_impacts_the_tagged_objects(self):
        self.assertEqual(self.dependent_names(self.tag, "dcim.device"), {"spoke"})

    def test_change_on_a_device_type_impacts_its_devices(self):
        self.assertEqual(self.dependent_names(self.hub.device_type, "dcim.device"), {"hub", "spoke"})

    def test_object_custom_field_is_a_dependency(self):
        self.assertEqual(self.dependent_names(self.hub, "dcim.device"), {"spoke"})

    def test_generic_key_is_a_dependency(self):
        self.assertEqual(self.dependent_names(self.hub.site, "ipam.prefix"), {"198.51.100.0/24"})

    def test_excluded_models_stay_out(self):
        JournalEntry = apps.get_model("extras.journalentry")
        JournalEntry.objects.create(assigned_object=self.hub, comments="note")

        self.assertEqual(self.dependent_names(self.hub, "extras.journalentry"), set())

    def test_any_object_has_an_impact_tab(self):
        self.add_permissions("ipam.view_prefix", "dcim.view_site")
        url = reverse("ipam:prefix_impact", kwargs={"pk": self.prefix.pk})

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual({item.asset.name for item in response.context["impact"].dependencies}, {"Site 1"})

    def test_explorer_accepts_any_object_as_source(self):
        self.add_permissions("dcim.view_device", "dcim.view_site", "ipam.view_prefix")
        url = reverse("plugins:netbox_graph:explorer")

        response = self.client.get(url, {"mode": "dependencies", "source": f"dcim.site:{self.hub.site.pk}", "target_types": "ipam.prefix"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual([item.asset.name for item in response.context["reach"].items], ["198.51.100.0/24"])

    def test_search_offers_any_object_of_the_graph(self):
        self.add_permissions("ipam.view_prefix", "dcim.view_device")
        url = reverse("plugins-api:netbox_graph-api:objects")
        search_backend.cache([self.prefix])

        explorer = self.client.get(url, {"q": "198.51.100"}).json()["results"]
        what_if = self.client.get(url, {"q": "198.51.100", "failable": "true"}).json()["results"]

        self.assertEqual([r["id"] for r in explorer], [f"ipam.prefix:{self.prefix.pk}"])
        self.assertEqual(what_if, [])

    def port_mapping_key(self) -> str:
        rear = RearPort.objects.create(device=self.hub, name="rear", type="8p8c", positions=1)
        front = FrontPort.objects.create(device=self.hub, name="front", type="8p8c")
        return f"dcim.portmapping:{PortMapping.objects.create(front_port=front, rear_port=rear).pk}"

    def test_model_without_object_permissions_uses_its_view_permission(self):
        key = self.port_mapping_key()
        self.add_permissions("dcim.view_device", "dcim.view_portmapping")

        explorer = self.client.get(reverse("plugins:netbox_graph:explorer"), {"mode": "dependencies", "source": key, "direction": "upstream"})
        api = self.client.get(reverse("plugins-api:netbox_graph-api:impact"), {"object": key})

        self.assertEqual(explorer.status_code, 200)
        self.assertIn("hub", {item.asset.name for item in explorer.context["reach"].items})
        self.assertEqual(api.status_code, 200)

    def test_model_without_object_permissions_is_hidden_without_its_view_permission(self):
        key = self.port_mapping_key()
        self.add_permissions("dcim.view_device")

        explorer = self.client.get(reverse("plugins:netbox_graph:explorer"), {"mode": "dependencies", "source": key})
        api = self.client.get(reverse("plugins-api:netbox_graph-api:impact"), {"object": key})

        self.assertEqual(explorer.status_code, 200)
        self.assertNotIn("reach", explorer.context)
        self.assertEqual(api.status_code, 404)

    def test_api_rejects_an_unknown_layer(self):
        self.add_permissions("dcim.view_device")
        url = reverse("plugins-api:netbox_graph-api:dependencies")

        response = self.client.get(url, {"source": f"dcim.device:{self.hub.pk}", "layers": "bogus"})

        self.assertEqual(response.status_code, 400)


@skipUnless(apps.is_installed("netbox_custom_objects"), "needs the netbox-custom-objects plugin")
class CustomObjectsTest(TestCase):
    """An application custom object linked to a VM through each kind of object field."""

    @classmethod
    def setUpTestData(cls):
        from netbox_custom_objects.models import CustomObjectType, CustomObjectTypeField

        cluster = Cluster.objects.create(name="cluster", type=ClusterType.objects.create(name="vSphere", slug="vsphere"))
        cls.vms = {name: VirtualMachine.objects.create(name=name, cluster=cluster) for name in ("fk", "m2m", "generic", "generic-m2m")}
        application_type = CustomObjectType.objects.create(name="application", slug="application", verbose_name="Application")
        vm_type = ObjectType.objects.get_for_model(VirtualMachine)
        CustomObjectTypeField.objects.create(custom_object_type=application_type, name="name", type="text", primary=True)
        CustomObjectTypeField.objects.create(custom_object_type=application_type, name="host", type="object", related_object_type=vm_type)
        CustomObjectTypeField.objects.create(custom_object_type=application_type, name="servers", type="multiobject", related_object_type=vm_type)
        for name, field_type in (("frontend", "object"), ("backends", "multiobject")):
            field = CustomObjectTypeField.objects.create(custom_object_type=application_type, name=name, type=field_type, is_polymorphic=True)
            field.related_object_types.set([vm_type, ObjectType.objects.get_for_model(VLAN)])

        cls.application_type = application_type
        cls.model = application_type.get_model()
        cls.application = cls.model.objects.create(name="erp", host=cls.vms["fk"], frontend=cls.vms["generic"])
        cls.application.servers.set([cls.vms["m2m"]])
        cls.application.backends.set([cls.vms["generic-m2m"]])

    @classmethod
    def tearDownClass(cls):
        from netbox_custom_objects.models import CustomObjectType

        # The rollback drops the table but leaves the generated model registered, so it is unregistered like a deleted type.
        CustomObjectType.clear_model_cache(cls.application_type.pk, all_branches=True)
        CustomObjectType.unregister_model(cls.model)
        super().tearDownClass()

    def test_change_on_each_linked_vm_impacts_the_application(self):
        explorer = Explorer()
        relations = {}
        for name, vm in self.vms.items():
            dependents = explorer.change_impact(vm, Limits(target_models=frozenset({self.model._meta.label_lower}))).dependents
            relations[name] = [step.relation for item in dependents for step in item.path]

        self.assertEqual(relations, {"fk": ["host"], "m2m": ["servers"], "generic": ["frontend"], "generic-m2m": ["backends"]})

    def test_relations_tab_finds_each_kind_of_field_from_both_sides(self):
        from_application = {str(r.obj) for r in discover_relations(self.application)}
        to_application = {name: [r.kind for r in discover_relations(vm) if r.obj == self.application] for name, vm in self.vms.items()}

        self.assertTrue(set(self.vms) <= from_application)
        self.assertEqual(to_application, {
            "fk": [RelationKind.REVERSE],
            "m2m": [RelationKind.REVERSE],
            "generic": [RelationKind.GENERIC],
            "generic-m2m": [RelationKind.GENERIC],
        })

    def test_the_type_name_selects_custom_objects(self):
        self.assertEqual(resolve_types(["application"]), {self.model._meta.label_lower})


class ResolveTypesTest(TestCase):
    def test_accepts_labels_short_names_and_aliases(self):
        self.assertEqual(resolve_types(["vpn.tunnel", "ipaddress", "vm", ""]), {"vpn.tunnel", "ipam.ipaddress", "virtualization.virtualmachine"})

    def test_rejects_an_unknown_type(self):
        with self.assertRaisesMessage(ValueError, "unknown type 'bogus'"):
            resolve_types(["bogus"])
