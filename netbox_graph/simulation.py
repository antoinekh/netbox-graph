from collections import defaultdict
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from enum import Enum

import networkx as nx
from dcim.models import Cable, Device
from django.db import models
from netbox.plugins import get_plugin_config
from vpn.choices import TunnelTerminationRoleChoices

from .graph import (
    INTERFACE_MODELS,
    INTERFACE_OWNER_MODELS,
    Layer,
    Mention,
    Reason,
    build_graph,
    contacts_for,
    interface_owner,
    layer_edges,
    listing,
    node_key,
    physical_graph,
    reason_text,
)

PLUGIN_NAME = "netbox_graph"

# Objects whose failure the curated layers can follow. A tag, a tenant or a device type does not fail: a change on it
# is a change impact question.
FAILABLE_MODELS = (
    "dcim.device", "dcim.site", "dcim.location", "dcim.rack", "dcim.cable", "dcim.interface", "dcim.frontport",
    "dcim.rearport", "dcim.powerpanel", "dcim.powerfeed", "circuits.circuit", "circuits.providernetwork",
    "virtualization.cluster", "virtualization.virtualmachine", "ipam.vlan", "vpn.tunnel", "vpn.l2vpn",
)

# A place fails with every device in it, as in a power cut of a building or a room.
PLACE_DEVICE_LOOKUPS = {"dcim.site": "site", "dcim.location": "location__in", "dcim.rack": "rack"}

# A port fails as its cable: the cable is what the physical layer can cut.
PORT_MODELS = ("dcim.interface", "dcim.frontport", "dcim.rearport")


class State(str, Enum):
    FAILED = "failed"
    DOWN = "down"
    DEGRADED = "degraded"
    NOTIFY = "notify"


# Display order of the result groups: (layer, model label).
GROUPS: tuple[tuple[Layer, str], ...] = (
    (Layer.PHYSICAL, "dcim.device"),
    (Layer.PHYSICAL, "circuits.circuit"),
    (Layer.PHYSICAL, "circuits.providernetwork"),
    (Layer.POWER, "dcim.powerpanel"),
    (Layer.POWER, "dcim.powerfeed"),
    (Layer.VIRTUALIZATION, "virtualization.cluster"),
    (Layer.VIRTUALIZATION, "virtualization.virtualmachine"),
    (Layer.SERVICES, "vpn.tunnel"),
    (Layer.SERVICES, "vpn.l2vpn"),
    (Layer.SERVICES, "ipam.vlan"),
    (Layer.SERVICES, "ipam.ipaddress"),
    (Layer.CONTEXT, "tenancy.contact"),
)


@dataclass(frozen=True)
class Settings:
    root_roles: tuple[str, ...]
    root_provider_networks: bool
    root_circuit_types: tuple[str, ...]
    role_tiers: tuple[str, ...]
    reference_excluded_models: frozenset[str]
    default_max_results: int | None
    graph_max_age: int
    graph_max_changes: int
    spof_interval: int


def get_settings() -> Settings:
    return Settings(
        root_roles=tuple(get_plugin_config(PLUGIN_NAME, "root_roles")),
        root_provider_networks=get_plugin_config(PLUGIN_NAME, "root_provider_networks"),
        root_circuit_types=tuple(get_plugin_config(PLUGIN_NAME, "root_circuit_types")),
        role_tiers=tuple(get_plugin_config(PLUGIN_NAME, "role_tiers")),
        reference_excluded_models=frozenset(get_plugin_config(PLUGIN_NAME, "reference_excluded_models")),
        default_max_results=get_plugin_config(PLUGIN_NAME, "default_max_results") or None,
        graph_max_age=get_plugin_config(PLUGIN_NAME, "graph_max_age"),
        graph_max_changes=get_plugin_config(PLUGIN_NAME, "graph_max_changes"),
        spof_interval=get_plugin_config(PLUGIN_NAME, "spof_interval"),
    )


@dataclass(frozen=True)
class Impact:
    key: str
    model: str
    name: str
    url: str
    site: str
    state: State
    because: Reason

    @property
    def reason(self) -> str:
        return reason_text(self.because)


