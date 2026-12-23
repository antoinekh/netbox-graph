import heapq
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum, StrEnum
from functools import cache, cached_property
from itertools import chain, islice, pairwise, permutations, product

from dcim.models import Module, PortMapping, PortTemplateMapping
from dcim.models.device_component_templates import ComponentTemplateModel
from dcim.models.device_components import ComponentModel as DeviceComponent
from django.apps import apps
from django.db import models
from virtualization.models.virtualmachines import ComponentModel as VirtualMachineComponent
from vpn.choices import TunnelTerminationRoleChoices

from .graph import (
    Layer,
    Reason,
    Role,
    add_key_node,
    build_graph,
    contacts_for,
    copy_names,
    describe,
    edges_by_layer,
    find_roots,
    mark_stale,
    node_key,
    physical_graph,
    reason_text,
)
from .keyed import Edge, KeyedGraph, shortest_simple_paths, without_cycle_collection
from .references import Reference, add_references, add_references_layer
from .relations import field_label, is_ignored
from .settings import get_settings
from .simulation import Topology

# The assets of the curated layers: listed first, and offered in the explorer object lists. Every other
# object is in the graph too, through the references layer.
EXPLORABLE_MODELS = (
    "dcim.device", "dcim.interface", "circuits.circuit", "circuits.providernetwork", "dcim.powerpanel", "dcim.powerfeed",
    "virtualization.cluster", "virtualization.virtualmachine", "virtualization.vminterface",
    "vpn.tunnel", "vpn.l2vpn", "ipam.vlan", "ipam.ipaddress",
)

# Short names for the types that the filters and the netbox_graph command use most.
TYPE_ALIASES = {
    "vm": "virtualization.virtualmachine",
    "ip": "ipam.ipaddress",
    "feed": "dcim.powerfeed",
    "panel": "dcim.powerpanel",
    "network": "circuits.providernetwork",
}


# Records that are part of another object, with the fields that name it: an interface or a module of its device, an
# interface template of its device type. The model of the owner is not enough: a device bay also holds another device.
PARTS: tuple[tuple[tuple[type[models.Model], ...], tuple[str, ...]], ...] = (
    ((DeviceComponent, Module, PortMapping), ("device",)),
    ((VirtualMachineComponent,), ("virtual_machine",)),
    ((ComponentTemplateModel, PortTemplateMapping), ("device_type", "module_type")),
)


@cache
def owner_relations(label: str) -> tuple[str, ...]:
    """The relations from an object of this model to what it is part of; empty when it is not a part."""
    model = apps.get_model(label)
    fields = next((fields for bases, fields in PARTS if issubclass(model, bases)), ())
    # The services layer links an interface to its device under the label of the interface, not under the field name.
    return (*fields, label) if fields else ()


# Layers a search can follow; the context layer only says who to notify.
SEARCH_LAYERS = (Layer.PHYSICAL, Layer.POWER, Layer.VIRTUALIZATION, Layer.SERVICES, Layer.REFERENCES)

# The number of paths grows very fast with their length, and a search holds the graph of its process: the page and the
# API accept no more than this.
MAX_PATH_HOPS = 30
MAX_PATHS = 100


def type_names() -> dict[str, str]:
    """Every name of every model: `vpn.tunnel`, `tunnel`, an alias, or the name of a custom object type."""
    installed = [model for model in apps.get_models() if not is_ignored(model)]
    names: dict[str, str] = {model._meta.label_lower: model._meta.label_lower for model in installed}
    for attribute in ("model_name", "verbose_name"):
        candidates: dict[str, set[str]] = defaultdict(set)
        for model in installed:
            candidates[str(getattr(model._meta, attribute)).lower().replace(" ", "")].add(model._meta.label_lower)
        # A short name shared by two models (two `group` models) is ambiguous, so only the label works.
        names |= {name: labels.pop() for name, labels in candidates.items() if len(labels) == 1 and name not in names}
    return names | TYPE_ALIASES


def resolve_types(names) -> frozenset[str]:
    """Model labels from `vpn.tunnel`, from the short name `tunnel` or from an alias; an unknown name is an error."""
    known = type_names()
    labels = set()
    for name in (name.strip().lower() for name in names if name.strip()):
        if name not in known:
            raise ValueError(f"unknown type {name!r}, use a model label such as vpn.tunnel or a model name such as tunnel")
        labels.add(known[name])
    return frozenset(labels)


