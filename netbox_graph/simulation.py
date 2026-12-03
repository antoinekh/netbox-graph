from collections import defaultdict, deque
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from enum import Enum

from dcim.models import Cable, Device
from django.db import models
from vpn.choices import TunnelTerminationRoleChoices

from .graph import (
    INTERFACE_MODELS,
    INTERFACE_OWNER_MODELS,
    Layer,
    Mention,
    Reason,
    Role,
    build_graph,
    contacts_for,
    edges_by_layer,
    find_roots,
    interface_owner,
    listing,
    node_key,
    physical_graph,
    reachable_from,
    reason_text,
)
from .keyed import KeyedGraph, without_cycle_collection
from .settings import Settings, get_settings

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


# Within one simulation, the state of an object can only get worse: a degraded object can still go down, never back.
# A failed object is not in this table: it stays failed.
SEVERITY = {State.NOTIFY: 0, State.DEGRADED: 1, State.DOWN: 2}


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


class Topology:
    """What a failure simulation reads from the graph, gathered once per graph.

    A simulation then visits only the objects next to what is down, instead of every edge of the graph: the single
    points of failure run one simulation per candidate, so a scan per simulation grows with the square of the network.
    """

    @without_cycle_collection
    def __init__(self, graph: KeyedGraph, settings: Settings | None = None):
        self.graph = graph
        edges = edges_by_layer(graph)
        self.physical = physical_graph(graph, edges[Layer.PHYSICAL])
        self.roots = find_roots(self.physical, settings or get_settings())
        self.reachable = reachable_from(self.physical, self.roots)

        self.cable_edges: dict[int, list[tuple[str, str, int]]] = defaultdict(list)
        self.cable_ends: dict[int, set[str]] = defaultdict(set)
        for edge, u, v, data in self.physical.indexed_edges():
            for cable in data.get("cables", ()):
                self.cable_edges[cable].append((u, v, edge))
                self.cable_ends[cable] |= {u, v}

        self.power_inputs: dict[str, list[tuple[str, tuple[int, ...]]]] = defaultdict(list)
        self.power_outputs: dict[str, list[str]] = defaultdict(list)
        self.cable_consumers: dict[int, list[str]] = defaultdict(list)
        for supplier, consumer, data in edges[Layer.POWER]:
            cables = data.get("cables", ())
            self.power_inputs[consumer].append((supplier, cables))
            self.power_outputs[supplier].append(consumer)
            for cable in cables:
                self.cable_consumers[cable].append(consumer)
                self.cable_ends[cable] |= {supplier, consumer}

        self.cluster_hosts: dict[str, list[str]] = defaultdict(list)
        self.host_clusters: dict[str, list[str]] = defaultdict(list)
        self.cluster_vms: dict[str, list[str]] = defaultdict(list)
        self.host_vms: dict[str, list[str]] = defaultdict(list)
        self.vm_cluster: dict[str, str] = {}
        self.pinned: dict[str, str] = {}
        for supplier, dependent, _ in edges[Layer.VIRTUALIZATION]:
            if graph.node(dependent)["model"] == "virtualization.cluster":
                self.cluster_hosts[dependent].append(supplier)
                self.host_clusters[supplier].append(dependent)
            elif graph.node(supplier)["model"] == "dcim.device":
                self.pinned[dependent] = supplier
                self.host_vms[supplier].append(dependent)
            else:
                self.vm_cluster[dependent] = supplier
                self.cluster_vms[supplier].append(dependent)

        self.owner_interfaces: dict[str, list[str]] = defaultdict(list)
        self.interface_addresses: dict[str, list[str]] = defaultdict(list)
        self.interface_vlans: dict[str, list[str]] = defaultdict(list)
        self.vlan_carriers: dict[str, list[str]] = defaultdict(list)
        self.terminations: dict[str, list[tuple[str, dict]]] = defaultdict(list)
        self.terminated: dict[str, list[str]] = defaultdict(list)
        for source, target, data in edges[Layer.SERVICES]:
            relation = data["relation"]
            if relation in INTERFACE_MODELS:
                self.owner_interfaces[source].append(target)
            elif relation == "ipam.vlan":
                self.vlan_carriers[target].append(source)
                self.interface_vlans[source].append(target)
            elif relation in ("vpn.tunneltermination", "vpn.l2vpntermination"):
                self.terminations[target].append((source, data))
                self.terminated[source].append(target)
            elif relation == "ipam.ipaddress":
                self.interface_addresses[source].append(target)


#
# Simulation
#