@dataclass
class ImpactReport:
    failed: list[Impact]
    impacted: list[Impact]
    visual: dict = field(default_factory=dict)

    def keys(self, model: str) -> set[str]:
        return {impact.key for impact in self.impacted if impact.model == model}

    def count(self, model: str) -> int:
        return len(self.keys(model))

    def groups(self) -> dict[Layer, dict[str, list[Impact]]]:
        by_model: dict[str, list[Impact]] = defaultdict(list)
        for impact in self.impacted:
            by_model[impact.model].append(impact)
        result: dict[Layer, dict[str, list[Impact]]] = {}
        for layer, model in GROUPS:
            if by_model.get(model):
                result.setdefault(layer, {})[model] = sorted(by_model[model], key=lambda impact: impact.name)
        return result


#
# Roots: where traffic must be able to reach
#

def find_roots(physical: nx.MultiGraph, settings: Settings) -> set[str]:
    roots = {key for key, data in physical.nodes(data=True) if data.get("role") in settings.root_roles}
    if settings.root_provider_networks:
        roots |= {key for key, data in physical.nodes(data=True) if data["model"] == "circuits.providernetwork"}
    roots |= {key for key, data in physical.nodes(data=True) if data.get("circuit_type") in settings.root_circuit_types}

    # A site that cannot reach any root uses its highest-tier devices as roots, so its devices still have a direction.
    reachable = _reachable(physical, roots)
    devices_by_site: dict[str, list[str]] = defaultdict(list)
    for key, data in physical.nodes(data=True):
        if data["model"] == "dcim.device":
            devices_by_site[data["site"]].append(key)
    for devices in devices_by_site.values():
        if reachable.intersection(devices):
            continue
        for role in settings.role_tiers:
            tier = [key for key in devices if physical.nodes[key]["role"] == role]
            if tier:
                roots.update(tier)
                break
    return roots


def _reachable(physical: nx.MultiGraph, roots: Iterable[str]) -> set[str]:
    reachable: set[str] = set()
    for root in roots:
        if root in physical and root not in reachable:
            reachable |= nx.node_connected_component(physical, root)
    return reachable


#
# Simulation
#

def simulate_failure(objects: Iterable[models.Model], graph: nx.MultiDiGraph | None = None) -> ImpactReport:
    """Fail the objects: a place fails its devices, a port fails its cable; raise ValueError when nothing can fail."""
    graph = graph if graph is not None else build_graph()
    failed_nodes: set[str] = set()
    failed_cables: dict[int, Cable] = {}
    reasons: dict[str, Reason] = {}
    for obj in objects:
        label = obj._meta.label_lower
        if isinstance(obj, Cable):
            failed_cables[obj.pk] = obj
        elif label in PLACE_DEVICE_LOOKUPS:
            lookup = PLACE_DEVICE_LOOKUPS[label]
            place = obj.get_descendants(include_self=True) if lookup.endswith("__in") else obj
            devices = [key for key in (f"dcim.device:{pk}" for pk in Device.objects.filter(**{lookup: place}).values_list("pk", flat=True)) if key in graph]
            if not devices:
                raise ValueError(f"{obj._meta.verbose_name} {obj} has no device")
            for key in devices:
                failed_nodes.add(key)
                reasons.setdefault(key, (f"in {obj._meta.verbose_name} ", Mention(node_key(obj), str(obj))))
        elif label in PORT_MODELS:
            if obj.cable is None:
                raise ValueError(f"{obj._meta.verbose_name} {obj.device} {obj} has no cable")
            failed_cables[obj.cable.pk] = obj.cable
            reasons.setdefault(f"dcim.cable:{obj.cable.pk}", ("cable of ", Mention(node_key(obj), f"{obj.device} {obj}")))
        elif node_key(obj) in graph:
            failed_nodes.add(node_key(obj))
        else:
            raise ValueError(f"{obj._meta.verbose_name} {obj} is not part of the dependency graph")
    return Simulation(graph, failed_nodes, failed_cables, reasons=reasons).run()


