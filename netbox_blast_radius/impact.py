from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum
from functools import cached_property
from itertools import islice, pairwise

import networkx as nx
from django.apps import apps
from django.db import models
from vpn.choices import TunnelTerminationRoleChoices

from .graph import Layer, build_graph, contacts_for, layer_edges, node_key, physical_graph
from .simulation import find_roots, get_settings

# Assets a user can pick as the starting point of a change; interfaces only exist in the graph when a
# service (IP, tunnel, L2VPN, VLAN) uses them.
EXPLORABLE_MODELS = (
    "dcim.device", "dcim.interface", "circuits.circuit", "circuits.providernetwork", "dcim.powerpanel", "dcim.powerfeed",
    "virtualization.cluster", "virtualization.virtualmachine", "virtualization.vminterface",
    "vpn.tunnel", "vpn.l2vpn", "ipam.vlan", "ipam.ipaddress",
)

# The same short names as the object prefixes of the blast_radius command.
TYPE_ALIASES = {
    "vm": "virtualization.virtualmachine",
    "ip": "ipam.ipaddress",
    "feed": "dcim.powerfeed",
    "panel": "dcim.powerpanel",
    "network": "circuits.providernetwork",
}


def resolve_types(names) -> frozenset[str]:
    """Model labels from `vpn.tunnel` or from the short name `tunnel`; an unknown name is an error."""
    by_short_name = {label.split(".")[1]: label for label in EXPLORABLE_MODELS} | TYPE_ALIASES
    labels = set()
    for name in (name.strip().lower() for name in names if name.strip()):
        label = name if name in EXPLORABLE_MODELS else by_short_name.get(name)
        if label is None:
            raise ValueError(f"unknown type {name!r}, use one of: {', '.join(sorted(by_short_name))}")
        labels.add(label)
    return frozenset(labels)


def group_title(model: str) -> str:
    # Device and VM interfaces share the verbose name "interfaces".
    if model == "virtualization.vminterface":
        return "VM interfaces"
    title = str(apps.get_model(model)._meta.verbose_name_plural)
    return title[:1].upper() + title[1:]


#
# Dependency graph: an edge A -> B means "B depends on A", so a change on A impacts B
#

def dependency_graph(graph: nx.MultiDiGraph) -> nx.DiGraph:
    dependencies = nx.DiGraph()
    dependencies.add_nodes_from((key, data) for key, data in graph.nodes(data=True) if data["model"] in EXPLORABLE_MODELS or data["model"] == "vpn.tunnel")
    _orient_cabling(graph, dependencies)
    for layer in (Layer.POWER, Layer.VIRTUALIZATION, Layer.SERVICES):
        for supplier, dependent, data in layer_edges(graph, layer):
            _depend(dependencies, graph, supplier, dependent, data)
    _link_tunnel_ends(graph, dependencies)
    return dependencies


def _depend(dependencies: nx.DiGraph, graph: nx.MultiDiGraph, supplier: str, dependent: str, data: dict) -> None:
    for key in (supplier, dependent):
        if key not in dependencies:
            dependencies.add_node(key, **graph.nodes[key])
    if not dependencies.has_edge(supplier, dependent):
        dependencies.add_edge(supplier, dependent, layer=data["layer"], relation=data["relation"], label=data.get("label", ""))


def _orient_cabling(graph: nx.MultiDiGraph, dependencies: nx.DiGraph) -> None:
    """A cable has no direction: the end that is farther from a root depends on the end that is nearer.

    Distances are measured from each root separately and never cross another root, so a branch router
    depends on both of its upstream circuits, and nothing depends "back" through the MPLS cloud.
    """
    physical = physical_graph(graph)
    roots = find_roots(physical, get_settings())
    oriented: set[str] = set()
    for root in roots:
        distance = {root: 0}
        queue = [root]
        while queue:
            node = queue.pop(0)
            for neighbor in physical.neighbors(node):
                if neighbor not in distance and neighbor not in roots:
                    distance[neighbor] = distance[node] + 1
                    queue.append(neighbor)
        for u, v, data in physical.edges(data=True):
            for near, far in ((u, v), (v, u)):
                if near in distance and far in distance and distance[far] == distance[near] + 1:
                    _depend(dependencies, graph, near, far, data)
        oriented |= distance.keys()

    # Cabling that reaches no root at all has no "upstream": both ends depend on each other.
    for u, v, data in physical.edges(data=True):
        if u not in oriented and v not in oriented:
            _depend(dependencies, graph, u, v, data)
            _depend(dependencies, graph, v, u, data)