def simulate_failure(objects: Iterable[models.Model], topology: Topology | None = None) -> ImpactReport:
    """Fail the objects: a place fails its devices, a port fails its cable; raise ValueError when nothing can fail."""
    topology = topology if topology is not None else Topology(build_graph())
    graph = topology.graph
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
    report = Simulation(topology, failed_nodes, failed_cables, reasons=reasons).run()
    report.visual = impacted_subgraph(topology, report)
    return report


class Simulation:
    """One failure scenario: what goes down, layer after layer."""

    def __init__(
        self,
        topology: Topology,
        failed_nodes: set[str],
        failed_cables: dict[int, Cable],
        reasons: dict[str, Reason] | None = None,
    ):
        self.topology = topology
        self.graph = topology.graph
        self.failed_nodes = failed_nodes
        self.failed_cables = failed_cables
        self.reasons = reasons or {}
        self.impacted: dict[str, Impact] = {}

    def run(self) -> ImpactReport:
        self.physical_loss(self.power_loss())
        self.virtualization_loss()
        self.services_loss()
        self.contacts_to_notify()
        return ImpactReport(failed=self.failed_impacts(), impacted=list(self.impacted.values()))

    def mention(self, key: str) -> Mention:
        return Mention(key, self.graph.node(key)["name"])

    def add(self, key: str, state: State, *because: str | Mention) -> None:
        """The only writer of a state: an object that failed is left as it is, and a state only moves to a worse one."""
        current = self.impacted.get(key)
        if key in self.failed_nodes or (current is not None and SEVERITY[current.state] >= SEVERITY[state]):
            return
        data = self.graph.node(key)
        self.impacted[key] = Impact(key, data["model"], data["name"], data["url"], data.get("site", ""), state, because)

    def is_down(self, key: str) -> bool:
        return key in self.failed_nodes or (key in self.impacted and self.impacted[key].state == State.DOWN)

    def down(self) -> list[str]:
        return sorted(self.failed_nodes | {key for key, impact in self.impacted.items() if impact.state == State.DOWN})

    def failed_impacts(self) -> list[Impact]:
        impacts = [
            Impact(key, data["model"], data["name"], data["url"], data.get("site", ""), State.FAILED, self.reasons.get(key, ("selected",)))
            for key in sorted(self.failed_nodes)
            for data in (self.graph.node(key),)
        ]
        impacts += [
            Impact(f"dcim.cable:{cable.pk}", "dcim.cable", f"Cable {cable}", cable.get_absolute_url(), "", State.FAILED, self.reasons.get(f"dcim.cable:{cable.pk}", ("selected",)))
            for cable in self.failed_cables.values()
        ]
        return impacts

    def is_cut(self, cables: tuple[int, ...]) -> bool:
        return any(cable in self.failed_cables for cable in cables)

    def power_loss(self) -> set[str]:
        """A powered object goes dark when every one of its power inputs is gone: failed supplier or cut cable."""
        topology = self.topology
        dark = set(self.failed_nodes)
        # Only an object fed by a dark supplier or through a cut cable can lose its power.
        pending = [consumer for key in dark for consumer in topology.power_outputs.get(key, ())]
        pending += [consumer for cable in self.failed_cables for consumer in topology.cable_consumers.get(cable, ())]
        while pending:
            consumer = pending.pop()
            inputs = topology.power_inputs[consumer]
            if consumer in dark or not all(supplier in dark or self.is_cut(cables) for supplier, cables in inputs):
                continue
            dark.add(consumer)
            self.add(consumer, State.DOWN, "no power (fed by ", *listing(self.mention(supplier) for supplier, _ in inputs), ")")
            pending += topology.power_outputs.get(consumer, ())
        return dark

    def physical_loss(self, down: set[str]) -> None:
        """Objects that could reach a root before the failure and cannot anymore."""
        topology = self.topology
        cut = [edge for cable in self.failed_cables for edge in topology.cable_edges.get(cable, ())]
        if not cut and not any(key in topology.physical for key in down):
            return
        isolated = self.isolated(down, cut)
        for key in sorted(isolated):
            self.add(key, State.DOWN, "isolated: no path left to a root")

        # A circuit with a dead device at one end carries no traffic, so its provider must know.
        ends = sorted(key for key in down | isolated | {end for u, v, _ in cut for end in (u, v)} if key in topology.physical)
        circuits = {circuit for key in ends for circuit in topology.physical.neighbors(key) if self.graph.node(circuit)["model"] == "circuits.circuit"}
        for circuit in sorted(circuits - down):
            if neighbor := next((n for n in sorted(topology.physical.neighbors(circuit)) if self.is_down(n)), None):
                self.add(circuit, State.DEGRADED, f"{self.graph.node(neighbor)['verbose_name']} ", self.mention(neighbor), " at one end is down")

    def isolated(self, down: set[str], cut: list[tuple[str, str, int]]) -> set[str]:
        """What reached a root before and no longer does.

        Only what sat next to a failed object or a cut cable can lose its path, so the search starts there and stops at
        the first root it meets, instead of walking the whole cabling from every root.
        """
        topology = self.topology
        cut_edges = {edge for _, _, edge in cut}

        def remaining(node: str) -> list[str]:
            return [other for edge, other in topology.physical.incident(node) if edge not in cut_edges and other not in down]

        starts = {neighbor for key in down if key in topology.physical for neighbor in topology.physical.neighbors(key)}
        starts |= {end for u, v, _ in cut for end in (u, v)}
        safe: set[str] = set()
        isolated: set[str] = set()
        for start in sorted(starts - down):
            if start in safe or start in isolated or start not in topology.reachable:
                continue
            component, queue, rooted = {start}, deque([start]), start in topology.roots
            while queue and not rooted:
                for neighbor in remaining(queue.popleft()):
                    if neighbor in topology.roots or neighbor in safe:
                        rooted = True
                        break
                    if neighbor not in component:
                        component.add(neighbor)
                        queue.append(neighbor)
            if rooted:
                safe |= component
            else:
                isolated |= component
        return isolated

    def virtualization_loss(self) -> None:
        topology = self.topology
        for cluster in sorted({cluster for host in self.down() for cluster in topology.host_clusters.get(host, ())}):
            hosts = topology.cluster_hosts[cluster]
            down_hosts = [host for host in hosts if self.is_down(host)]
            if len(down_hosts) == len(hosts):
                self.add(cluster, State.DOWN, "every host is down")
            else:
                self.add(cluster, State.DEGRADED, f"{len(down_hosts)} of {len(hosts)} hosts down: ", *listing(map(self.mention, down_hosts)))

        down = self.down()
        vms = {vm for key in down for vm in (*topology.host_vms.get(key, ()), *topology.cluster_vms.get(key, ()))}
        for vm in sorted(vms):
            host, cluster = topology.pinned.get(vm), topology.vm_cluster.get(vm)
            if host and self.is_down(host):
                self.add(vm, State.DOWN, "pinned to host ", self.mention(host), ", which is down")
            elif cluster and self.is_down(cluster):
                self.add(vm, State.DOWN, "cluster ", self.mention(cluster), " is down")

    def services_loss(self) -> None:
        topology = self.topology
        # Interfaces go down with their device or VM, and their IP addresses with them.
        for owner in self.down():
            for interface in topology.owner_interfaces.get(owner, ()):
                self.add(interface, State.DOWN, self.mention(owner), " is down")
        down = self.down()
        for interface in down:
            for address in topology.interface_addresses.get(interface, ()):
                self.add(address, State.DOWN, "interface ", self.endpoint(interface), " is down")

        # A VLAN goes down when every interface that carries it is down.
        for vlan in sorted({vlan for key in down for vlan in topology.interface_vlans.get(key, ())}):
            if all(self.is_down(interface) for interface in topology.vlan_carriers[vlan]):
                self.add(vlan, State.DOWN, "every interface carrying it is down")

        for target in sorted({target for key in self.down() for target in topology.terminated.get(key, ())}):
            ends = topology.terminations[target]
            if self.graph.node(target)["model"] == "vpn.tunnel":
                self.tunnel_loss(target, ends)
            else:
                self.l2vpn_loss(target, ends)

    def endpoint(self, key: str) -> Mention:
        """Interface name with its parent, e.g. `dmi01-akron-rtr01 Tunnel0`, or a VLAN with its site."""
        data = self.graph.node(key)
        if data["model"] == "ipam.vlan":
            return Mention(key, f"{data['name']} at {data['site']}")
        if data["model"] not in INTERFACE_MODELS:
            return self.mention(key)
        return Mention(key, f"{self.graph.node(interface_owner(self.graph, key))['name']} {data['name']}")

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