class Simulation:
    """One failure scenario: what goes down, layer after layer."""

    def __init__(
        self,
        graph: nx.MultiDiGraph,
        failed_nodes: set[str],
        failed_cables: dict[int, Cable],
        settings: Settings | None = None,
        reasons: dict[str, Reason] | None = None,
    ):
        self.graph = graph
        self.failed_nodes = failed_nodes
        self.failed_cables = failed_cables
        self.settings = settings or get_settings()
        self.reasons = reasons or {}
        self.impacted: dict[str, Impact] = {}

    def run(self) -> ImpactReport:
        self.physical_loss(self.power_loss())
        self.virtualization_loss()
        self.services_loss()
        self.contacts_to_notify()
        report = ImpactReport(failed=self.failed_impacts(), impacted=list(self.impacted.values()))
        report.visual = impacted_subgraph(self.graph, report)
        return report

    def mention(self, key: str) -> Mention:
        return Mention(key, self.graph.nodes[key]["name"])

    def add(self, key: str, state: State, *because: str | Mention) -> None:
        if key in self.failed_nodes or key in self.impacted:
            return
        data = self.graph.nodes[key]
        self.impacted[key] = Impact(key, data["model"], data["name"], data["url"], data.get("site", ""), state, because)

    def is_down(self, key: str) -> bool:
        return key in self.failed_nodes or (key in self.impacted and self.impacted[key].state == State.DOWN)

    def failed_impacts(self) -> list[Impact]:
        impacts = [
            Impact(key, data["model"], data["name"], data["url"], data.get("site", ""), State.FAILED, self.reasons.get(key, ("selected",)))
            for key in sorted(self.failed_nodes)
            for data in (self.graph.nodes[key],)
        ]
        impacts += [
            Impact(f"dcim.cable:{cable.pk}", "dcim.cable", f"Cable {cable}", cable.get_absolute_url(), "", State.FAILED, self.reasons.get(f"dcim.cable:{cable.pk}", ("selected",)))
            for cable in self.failed_cables.values()
        ]
        return impacts

    def edge_is_cut(self, data: dict) -> bool:
        return any(cable in self.failed_cables for cable in data.get("cables", ()))

    def power_loss(self) -> set[str]:
        """A powered object goes dark when every one of its power inputs is gone."""
        inputs: dict[str, list[tuple[str, dict]]] = defaultdict(list)
        for supplier, consumer, data in layer_edges(self.graph, Layer.POWER):
            inputs[consumer].append((supplier, data))

        dark = set(self.failed_nodes)
        changed = True
        while changed:
            changed = False
            for consumer, feeds in inputs.items():
                if consumer in dark:
                    continue
                if all(supplier in dark or self.edge_is_cut(data) for supplier, data in feeds):
                    dark.add(consumer)
                    self.add(consumer, State.DOWN, "no power (fed by ", *listing(self.mention(supplier) for supplier, _ in feeds), ")")
                    changed = True
        return dark

    def physical_loss(self, down: set[str]) -> None:
        """Objects that could reach a root before the failure and cannot anymore."""
        physical = physical_graph(self.graph)
        roots = find_roots(physical, self.settings)
        before = _reachable(physical, roots)

        physical.remove_nodes_from(down)
        physical.remove_edges_from([(u, v, k) for u, v, k, data in physical.edges(keys=True, data=True) if self.edge_is_cut(data)])
        after = _reachable(physical, roots)

        isolated = before - after - down
        for key in sorted(isolated):
            self.add(key, State.DOWN, "isolated: no path left to a root")

        # A circuit with a dead device at one end carries no traffic, so its provider must know.
        for key in physical.nodes:
            if self.graph.nodes[key]["model"] != "circuits.circuit" or key in self.impacted:
                continue
            for neighbor in physical_graph_neighbors(self.graph, key):
                if self.is_down(neighbor):
                    self.add(key, State.DEGRADED, f"{self.graph.nodes[neighbor]['verbose_name']} ", self.mention(neighbor), " at one end is down")
                    break

    def virtualization_loss(self) -> None:
        hosts: dict[str, list[str]] = defaultdict(list)
        pinned: dict[str, str] = {}
        for supplier, dependent, _ in layer_edges(self.graph, Layer.VIRTUALIZATION):
            if self.graph.nodes[dependent]["model"] == "virtualization.cluster":
                hosts[dependent].append(supplier)
            elif self.graph.nodes[supplier]["model"] == "dcim.device":
                pinned[dependent] = supplier

        for cluster, cluster_hosts in hosts.items():
            down_hosts = [host for host in cluster_hosts if self.is_down(host)]
            if not down_hosts:
                continue
            if len(down_hosts) == len(cluster_hosts):
                self.add(cluster, State.DOWN, "every host is down")
            else:
                self.add(cluster, State.DEGRADED, f"{len(down_hosts)} of {len(cluster_hosts)} hosts down: ", *listing(map(self.mention, down_hosts)))

        for supplier, vm, _ in layer_edges(self.graph, Layer.VIRTUALIZATION):
            if self.graph.nodes[vm]["model"] != "virtualization.virtualmachine":
                continue
            if vm in pinned and self.is_down(pinned[vm]):
                self.add(vm, State.DOWN, "pinned to host ", self.mention(pinned[vm]), ", which is down")
            elif self.graph.nodes[supplier]["model"] == "virtualization.cluster" and self.is_down(supplier):
                self.add(vm, State.DOWN, "cluster ", self.mention(supplier), " is down")

    def services_loss(self) -> None:
        # Interfaces go down with their device or VM; VLANs go down when every interface that carries them is down.
        for parent, interface, data in list(layer_edges(self.graph, Layer.SERVICES)):
            if data["relation"] in INTERFACE_MODELS and self.is_down(parent):
                self.add(interface, State.DOWN, self.mention(parent), " is down")

        carriers: dict[str, list[str]] = defaultdict(list)
        terminations: dict[str, list[tuple[str, dict]]] = defaultdict(list)
        for source, target, data in layer_edges(self.graph, Layer.SERVICES):
            if data["relation"] == "ipam.vlan":
                carriers[target].append(source)
            elif data["relation"] in ("vpn.tunneltermination", "vpn.l2vpntermination"):
                terminations[target].append((source, data))
            elif data["relation"] == "ipam.ipaddress" and self.is_down(source):
                self.add(target, State.DOWN, "interface ", self.endpoint(source), " is down")

        for vlan, interfaces in carriers.items():
            if all(self.is_down(interface) for interface in interfaces):
                self.add(vlan, State.DOWN, "every interface carrying it is down")

        for target, ends in terminations.items():
            if self.graph.nodes[target]["model"] == "vpn.tunnel":
                self.tunnel_loss(target, ends)
            else:
                self.l2vpn_loss(target, ends)

    def endpoint(self, key: str) -> Mention:
        """Interface name with its parent, e.g. `dmi01-akron-rtr01 Tunnel0`, or a VLAN with its site."""
        data = self.graph.nodes[key]
        if data["model"] == "ipam.vlan":
            return Mention(key, f"{data['name']} at {data['site']}")
        if data["model"] not in INTERFACE_MODELS:
            return self.mention(key)
        return Mention(key, f"{self.graph.nodes[interface_owner(self.graph, key)]['name']} {data['name']}")

    def tunnel_loss(self, tunnel: str, ends: list[tuple[str, dict]]) -> None:
        by_role: dict[str, list[str]] = defaultdict(list)
        for interface, data in ends:
            by_role[data["role"]].append(interface)
        hubs = by_role[TunnelTerminationRoleChoices.ROLE_HUB]
        spokes = by_role[TunnelTerminationRoleChoices.ROLE_SPOKE]
        peers = by_role[TunnelTerminationRoleChoices.ROLE_PEER]
        down = lambda interfaces: [self.endpoint(i) for i in interfaces if self.is_down(i)]

        if hubs and len(down(hubs)) == len(hubs):
            self.add(tunnel, State.DOWN, "hub ", *listing(down(hubs)), f" is down: all {len(spokes)} spokes cut off")
        elif peers and down(peers):
            self.add(tunnel, State.DOWN, "peer ", *listing(down(peers)), " is down")
        elif spokes and len(down(spokes)) == len(spokes):
            self.add(tunnel, State.DOWN, "every spoke is down")
        elif spokes and down(spokes):
            self.add(tunnel, State.DEGRADED, f"{len(down(spokes))} of {len(spokes)} spokes down: ", *listing(down(spokes)))

    def l2vpn_loss(self, l2vpn: str, ends: list[tuple[str, dict]]) -> None:
        lost = [self.endpoint(source) for source, _ in ends if self.is_down(source)]
        if not lost:
            return
        state = State.DOWN if len(ends) - len(lost) < 2 else State.DEGRADED
        self.add(l2vpn, state, f"{len(lost)} of {len(ends)} terminations lost: ", *listing(lost))

    def contacts_to_notify(self) -> None:
        """Contacts of every failed or impacted object, and of the sites of failed or impacted devices."""
        concerned = set(self.failed_nodes) | {key for key, impact in self.impacted.items() if impact.model != "ipam.ipaddress"}
        for contact, reason in contacts_for(self.graph, concerned).items():
            self.add(contact, State.NOTIFY, *reason)