def resolve_layers(names) -> frozenset[str]:
    """Layer values from `references` or `physical`; an unknown name is an error."""
    known = {layer.value for layer in SEARCH_LAYERS}
    layers = frozenset(name.strip().lower() for name in names if name.strip())
    if unknown := layers - known:
        raise ValueError(f"unknown layer {', '.join(sorted(unknown))}, use: {', '.join(sorted(known))}")
    return layers


def max_results_from(value: int | None) -> int | None:
    """The max results a user asked for: none given means the configured default, 0 means no limit."""
    if value is None:
        return get_settings().default_max_results
    return value or None


def model_order(model: str) -> tuple[int, int, str]:
    """The curated assets first, in their usual order, then every other type by name."""
    if model in EXPLORABLE_MODELS:
        return 0, EXPLORABLE_MODELS.index(model), ""
    return 1, 0, group_title(model)


def capitalize(text: str) -> str:
    """Upper-case the first letter only, so `IP addresses` keeps its acronym."""
    text = str(text)
    return text[:1].upper() + text[1:]


def group_title(model: str) -> str:
    # Device and VM interfaces share the verbose name "interfaces".
    if model == "virtualization.vminterface":
        return "VM interfaces"
    return capitalize(apps.get_model(model)._meta.verbose_name_plural)


#
# Dependency graph: an edge A -> B means "B depends on A", so a change on A impacts B
#

@without_cycle_collection
def dependency_graph(graph: KeyedGraph) -> KeyedGraph:
    edges = edges_by_layer(graph)
    # The first edge from a supplier to a dependent wins.
    depends: dict[tuple[str, str], dict] = {}
    _orient_cabling(graph, edges[Layer.PHYSICAL], depends)
    for layer in (Layer.POWER, Layer.VIRTUALIZATION, Layer.SERVICES):
        for supplier, dependent, data in edges[layer]:
            depends.setdefault((supplier, dependent), data)
    _link_tunnel_ends(edges[Layer.SERVICES], depends)
    _add_references(edges[Layer.REFERENCES], depends)

    keys = {key for key, data in graph.nodes() if data["model"] in EXPLORABLE_MODELS}
    keys.update(chain.from_iterable(depends))
    dependencies = graph.empty_copy(directed=True, keys=keys)
    dependencies.add_edges((supplier, dependent, data) for (supplier, dependent), data in depends.items())
    return dependencies


def _add_references(references: list[Edge], depends: dict[tuple[str, str], dict]) -> None:
    """A reference says "the holder depends on what it references", unless a curated layer already links both objects."""
    curated = set(depends)
    for target, holder, data in references:
        if (target, holder) not in curated and (holder, target) not in curated:
            depends.setdefault((target, holder), data)


def _depend(dependencies: KeyedGraph, graph: KeyedGraph, supplier: str, dependent: str, data: dict) -> None:
    for key in (supplier, dependent):
        if key not in dependencies:
            dependencies.add_node(key, graph.node(key))
    if not dependencies.has_edge(supplier, dependent):
        dependencies.add_edge(supplier, dependent, data)


def _orient_cabling(graph: KeyedGraph, cabling: list[Edge], depends: dict[tuple[str, str], dict]) -> None:
    """A cable has no direction: the end that is farther from a root depends on the end that is nearer.

    Distances are measured from each root separately and never cross another root, so a branch router
    depends on both of its upstream circuits, and nothing depends "back" through the MPLS cloud.
    """
    physical = physical_graph(graph, cabling)
    roots = find_roots(physical, get_settings())
    oriented: set[str] = set()
    for root in sorted(roots):  # The first root gives the data of an edge, so the answers are the same in every process.
        distance = physical.distances(root, avoid=roots)
        for u, v, data in physical.edges_at(distance):
            for near, far in ((u, v), (v, u)):
                if near in distance and far in distance and distance[far] == distance[near] + 1:
                    depends.setdefault((near, far), data)
        oriented |= distance.keys()

    # Cabling that reaches no root at all has no "upstream": both ends depend on each other.
    for u, v, data in cabling:
        if u not in oriented and v not in oriented:
            depends.setdefault((u, v), data)
            depends.setdefault((v, u), data)