#
# Visualization: failed and impacted objects, plus their healthy physical neighbours
#

VISUAL_MODELS = (
    "dcim.device", "circuits.circuit", "circuits.providernetwork", "dcim.powerpanel", "dcim.powerfeed",
    "virtualization.cluster", "virtualization.virtualmachine", "vpn.tunnel", "vpn.l2vpn", "ipam.vlan", "tenancy.contact",
)


def _drawn_owners(graph: KeyedGraph, key: str, nodes: dict[str, str]) -> list[str]:
    """What a contact is linked to on the drawing: the object itself, or the drawn devices of its site."""
    if key in nodes:
        return [key]
    if graph.node(key)["model"] == "dcim.site":
        return [device for _, device, data in graph.out_edges(key) if data["layer"] == Layer.CONTEXT.value and device in nodes]
    owners = [p for p in graph.predecessors(key) if graph.node(p)["model"] in INTERFACE_OWNER_MODELS and p in nodes]
    return owners[:1]


def impacted_subgraph(topology: Topology, report: ImpactReport) -> dict:
    graph = topology.graph
    states = {impact.key: Role(impact.state.value) for impact in report.impacted}
    states.update({impact.key: Role.FAILED for impact in report.failed if impact.key in graph})
    for cable in (impact for impact in report.failed if impact.model == "dcim.cable"):
        for end in topology.cable_ends.get(int(cable.key.split(":")[1]), ()):
            states.setdefault(end, Role.HEALTHY)
    for key in list(states):
        if key in topology.physical:
            for neighbor in topology.physical.neighbors(key):
                states.setdefault(neighbor, Role.HEALTHY)

    def visual_owner(key: str) -> str:
        # Interfaces are drawn as their device or VM, so a tunnel links straight to the routers.
        return interface_owner(graph, key) if graph.node(key)["model"] in INTERFACE_MODELS else key

    def draws(key: str) -> bool:
        # A power feed with nothing plugged in only clutters the drawing.
        model = graph.node(key)["model"]
        if model == "dcim.powerfeed":
            return key in topology.power_outputs
        return model in VISUAL_MODELS

    nodes = {key: state for key, state in states.items() if draws(key)}
    # An edge is drawn when both ends are drawn: it starts at a drawn object or at an interface of one.
    starts = set(nodes) | {interface for key in nodes for interface in topology.owner_interfaces.get(key, ())}
    edges: set[tuple[str, str, str]] = set()
    for u in starts:
        for _, v, data in graph.out_edges(u):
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
                "label": graph.node(key)["name"],
                "type": graph.node(key)["verbose_name"],
                "model": graph.node(key)["model"],
                "state": state.value,
                "url": graph.node(key)["url"],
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