def physical_graph_neighbors(graph: nx.MultiDiGraph, key: str) -> set[str]:
    return {
        other
        for u, v, data in [*graph.in_edges(key, data=True), *graph.out_edges(key, data=True)]
        if data["layer"] == Layer.PHYSICAL.value
        for other in (u, v)
        if other != key
    }


#
# Visualization: failed and impacted objects, plus their healthy physical neighbours
#

VISUAL_MODELS = (
    "dcim.device", "circuits.circuit", "circuits.providernetwork", "dcim.powerpanel", "dcim.powerfeed",
    "virtualization.cluster", "virtualization.virtualmachine", "vpn.tunnel", "vpn.l2vpn", "ipam.vlan", "tenancy.contact",
)


def _drawn_owners(graph: nx.MultiDiGraph, key: str, nodes: dict[str, str]) -> list[str]:
    """What a contact is linked to on the drawing: the object itself, or the drawn devices of its site."""
    if key in nodes:
        return [key]
    if graph.nodes[key]["model"] == "dcim.site":
        return [device for _, device, data in graph.out_edges(key, data=True) if data["layer"] == Layer.CONTEXT.value and device in nodes]
    owners = [p for p in graph.predecessors(key) if graph.nodes[p]["model"] in INTERFACE_OWNER_MODELS and p in nodes]
    return owners[:1]