def _link_tunnel_ends(graph: nx.MultiDiGraph, dependencies: nx.DiGraph) -> None:
    """A change on a hub reaches every spoke; a change on a peer reaches the other peer; a spoke reaches nobody."""
    ends: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for interface, tunnel, data in layer_edges(graph, Layer.SERVICES):
        if data["relation"] == "vpn.tunneltermination":
            ends[tunnel].append((interface, data["role"]))

    for tunnel, terminations in ends.items():
        label = f"tunnel {graph.nodes[tunnel]['name']}"
        for source, source_role in terminations:
            for target, target_role in terminations:
                if source == target:
                    continue
                hub_to_spoke = source_role == TunnelTerminationRoleChoices.ROLE_HUB and target_role == TunnelTerminationRoleChoices.ROLE_SPOKE
                peer_to_peer = source_role == target_role == TunnelTerminationRoleChoices.ROLE_PEER
                if hub_to_spoke or peer_to_peer:
                    _depend(dependencies, graph, source, target, {"layer": Layer.SERVICES.value, "relation": "vpn.tunnel", "label": label})


#
# Analyses
#

class Direction(str, Enum):
    DOWNSTREAM = "downstream"
    UPSTREAM = "upstream"
    ANY = "any"


DIRECTION_LABELS = {
    Direction.DOWNSTREAM: "Impacted by a change on the source",
    Direction.UPSTREAM: "What the source depends on",
    Direction.ANY: "Connected in any way",
}


@dataclass(frozen=True)
class Asset:
    key: str
    model: str
    verbose_name: str
    name: str
    url: str
    site: str


@dataclass(frozen=True)
class PathStep:
    asset: Asset
    layer: str
    label: str
    relation: str


@dataclass(frozen=True)
class ImpactedAsset:
    asset: Asset
    hops: int
    path: tuple[PathStep, ...]
    keys: tuple[str, ...]


def group_assets(items: list[ImpactedAsset]) -> list[tuple[str, list[ImpactedAsset]]]:
    by_model: dict[str, list[ImpactedAsset]] = defaultdict(list)
    for item in items:
        by_model[item.asset.model].append(item)
    return [
        (group_title(model), sorted(by_model[model], key=lambda item: (item.hops, item.asset.name)))
        for model in EXPLORABLE_MODELS
        if by_model.get(model)
    ]


@dataclass(frozen=True)
class Limits:
    """Optional bounds of a search: no depth, no result count and no type means everything."""

    max_depth: int | None = None
    max_results: int | None = None
    target_models: frozenset[str] = frozenset()

    def apply(self, items: list["ImpactedAsset"]) -> tuple[list["ImpactedAsset"], bool]:
        """Keep the closest results first; tell whether some were cut."""
        if self.max_results is None or len(items) <= self.max_results:
            return items, False
        return items[: self.max_results], True


NO_LIMITS = Limits()


@dataclass
class Reach:
    """Dependency mode: every object of the target types reachable from the source, each with its path."""

    source: Asset
    direction: Direction
    items: list[ImpactedAsset]
    truncated: bool
    visual: dict = field(default_factory=dict)

    def groups(self) -> list[tuple[str, list[ImpactedAsset]]]:
        return group_assets(self.items)


@dataclass
class ChangeImpact:
    source: Asset
    dependents: list[ImpactedAsset]
    dependencies: list[ImpactedAsset]
    contacts: list[tuple[Asset, str]]
    dependents_truncated: bool = False
    dependencies_truncated: bool = False
    visual: dict = field(default_factory=dict)

    def groups(self, items: list[ImpactedAsset]) -> list[tuple[str, list[ImpactedAsset]]]:
        return group_assets(items)


@dataclass(frozen=True)
class Connection:
    """Path mode: how two objects are linked, with every path found."""

    # "depends": `end` depends on `start`; "linked": connected, but neither depends on the other; "none".
    kind: str
    start: Asset | None
    end: Asset | None
    paths: tuple[tuple[PathStep, ...], ...]
    keys: tuple[tuple[str, ...], ...]
    visual: dict

    @property
    def steps(self) -> tuple[PathStep, ...]:
        """The first (shortest) path."""
        return self.paths[0] if self.paths else ()

    @property
    def rows(self) -> list[tuple[tuple[PathStep, ...], tuple[str, ...]]]:
        return list(zip(self.paths, self.keys, strict=True))


def relation_name(relation: str) -> str:
    """`dcim.cable` reads as `cable`, like a relationship name in Infrahub."""
    try:
        return str(apps.get_model(relation)._meta.verbose_name)
    except (LookupError, ValueError):
        return relation


