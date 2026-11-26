"""One graph per process, built once and kept up to date from the NetBox change log.

The change log (`core.ObjectChange`) is the event stream: every web and background worker writes to it, so each
process can catch up with changes made anywhere, with one query per request.
"""

import threading
import time
from collections import defaultdict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import networkx as nx
from core.choices import ObjectChangeActionChoices
from core.models import ObjectChange
from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.db.models import Max, Q

from .graph import Layer, add_key_node, build_graph
from .impact import Explorer, _depend, dependency_graph
from .references import ReferenceReader, add_references
from .relations import LINK_MODELS
from .simulation import get_settings

# A change on these models can move a cable orientation, a power path, a root, a tunnel role or a contact, which the
# curated layers compute over the whole graph, so their layers are built again.
CURATED_MODELS = frozenset({
    "circuits.circuit", "circuits.circuittermination", "circuits.circuittype", "circuits.providernetwork",
    "dcim.cable", "dcim.consoleport", "dcim.consoleserverport", "dcim.device", "dcim.devicerole", "dcim.frontport",
    "dcim.interface", "dcim.portmapping", "dcim.powerfeed", "dcim.poweroutlet", "dcim.powerpanel", "dcim.powerport",
    "dcim.rearport", "dcim.site",
    "ipam.ipaddress", "ipam.vlan",
    "tenancy.contact", "tenancy.contactassignment",
    "virtualization.cluster", "virtualization.virtualmachine", "virtualization.vminterface",
    "vpn.l2vpn", "vpn.l2vpntermination", "vpn.tunnel", "vpn.tunneltermination",
})

# A change on these models changes which fields hold references, so the whole graph is built again.
SCHEMA_MODELS = frozenset({
    "extras.customfield",
    "netbox_custom_objects.customobjecttype", "netbox_custom_objects.customobjecttypefield",
})


@dataclass
class Changes:
    """The changes read from the change log, grouped by what they require."""

    objects: dict[str, dict[int, str]]
    link_models: set[str]
    curated: bool
    schema: bool


def read_changes(rows: list[tuple[int, int, int, str]]) -> Changes:
    changes = Changes(objects=defaultdict(dict), link_models=set(), curated=False, schema=False)
    for _, content_type_id, object_id, action in rows:
        model = ContentType.objects.get_for_id(content_type_id).model_class()
        if model is None:
            continue
        label = model._meta.label_lower
        changes.schema |= label in SCHEMA_MODELS
        changes.curated |= label in CURATED_MODELS
        if label in LINK_MODELS:
            changes.link_models.add(label)
        changes.objects[label][object_id] = action
    return changes


def _references_into(graph: nx.MultiDiGraph, key: str, source: str | None = None) -> list[tuple[str, str, int]]:
    return [
        (target, key, edge_key)
        for target, _, edge_key, data in graph.in_edges(key, keys=True, data=True)
        if data["layer"] == Layer.REFERENCES.value and (source is None or data.get("source") == source)
    ]


def apply_changes(explorer: Explorer, changes: Changes) -> None:
    """Update the graph in place: the references of each changed object, then the curated layers if needed."""
    graph = explorer.graph
    reader = ReferenceReader(get_settings().reference_excluded_models)
    touched: set[str] = set()

    for label, actions in changes.objects.items():
        model = apps.get_model(label)
        for pk, action in actions.items():
            key = f"{label}:{pk}"
            if key not in graph:
                continue
            touched.add(key)
            # A renamed object gets its name loaded again when it is shown.
            graph.nodes[key].pop("name", None)
            graph.nodes[key].pop("url", None)
            if action == ObjectChangeActionChoices.ACTION_DELETE:
                graph.remove_node(key)
            else:
                graph.remove_edges_from(_references_into(graph, key))
        alive = [pk for pk, action in actions.items() if action != ObjectChangeActionChoices.ACTION_DELETE]
        if alive:
            touched |= add_references(graph, reader.references_of(model, alive))

    # A deleted link record does not say which object it linked, so every link of that model is read again.
    for label in changes.link_models:
        for target, holder, edge_key in [edge for key in list(graph) for edge in _references_into(graph, key, source=label)]:
            graph.remove_edge(target, holder, edge_key)
            touched.add(holder)
        touched |= add_references(graph, reader.link_references(apps.get_model(label)))

    if changes.curated:
        _rebuild_curated(explorer)
    else:
        _update_dependencies(explorer, touched)
    explorer.forget_views()