def _link_tunnel_ends(services: list[Edge], depends: dict[tuple[str, str], dict]) -> None:
    """A change on a hub reaches every spoke; a change on a peer reaches the other peer; a spoke reaches nobody."""
    ends: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for interface, tunnel, data in services:
        if data["relation"] == "vpn.tunneltermination":
            ends[tunnel][data["role"]].append(interface)

    for by_role in ends.values():
        hub_to_spoke = product(by_role[TunnelTerminationRoleChoices.ROLE_HUB], by_role[TunnelTerminationRoleChoices.ROLE_SPOKE])
        peer_to_peer = permutations(by_role[TunnelTerminationRoleChoices.ROLE_PEER], 2)
        for source, target in chain(hub_to_spoke, peer_to_peer):
            # No label with the tunnel name: the permission filter cannot see an object named inside a label.
            depends.setdefault((source, target), {"layer": Layer.SERVICES.value, "relation": "vpn.tunnel"})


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
        (group_title(model), sorted(by_model[model], key=lambda item: (item.hops, item.asset.name, item.asset.key)))
        for model in sorted(by_model, key=model_order)
    ]


@dataclass(frozen=True)
class Limits:
    """Optional bounds of a search: no depth, no result count, no type and no layer means everything."""

    max_depth: int | None = None
    max_results: int | None = None
    target_models: frozenset[str] = frozenset()
    layers: frozenset[str] = frozenset()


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


@dataclass(frozen=True)
class Contact:
    asset: Asset
    because: Reason

    @property
    def reason(self) -> str:
        return reason_text(self.because)


@dataclass
class ChangeImpact:
    source: Asset
    dependents: list[ImpactedAsset]
    dependencies: list[ImpactedAsset]
    contacts: list[Contact]
    dependents_truncated: bool = False
    dependencies_truncated: bool = False
    visual: dict = field(default_factory=dict)

    def groups(self, items: list[ImpactedAsset]) -> list[tuple[str, list[ImpactedAsset]]]:
        return group_assets(items)


class LinkKind(StrEnum):
    DEPENDS = "depends"  # `end` depends on `start`
    LINKED = "linked"  # connected, but neither depends on the other
    NONE = "none"


@dataclass(frozen=True)
class Connection:
    """Path mode: how two objects are linked, with every path found."""

    kind: LinkKind
    start: Asset | None
    end: Asset | None
    paths: tuple[tuple[PathStep, ...], ...]
    keys: tuple[tuple[str, ...], ...]
    visual: dict

    @property
    def rows(self) -> list[tuple[tuple[PathStep, ...], tuple[str, ...]]]:
        return list(zip(self.paths, self.keys, strict=True))


def relation_name(relation: str) -> str:
    """`dcim.cable` reads as `cable` and the field `device_type` as `device type`, like a relationship name in Infrahub."""
    try:
        return str(apps.get_model(relation)._meta.verbose_name)
    except (LookupError, ValueError):
        return field_label(relation)


@dataclass(frozen=True)
class GraphEdit:
    """What a batch of logged changes does to the graph, read from the database by the graph cache."""

    changed: frozenset[str]  # objects whose references are read again
    deleted: frozenset[str]
    link_sources: frozenset[str]  # link models whose links are all read again
    references: tuple[Reference, ...]
    curated: bool  # build the curated layers again