def impacted_subgraph(graph: nx.MultiDiGraph, report: ImpactReport) -> dict:
    states = {impact.key: impact.state.value for impact in report.impacted}
    states.update({impact.key: State.FAILED.value for impact in report.failed if impact.key in graph})
    for cable in (impact for impact in report.failed if impact.model == "dcim.cable"):
        cable_pk = int(cable.key.split(":")[1])
        for u, v, data in graph.edges(data=True):
            if cable_pk in data.get("cables", ()):
                states.setdefault(u, "ok")
                states.setdefault(v, "ok")
    for key in list(states):
        for neighbor in physical_graph_neighbors(graph, key):
            states.setdefault(neighbor, "ok")

    def visual_owner(key: str) -> str:
        # Interfaces are drawn as their device or VM, so a tunnel links straight to the routers.
        return interface_owner(graph, key) if graph.nodes[key]["model"] in INTERFACE_MODELS else key

    def draws(key: str) -> bool:
        # A power feed with nothing plugged in only clutters the drawing.
        if graph.nodes[key]["model"] == "dcim.powerfeed":
            return any(data["layer"] == Layer.POWER.value for _, _, data in graph.out_edges(key, data=True))
        return graph.nodes[key]["model"] in VISUAL_MODELS

    nodes = {key: state for key, state in states.items() if draws(key)}
    edges: set[tuple[str, str, str]] = set()
    for u, v, data in graph.edges(data=True):
        # The drawing shows how a failure spreads, which only the curated layers model, and who to notify.
        if data["layer"] == Layer.REFERENCES.value or (data["layer"] == Layer.CONTEXT.value and u not in nodes):
            continue
        for b in _drawn_owners(graph, v, nodes) if data["layer"] == Layer.CONTEXT.value else [visual_owner(v)]:
            a = visual_owner(u)
            if a != b and a in nodes and b in nodes:
                edges.add((a, b, data["layer"]))
    return {
        "nodes": [
            {
                "id": key,
                "label": graph.nodes[key]["name"],
                "type": graph.nodes[key]["verbose_name"],
                "model": graph.nodes[key]["model"],
                "state": state,
                "url": graph.nodes[key]["url"],
            }
            for key, state in nodes.items()
        ],
        "edges": [{"source": a, "target": b, "layer": layer} for a, b, layer in sorted(edges)],
    }