def _rebuild_curated(explorer: Explorer) -> None:
    """Build the curated layers again and keep the references layer, with the names already loaded."""
    graph = build_graph()
    for target, holder, data in explorer.graph.edges(data=True):
        if data["layer"] == Layer.REFERENCES.value:
            add_key_node(graph, target)
            add_key_node(graph, holder)
            graph.add_edge(target, holder, **data)
    for key, data in explorer.graph.nodes(data=True):
        if key in graph and "name" in data and "name" not in graph.nodes[key]:
            graph.nodes[key].update(name=data["name"], url=data["url"])
    explorer.graph = graph
    explorer.dependencies = dependency_graph(graph)


def _update_dependencies(explorer: Explorer, holders: set[str]) -> None:
    """Re-derive the dependency edges into each changed holder, with the same rule as `dependency_graph`."""
    dependencies = explorer.dependencies

    def curated(a: str, b: str) -> bool:
        return any(
            dependencies.has_edge(u, v) and dependencies.edges[u, v]["layer"] != Layer.REFERENCES.value
            for u, v in ((a, b), (b, a))
        )

    for holder in holders:
        if holder not in explorer.graph:
            if holder in dependencies:
                dependencies.remove_node(holder)
            continue
        if holder in dependencies:
            dependencies.remove_edges_from([
                (target, holder) for target, _, data in dependencies.in_edges(holder, data=True)
                if data["layer"] == Layer.REFERENCES.value
            ])
        for target, _, data in explorer.graph.in_edges(holder, data=True):
            if data["layer"] == Layer.REFERENCES.value and not curated(target, holder):
                _depend(dependencies, explorer.graph, target, holder, data)


def missing_ranges(seen: Iterable[int], low: int, high: int) -> list[tuple[int, int]]:
    """The ranges of change log keys from `low` to `high`, both included, that are not in `seen`."""
    ranges: list[tuple[int, int]] = []
    for pk in sorted(pk for pk in seen if low <= pk <= high):
        if pk > low:
            ranges.append((low, pk - 1))
        low = pk + 1
    if low <= high:
        ranges.append((low, high))
    return ranges


@dataclass
class _State:
    explorer: Explorer
    last_change: int
    built_at: float
    # Change log keys below `last_change` not read yet: a transaction gets its key when it writes and becomes visible
    # when it commits, so a lower key can appear after a higher one. A rolled back transaction leaves a gap for good.
    gaps: list[tuple[int, int]]


class GraphCache:
    """The graph of this process: built on first use, then updated from the change log before each use."""

    def __init__(self):
        self._lock = threading.RLock()
        self._state: _State | None = None
        self.builds = 0

    def invalidate(self) -> None:
        with self._lock:
            self._state = None

    @contextmanager
    def explorer(self) -> Iterator[Explorer]:
        """The up-to-date explorer; requests of this process use it one at a time, because updates change it in place."""
        with self._lock:
            self._sync()
            yield self._state.explorer

    def _sync(self) -> None:
        settings = get_settings()
        state = self._state
        if state is None or time.monotonic() - state.built_at > settings.graph_max_age:
            self._build()
            return
        pending = Q(pk__gt=state.last_change)
        for low, high in state.gaps:
            pending |= Q(pk__range=(low, high))
        rows = list(
            ObjectChange.objects.filter(pending)
            .order_by("pk")
            .values_list("pk", "changed_object_type_id", "changed_object_id", "action")[: settings.graph_max_changes + 1]
        )
        if not rows:
            return
        changes = read_changes(rows)
        if len(rows) > settings.graph_max_changes or changes.schema:
            self._build()
            return
        # The graph reads the current state of each changed object, so the order of the changes does not matter.
        apply_changes(state.explorer, changes)
        seen = {row[0] for row in rows}
        last_change = max(state.last_change, rows[-1][0])
        state.gaps = [gap for low, high in state.gaps for gap in missing_ranges(seen, low, high)]
        state.gaps += missing_ranges(seen, state.last_change + 1, last_change)
        state.last_change = last_change
        if len(state.gaps) > settings.graph_max_changes:
            self._build()

    def _build(self) -> None:
        # Read the position in the change log first: a change made during the build is applied again, which is harmless.
        # A transaction still open holds a key below that position: the recent keys not visible yet are gaps to read again.
        window = get_settings().graph_max_changes
        last_change = ObjectChange.objects.aggregate(last=Max("pk"))["last"] or 0
        recent = ObjectChange.objects.filter(pk__gt=last_change - window).values_list("pk", flat=True)
        gaps = missing_ranges(recent, max(last_change - window + 1, 1), last_change)
        self._state = _State(Explorer(), last_change, time.monotonic(), gaps)
        self.builds += 1

GRAPH = GraphCache()