class Explorer:
    """Built once per request: the NetBox graph and its dependency orientation."""

    def __init__(self, graph: nx.MultiDiGraph | None = None):
        self.graph = graph if graph is not None else build_graph()
        self.dependencies = dependency_graph(self.graph)

    @cached_property
    def linked(self) -> nx.Graph:
        """Every link but the context ones, without direction: what Infrahub calls exposure."""
        return self._undirected(with_context=False)

    @cached_property
    def everything(self) -> nx.Graph:
        """Every link, context included: a shared site or contact links almost everything, so it comes last."""
        return self._undirected(with_context=True)

    def _undirected(self, with_context: bool) -> nx.Graph:
        linked = nx.Graph()
        linked.add_nodes_from(self.graph.nodes(data=True))
        for u, v, data in self.graph.edges(data=True):
            if with_context or data["layer"] != Layer.CONTEXT.value:
                linked.add_edge(u, v, layer=data["layer"], relation=data["relation"], label=data.get("label", ""))
        return linked

    def asset(self, key: str) -> Asset:
        data = self.graph.nodes[key]
        name = data["name"]
        # Interfaces read better with their device: `dmi01-akron-rtr01 Tunnel0`.
        if data["model"] in ("dcim.interface", "virtualization.vminterface"):
            parents = [p for p in self.graph.predecessors(key) if self.graph.nodes[p]["model"] in ("dcim.device", "virtualization.virtualmachine")]
            if parents:
                name = f"{self.graph.nodes[parents[0]]['name']} {name}"
        return Asset(key, data["model"], str(data["verbose_name"]), name, data["url"], data.get("site", ""))

    def resolve(self, key: str) -> models.Model:
        """The NetBox object behind a graph key such as `dcim.device:9`."""
        label, pk = key.split(":")
        return apps.get_model(label).objects.get(pk=pk)

    def contains(self, obj: models.Model) -> bool:
        return node_key(obj) in self.dependencies

    def choices(self) -> list[tuple[str, list[tuple[str, str]]]]:
        """Every explorable asset, grouped by model, for a select field."""
        by_model: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for key, data in self.dependencies.nodes(data=True):
            by_model[data["model"]].append((key, self.asset(key).name))
        return [
            (group_title(model), sorted(by_model[model], key=lambda choice: choice[1]))
            for model in EXPLORABLE_MODELS
            if by_model.get(model)
        ]

    def own_components(self, key: str) -> set[str]:
        """The source's own interfaces are part of the source: they stay in the paths, not in the results."""
        return {child for child in self.graph.successors(key) if self.graph.nodes[child]["model"] in ("dcim.interface", "virtualization.vminterface")}

    def _edge(self, graph: nx.Graph, previous: str, current: str) -> dict:
        """The edge between two steps of a path, whichever way it points."""
        return graph.get_edge_data(previous, current) or graph.get_edge_data(current, previous)

    def _steps(self, path: list[str], graph: nx.Graph) -> tuple[PathStep, ...]:
        return tuple(
            PathStep(self.asset(current), edge["layer"], edge.get("label", ""), relation_name(edge["relation"]))
            for previous, current in pairwise(path)
            for edge in (self._edge(graph, previous, current),)
        )

    def _search_graph(self, direction: Direction) -> nx.Graph:
        if direction == Direction.UPSTREAM:
            return self.dependencies.reverse(copy=False)
        if direction == Direction.ANY:
            return self.linked
        return self.dependencies

    def _reach(self, key: str, direction: Direction, target_models: frozenset[str], max_hops: int | None) -> list[ImpactedAsset]:
        graph = self._search_graph(direction)
        paths = nx.single_source_shortest_path(graph, key, cutoff=max_hops)
        skipped = {key} | self.own_components(key)
        items = [
            ImpactedAsset(self.asset(target), len(path) - 1, self._steps(path, graph), tuple(path))
            for target, path in paths.items()
            if target not in skipped and (not target_models or self.graph.nodes[target]["model"] in target_models)
        ]
        return sorted(items, key=lambda item: (item.hops, item.asset.name))

    def _require(self, obj: models.Model) -> str:
        key = node_key(obj)
        if key not in self.dependencies:
            raise ValueError(f"{obj._meta.verbose_name} {obj} is not part of the dependency graph")
        return key

    def dependencies_of(self, obj: models.Model, direction: Direction = Direction.DOWNSTREAM, limits: Limits = NO_LIMITS) -> Reach:
        key = self._require(obj)
        items, truncated = limits.apply(self._reach(key, direction, limits.target_models, limits.max_depth))
        reach = Reach(self.asset(key), direction, items, truncated)
        reach.visual = self.visual(key, {item.asset.key: "target" for item in items}, [item.keys for item in items])
        return reach

    def change_impact(self, obj: models.Model, limits: Limits = NO_LIMITS) -> ChangeImpact:
        """What a change on the object impacts and what it depends on, within the limits, closest first."""
        key = self._require(obj)
        dependents, dependents_truncated = limits.apply(self._reach(key, Direction.DOWNSTREAM, limits.target_models, limits.max_depth))
        dependencies, dependencies_truncated = limits.apply(self._reach(key, Direction.UPSTREAM, limits.target_models, limits.max_depth))
        notified = {key} | {item.asset.key for item in dependents if item.asset.model != "ipam.ipaddress"}
        contacts = sorted(
            ((self.asset(contact), reason) for contact, reason in contacts_for(self.graph, notified).items()),
            key=lambda pair: pair[0].name,
        )
        roles = {item.asset.key: "dependency" for item in dependencies} | {item.asset.key: "dependent" for item in dependents}
        impact = ChangeImpact(self.asset(key), dependents, dependencies, contacts, dependents_truncated, dependencies_truncated)
        impact.visual = self.visual(key, roles, [item.keys for item in [*dependents, *dependencies]])
        return impact

    def paths_between(self, a: models.Model, b: models.Model, max_hops: int = 10, max_paths: int = 10, shortest_only: bool = True) -> Connection:
        """How two objects are linked: a dependency in one direction first, else any link, else a shared context."""
        key_a, key_b = node_key(a), node_key(b)
        searches = [
            ("depends", self.dependencies, key_a, key_b),
            ("depends", self.dependencies, key_b, key_a),
            ("linked", self.linked, key_a, key_b),
            ("linked", self.everything, key_a, key_b),
        ]
        for kind, graph, source, target in searches:
            paths = self._simple_paths(graph, source, target, max_hops, max_paths, shortest_only)
            if paths:
                visual = self.visual(source, {target: "target"}, paths)
                return Connection(kind, self.asset(source), self.asset(target), tuple(self._steps(path, graph) for path in paths), tuple(map(tuple, paths)), visual)
        return Connection("none", None, None, (), (), {})

    def _simple_paths(self, graph: nx.Graph, source: str, target: str, max_hops: int, max_paths: int, shortest_only: bool) -> list[list[str]]:
        if source not in graph or target not in graph or not nx.has_path(graph, source, target):
            return []
        paths: list[list[str]] = []
        for path in islice(nx.shortest_simple_paths(graph, source, target), max_paths):
            too_long = len(path) - 1 > max_hops
            longer_than_shortest = shortest_only and paths and len(path) > len(paths[0])
            if too_long or longer_than_shortest:
                break
            paths.append(path)
        return paths

    #
    # Visualization
    #

    def visual(self, source: str, roles: dict[str, str], paths: list) -> dict:
        """The source, the results and every object on their paths; edges keep their real direction."""
        own = self.own_components(source)
        on_path = {key for path in paths for key in path} - own
        keys = {key for key in on_path | set(roles) if self.graph.nodes[key]["model"] != "ipam.ipaddress" or roles.get(key) == "target"}
        states = {key: "path" for key in keys} | {key: role for key, role in roles.items() if key in keys} | {source: "source"}

        edges: dict[tuple[str, str], dict] = {}
        for path in paths:
            for previous, current in pairwise(path):
                u, v = (source if previous in own else previous), (source if current in own else current)
                if u == v or u not in keys or v not in keys:
                    continue
                if self.dependencies.has_edge(previous, current) or self.dependencies.has_edge(current, previous):
                    forward = self.dependencies.has_edge(previous, current)
                    data = self.dependencies.get_edge_data(previous, current) if forward else self.dependencies.get_edge_data(current, previous)
                    u, v = (u, v) if forward else (v, u)
                else:
                    data = self._edge(self.linked if self.linked.has_edge(previous, current) else self.everything, previous, current)
                edges.setdefault((u, v), data)
        return {
            "nodes": [
                {"id": key, "label": self.asset(key).name, "model": self.graph.nodes[key]["model"], "state": states[key], "url": self.graph.nodes[key]["url"]}
                for key in sorted(keys)
            ],
            "edges": [
                {"source": u, "target": v, "layer": data["layer"], "relation": relation_name(data["relation"]), "label": data.get("label", "")}
                for (u, v), data in edges.items()
            ],
            "own": sorted(own),
            "source": source,
        }