#
# Single points of failure
#

@dataclass
class SinglePointOfFailure:
    key: str
    model: str
    name: str
    url: str
    site: str
    kind: str
    report: ImpactReport

    @property
    def impacted_devices(self) -> int:
        return self.report.count("dcim.device")

    @property
    def impacted_vms(self) -> int:
        return self.report.count("virtualization.virtualmachine")

    @property
    def impacted_services(self) -> int:
        return self.report.count("vpn.tunnel") + self.report.count("vpn.l2vpn")


def _impact_to_data(impact: Impact) -> dict:
    return {**asdict(impact), "state": impact.state.value}


def _impact_from_data(data: dict) -> Impact:
    because = tuple(part if isinstance(part, str) else Mention(**part) for part in data["because"])
    return Impact(**{**data, "state": State(data["state"]), "because": because})


def spof_to_data(spof: SinglePointOfFailure) -> dict:
    """JSON for a background job result; the drawing is left out, the page does not show it."""
    return {
        "key": spof.key, "model": spof.model, "name": spof.name, "url": spof.url, "site": spof.site, "kind": spof.kind,
        "failed": [_impact_to_data(impact) for impact in spof.report.failed],
        "impacted": [_impact_to_data(impact) for impact in spof.report.impacted],
    }


def spof_from_data(data: dict) -> SinglePointOfFailure:
    report = ImpactReport(
        failed=[_impact_from_data(impact) for impact in data["failed"]],
        impacted=[_impact_from_data(impact) for impact in data["impacted"]],
    )
    return SinglePointOfFailure(data["key"], data["model"], data["name"], data["url"], data["site"], data["kind"], report)


def single_points_of_failure(graph: nx.MultiDiGraph | None = None) -> list[SinglePointOfFailure]:
    """Articulation points of the cabling, single cables on a bridge, and power objects with no redundancy."""
    graph = graph if graph is not None else build_graph()
    settings = get_settings()
    physical = nx.Graph(physical_graph(graph))

    candidates: list[tuple[str, str]] = [(key, "articulation point") for key in nx.articulation_points(physical)]
    candidates += [
        (key, "power")
        for key, data in graph.nodes(data=True)
        if data["model"] in ("dcim.powerpanel", "dcim.powerfeed")
        or (data["model"] == "dcim.device" and any(d["layer"] == Layer.POWER.value for _, _, d in graph.out_edges(key, data=True)))
    ]

    results: list[SinglePointOfFailure] = []
    for key, kind in candidates:
        report = Simulation(graph, {key}, {}, settings).run()
        if report.count("dcim.device"):
            data = graph.nodes[key]
            results.append(SinglePointOfFailure(key, data["model"], data["name"], data["url"], data.get("site", ""), kind, report))

    for cable in _single_cable_bridges(graph, physical):
        report = Simulation(graph, set(), {cable.pk: cable}, settings).run()
        if report.count("dcim.device"):
            site = cable.terminations.first()._site
            results.append(SinglePointOfFailure(f"dcim.cable:{cable.pk}", "dcim.cable", f"Cable {cable}", cable.get_absolute_url(), site.name if site else "", "single cable", report))

    return sorted(results, key=lambda spof: (-spof.impacted_devices, spof.name))


def _single_cable_bridges(graph: nx.MultiDiGraph, physical: nx.Graph) -> list[Cable]:
    bridges = set(map(frozenset, nx.bridges(physical)))
    cable_pks: set[int] = set()
    for u, v, data in layer_edges(graph, Layer.PHYSICAL):
        if frozenset((u, v)) in bridges and graph.number_of_edges(u, v) + graph.number_of_edges(v, u) == 1 and len(data["cables"]) == 1:
            cable_pks.add(data["cables"][0])
    return list(Cable.objects.filter(pk__in=cable_pks))