@without_cycle_collection
def single_points_of_failure(graph: KeyedGraph | None = None) -> list[SinglePointOfFailure]:
    """Articulation points of the cabling, single cables on a bridge, and power objects with no redundancy."""
    topology = Topology(graph if graph is not None else build_graph())
    graph = topology.graph
    physical = topology.physical.simplified()

    candidates: list[tuple[str, str]] = [(key, "articulation point") for key in physical.articulation_points()]
    candidates += [
        (key, "power")
        for key, data in graph.nodes()
        if data["model"] in ("dcim.powerpanel", "dcim.powerfeed") or (data["model"] == "dcim.device" and key in topology.power_outputs)
    ]

    results: list[SinglePointOfFailure] = []
    for key, kind in candidates:
        report = Simulation(topology, {key}, {}).run()
        if report.count("dcim.device"):
            data = graph.node(key)
            results.append(SinglePointOfFailure(key, data["model"], data["name"], data["url"], data.get("site", ""), kind, report))

    for cable in _single_cable_bridges(graph, topology.physical, physical):
        report = Simulation(topology, set(), {cable.pk: cable}).run()
        if report.count("dcim.device"):
            # Prefetched: `first()` would ask the database again for each cable.
            site = next((termination._site for termination in cable.terminations.all() if termination._site), None)
            results.append(SinglePointOfFailure(f"dcim.cable:{cable.pk}", "dcim.cable", f"Cable {cable}", cable.get_absolute_url(), site.name if site else "", "single cable", report))

    return sorted(results, key=lambda spof: (-spof.impacted_devices, spof.name))


def _single_cable_bridges(graph: KeyedGraph, physical: KeyedGraph, simple: KeyedGraph) -> list[Cable]:
    bridges = simple.bridges()
    cable_pks: set[int] = set()
    for u, v, data in physical.edges():
        if frozenset((u, v)) in bridges and graph.number_of_edges(u, v) + graph.number_of_edges(v, u) == 1 and len(data["cables"]) == 1:
            cable_pks.add(data["cables"][0])
    return list(Cable.objects.filter(pk__in=cable_pks).prefetch_related("terminations___site"))