class Explorer:
    """The NetBox graph and its dependency orientation, kept per process by the graph cache.

    The explorer is the only writer of its graph: after the build, `apply` is the only change, and it drops what is
    derived from the graph even when it fails halfway.
    """

    @without_cycle_collection
    def __init__(self, graph: KeyedGraph | None = None):
        if graph is None:
            graph = build_graph()
            add_references_layer(graph, get_settings().reference_excluded_models)
        self.graph = graph
        self.dependencies = dependency_graph(self.graph)

    @cached_property
    def linked(self) -> KeyedGraph:
        """The curated links without direction: what Infrahub calls exposure."""
        return self._undirected({Layer.PHYSICAL, Layer.POWER, Layer.VIRTUALIZATION, Layer.SERVICES})

    @cached_property
    def referenced(self) -> KeyedGraph:
        """The curated links and the references: a shared tag or device type links many objects, so it comes after."""
        return self._undirected(set(SEARCH_LAYERS))

    @cached_property
    def everything(self) -> KeyedGraph:
        """Every link, context included: a shared site or contact links almost everything, so it comes last."""
        return self._undirected(set(Layer))

    def _undirected(self, layers: set[Layer]) -> KeyedGraph:
        # A curated edge between the same objects keeps its label.
        return self.graph.undirected({layer.value for layer in layers}, weakest=Layer.REFERENCES.value)

    @cached_property
    def topology(self) -> Topology:
        """What the failure simulations read, gathered once per graph."""
        return Topology(self.graph)

    @cached_property
    def types(self) -> list[str]:
        """The types of every object in the dependency graph, for a type filter."""
        return sorted({data["model"] for _, data in self.dependencies.nodes()}, key=model_order)

    @without_cycle_collection
    def apply(self, edit: GraphEdit) -> None:
        """Change the graph after logged changes: the references of each changed object, then the curated layers if asked."""
        try:
            graph = self.graph
            touched = {key for key in edit.changed | edit.deleted if key in graph}
            for key in touched:
                mark_stale(graph, key)
            for key in edit.deleted:
                if key in graph:
                    graph.remove_node(key)
            graph.remove_edges([
                edge
                for key in edit.changed if key in graph
                for edge, _, data in graph.indexed_in_edges(key)
                if data["layer"] == Layer.REFERENCES.value
            ])
            if edit.link_sources:
                links = [
                    (edge, holder)
                    for edge, _, holder, data in graph.indexed_edges()
                    if data["layer"] == Layer.REFERENCES.value and data.get("source") in edit.link_sources
                ]
                touched |= {holder for _, holder in links}
                graph.remove_edges(edge for edge, _ in links)
            # A link of a changed object can also come from its link model, which is read again as a whole.
            touched |= add_references(graph, dict.fromkeys(edit.references))
            if edit.curated:
                self._rebuild_curated()
            else:
                self._derive_references(touched)
        finally:
            self._forget_derived()

    def _rebuild_curated(self) -> None:
        """Build the curated layers again and keep the references layer, with the names already loaded."""
        graph = build_graph()
        for target, holder, data in self.graph.edges():
            if data["layer"] == Layer.REFERENCES.value:
                add_key_node(graph, target)
                add_key_node(graph, holder)
                graph.add_edge(target, holder, data)
        copy_names(self.graph, graph)
        self.graph = graph
        self.dependencies = dependency_graph(graph)

    def _derive_references(self, holders: set[str]) -> None:
        """Derive again the dependency edges into each changed holder, with the same rule as `dependency_graph`."""
        dependencies = self.dependencies

        def curated(a: str, b: str) -> bool:
            return any(
                dependencies.has_edge(u, v) and dependencies.edge(u, v)["layer"] != Layer.REFERENCES.value
                for u, v in ((a, b), (b, a))
            )

        for holder in holders:
            if holder not in self.graph:
                if holder in dependencies:
                    dependencies.remove_node(holder)
                continue
            if holder in dependencies:
                for target, _, data in dependencies.in_edges(holder):
                    if data["layer"] == Layer.REFERENCES.value:
                        dependencies.remove_edge(target, holder)
            for target, _, data in self.graph.in_edges(holder):
                if data["layer"] == Layer.REFERENCES.value and not curated(target, holder):
                    _depend(dependencies, self.graph, target, holder, data)

    def _forget_derived(self) -> None:
        """Drop what is derived from the graph; it is derived again on first use."""
        for name in ("linked", "referenced", "everything", "topology", "types"):
            self.__dict__.pop(name, None)

    def asset(self, key: str) -> Asset:
        describe(self.graph, [key])
        data = self.graph.node(key)
        name = data["name"]
        # Components read better with their device: `dmi01-akron-rtr01 Tunnel0`.
        if parent := self.parent(key):
            describe(self.graph, [parent])
            name = f"{self.graph.node(parent)['name']} {name}"
        return Asset(key, data["model"], str(data["verbose_name"]), name, data["url"], data.get("site", ""))

    def resolve(self, key: str) -> models.Model:
        """The NetBox object behind a graph key such as `dcim.device:9`."""
        label, pk = key.split(":")
        return apps.get_model(label).objects.get(pk=pk)

    def contains(self, obj: models.Model) -> bool:
        return node_key(obj) in self.dependencies

    def parent(self, key: str) -> str | None:
        """The object that a component, a module, a port mapping or a component template is part of."""
        if relations := owner_relations(self.graph.node(key)["model"]):
            return next((owner for owner, _, data in self.graph.in_edges(key) if data["relation"] in relations), None)
        return None

    def own_components(self, key: str) -> set[str]:
        """The parts of the source (interfaces, ports, templates) are the source: they stay in the paths, not in the results."""
        return {child for child in self.graph.successors(key) if self.parent(child) == key}

    def _edge(self, graph: KeyedGraph, previous: str, current: str) -> dict:
        """The edge between two steps of a path, whichever way it points."""
        return graph.edge(previous, current) or graph.edge(current, previous)

    def _steps(self, path: list[str], graph: KeyedGraph) -> tuple[PathStep, ...]:
        return tuple(
            PathStep(self.asset(current), edge["layer"], edge.get("label", ""), relation_name(edge["relation"]))
            for previous, current in pairwise(path)
            for edge in (self._edge(graph, previous, current),)
        )

    def _search_graph(self, direction: Direction) -> KeyedGraph:
        return self.referenced if direction == Direction.ANY else self.dependencies

    def _listed(self, target: str, neighbors: Callable[[str], list[str]], seen: set[str], skipped: set[str], limits: Limits) -> bool:
        """A result of the search: a part is listed only when its owner is not, unless its type was asked for."""
        if target in skipped:
            return False
        if limits.target_models:
            return self.graph.node(target)["model"] in limits.target_models
        owner = self.parent(target)
        # The owner of a part is found before it, or one hop after it, next to it.
        return owner is None or owner in skipped or not (owner in seen or owner in neighbors(target))

    def _reach(self, key: str, direction: Direction, limits: Limits) -> tuple[list[ImpactedAsset], bool]:
        """The closest results first, and whether some were cut.

        A breadth-first search, one hop at a time, that stops as soon as it holds more results than the max: on a large
        network a shared object reaches most of the graph, and only the closest results are kept anyway.
        """
        graph = self._search_graph(direction)

        def neighbors(node: str) -> list[str]:
            return graph.neighbors(node, reverse=direction == Direction.UPSTREAM, layers=limits.layers)

        skipped = {key} | self.own_components(key)
        previous: dict[str, str] = {}
        seen, layer, found, depth = {key}, [key], [], 0
        cap = None if limits.max_results is None else limits.max_results + 1

        def order(target: str) -> tuple[tuple[int, int, str], int]:
            data = self.graph.node(target)
            return model_order(data["model"]), data["pk"]

        while layer and (limits.max_depth is None or depth < limits.max_depth) and (cap is None or len(found) < cap):
            depth += 1
            next_layer = []
            for node in layer:
                for neighbor in neighbors(node):
                    if neighbor not in seen:
                        seen.add(neighbor)
                        previous[neighbor] = node
                        next_layer.append(neighbor)
            listed = [target for target in next_layer if self._listed(target, neighbors, seen, skipped, limits)]
            # The last hop can hold far more results than the max: only the first ones, in a stable order, need a name.
            room = None if cap is None else cap - len(found)
            found += sorted(listed, key=order) if room is None or len(listed) <= room else heapq.nsmallest(room, listed, key=order)
            layer = next_layer

        truncated = limits.max_results is not None and len(found) > limits.max_results
        paths = {target: self._path_to(target, previous, key) for target in found[: limits.max_results]}
        describe(self.graph, {step for path in paths.values() for step in path})
        items = [ImpactedAsset(self.asset(target), len(path) - 1, self._steps(path, graph), tuple(path)) for target, path in paths.items()]
        return sorted(items, key=lambda item: (item.hops, item.asset.name, item.asset.key)), truncated

    @staticmethod
    def _path_to(target: str, previous: dict[str, str], source: str) -> list[str]:
        path = [target]
        while path[-1] != source:
            path.append(previous[path[-1]])
        return path[::-1]

    def _require(self, obj: models.Model) -> str:
        key = node_key(obj)
        if key not in self.dependencies:
            raise ValueError(f"{obj._meta.verbose_name} {obj} is not part of the dependency graph")
        return key

    def dependencies_of(self, obj: models.Model, direction: Direction = Direction.DOWNSTREAM, limits: Limits = NO_LIMITS) -> Reach:
        key = self._require(obj)
        items, truncated = self._reach(key, direction, limits)
        reach = Reach(self.asset(key), direction, items, truncated)
        reach.visual = self.visual(key, {item.asset.key: Role.TARGET for item in items}, [item.keys for item in items])
        return reach

    def change_impact(self, obj: models.Model, limits: Limits = NO_LIMITS) -> ChangeImpact:
        """What a change on the object impacts and what it depends on, within the limits, closest first."""
        key = self._require(obj)
        # Loads the name of the source, which the reasons of its contacts need.
        source = self.asset(key)
        dependents, dependents_truncated = self._reach(key, Direction.DOWNSTREAM, limits)
        dependencies, dependencies_truncated = self._reach(key, Direction.UPSTREAM, limits)
        notified = {key} | {item.asset.key for item in dependents if item.asset.model != "ipam.ipaddress"}
        contacts = sorted(
            (Contact(self.asset(contact), reason) for contact, reason in contacts_for(self.graph, notified).items()),
            key=lambda contact: contact.asset.name,
        )
        roles = {item.asset.key: Role.DEPENDENCY for item in dependencies} | {item.asset.key: Role.DEPENDENT for item in dependents}
        impact = ChangeImpact(source, dependents, dependencies, contacts, dependents_truncated, dependencies_truncated)
        impact.visual = self.visual(key, roles, [item.keys for item in [*dependents, *dependencies]])
        return impact

    def paths_between(self, a: models.Model, b: models.Model, max_hops: int = 10, max_paths: int = 10, shortest_only: bool = True) -> Connection:
        """How two objects are linked: a dependency in one direction first, else a curated link, else a reference, else a shared context."""
        key_a, key_b = node_key(a), node_key(b)
        # By name: a view is built on first use, and most answers need the first ones only.
        searches = (
            (LinkKind.DEPENDS, "dependencies", key_a, key_b),
            (LinkKind.DEPENDS, "dependencies", key_b, key_a),
            (LinkKind.LINKED, "linked", key_a, key_b),
            (LinkKind.LINKED, "referenced", key_a, key_b),
            (LinkKind.LINKED, "everything", key_a, key_b),
        )
        for kind, view, source, target in searches:
            graph = getattr(self, view)
            paths = self._simple_paths(graph, source, target, max_hops, max_paths, shortest_only)
            if paths:
                describe(self.graph, {key for path in paths for key in path})
                visual = self.visual(source, {target: Role.TARGET}, paths)
                return Connection(kind, self.asset(source), self.asset(target), tuple(self._steps(path, graph) for path in paths), tuple(map(tuple, paths)), visual)
        return Connection(LinkKind.NONE, None, None, (), (), {})

    def _simple_paths(self, graph: KeyedGraph, source: str, target: str, max_hops: int, max_paths: int, shortest_only: bool) -> list[list[str]]:
        if source not in graph or target not in graph:
            return []
        paths: list[list[str]] = []
        for path in islice(shortest_simple_paths(graph, source, target), max_paths):
            too_long = len(path) - 1 > max_hops
            longer_than_shortest = shortest_only and paths and len(path) > len(paths[0])
            if too_long or longer_than_shortest:
                break
            paths.append(path)
        return paths

    #
    # Visualization
    #

    def visual(self, source: str, roles: dict[str, Role], paths: list) -> dict:
        """The source, the results and every object on their paths; edges keep their real direction."""
        own = self.own_components(source)
        on_path = {key for path in paths for key in path} - own
        # IP addresses would crowd the drawing, so only a searched-for address or the source is drawn.
        keys = {key for key in on_path | set(roles) if self.graph.node(key)["model"] != "ipam.ipaddress" or roles.get(key) == Role.TARGET}
        keys.add(source)
        describe(self.graph, keys)
        # The source wins over a result role, and a result role over "on a path".
        states = {key: Role.PATH for key in keys} | {key: role for key, role in roles.items() if key in keys} | {source: Role.SOURCE}

        edges: dict[tuple[str, str], dict] = {}
        for path in paths:
            for previous, current in pairwise(path):
                u, v = (source if previous in own else previous), (source if current in own else current)
                if u == v or u not in keys or v not in keys:
                    continue
                if self.dependencies.has_edge(previous, current) or self.dependencies.has_edge(current, previous):
                    forward = self.dependencies.has_edge(previous, current)
                    data = self.dependencies.edge(previous, current) if forward else self.dependencies.edge(current, previous)
                    u, v = (u, v) if forward else (v, u)
                else:
                    views = (getattr(self, view) for view in ("linked", "referenced", "everything"))
                    graph = next(graph for graph in views if graph.has_edge(previous, current))
                    data = self._edge(graph, previous, current)
                edges.setdefault((u, v), data)
        return {
            "nodes": [
                {
                    "id": key,
                    "label": self.asset(key).name,
                    "type": self.graph.node(key)["verbose_name"],
                    "model": self.graph.node(key)["model"],
                    "state": states[key].value,
                    "url": self.graph.node(key)["url"],
                }
                for key in sorted(keys)
            ],
            "edges": [
                {"source": u, "target": v, "layer": data["layer"], "relation": relation_name(data["relation"]), "label": data.get("label", "")}
                for (u, v), data in edges.items()
            ],
            "own": sorted(own),
            "source": source,
        }
