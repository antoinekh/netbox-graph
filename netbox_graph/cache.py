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
from enum import Enum

from core.choices import ObjectChangeActionChoices
from core.models import ObjectChange
from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.db.models import Max, Q

from .impact import Explorer, GraphEdit
from .references import Reference, ReferenceReader
from .relations import LINK_MODELS
from .settings import Settings, get_settings

# A change on these models can move a cable orientation, a power path, a root, a tunnel role or a contact, which the
# curated layers compute over the whole graph, so their layers are built again.
CURATED_MODELS = frozenset({
    "circuits.circuit", "circuits.circuittermination", "circuits.circuittype", "circuits.providernetwork",
    "dcim.cable", "dcim.consoleport", "dcim.consoleserverport", "dcim.device", "dcim.devicerole", "dcim.frontport",
    "dcim.interface", "dcim.portmapping", "dcim.powerfeed", "dcim.poweroutlet", "dcim.powerpanel", "dcim.powerport",
    "dcim.rearport", "dcim.site",
    "ipam.ipaddress", "ipam.vlan",
    "tenancy.contact", "tenancy.contactassignment", "tenancy.contactrole",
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
class Batch:
    """The change log entries not read yet, and the position in the change log once they are applied."""

    rows: list[tuple[int, int, int, str]]
    changes: Changes
    last_change: int
    gaps: list[tuple[int, int]]


class Update(Enum):
    """What the graph cache does before a request."""

    NONE = "none"
    REFERENCES = "references"  # read again the references of the changed objects
    CURATED = "curated"  # the same, then build the curated layers again
    FULL = "full"  # build the whole graph again


def choose_update(batch: Batch | None, settings: Settings) -> Update:
    """The one place that decides how the graph follows the change log; no batch means that there is no usable graph."""
    if batch is None:
        return Update.FULL
    if not batch.rows:
        return Update.NONE
    too_many = max(len(batch.rows), len(batch.gaps)) > settings.graph_max_changes
    if too_many or batch.changes.schema:
        return Update.FULL
    return Update.CURATED if batch.changes.curated else Update.REFERENCES


def plan(changes: Changes, update: Update) -> GraphEdit:
    """Read from the database what the changes do to the graph; the graph itself is not touched here."""
    reader = ReferenceReader(get_settings().reference_excluded_models)
    changed: set[str] = set()
    deleted: set[str] = set()
    references: list[Reference] = []
    for label, actions in changes.objects.items():
        alive = [pk for pk, action in actions.items() if action != ObjectChangeActionChoices.ACTION_DELETE]
        changed |= {f"{label}:{pk}" for pk in alive}
        deleted |= {f"{label}:{pk}" for pk, action in actions.items() if action == ObjectChangeActionChoices.ACTION_DELETE}
        if alive:
            references += reader.references_of(apps.get_model(label), alive)
    # A deleted link record does not say which object it linked, so every link of that model is read again.
    for label in changes.link_models:
        references += reader.link_references(apps.get_model(label))
    return GraphEdit(frozenset(changed), frozenset(deleted), frozenset(changes.link_models), tuple(references), update is Update.CURATED)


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
        usable = state is not None and time.monotonic() - state.built_at <= settings.graph_max_age
        batch = self._read_batch(state, settings) if usable else None
        update = choose_update(batch, settings)
        if update is Update.NONE:
            return
        if update is Update.FULL:
            self._build()
            return
        try:
            state.explorer.apply(plan(batch.changes, update))
        except Exception:
            # A graph changed halfway is never used again: the next request builds a new one.
            self._state = None
            raise
        state.last_change, state.gaps = batch.last_change, batch.gaps

    @staticmethod
    def _read_batch(state: _State, settings: Settings) -> Batch:
        pending = Q(pk__gt=state.last_change)
        for low, high in state.gaps:
            pending |= Q(pk__range=(low, high))
        rows = list(
            ObjectChange.objects.filter(pending)
            .order_by("pk")
            .values_list("pk", "changed_object_type_id", "changed_object_id", "action")[: settings.graph_max_changes + 1]
        )
        seen = {row[0] for row in rows}
        last_change = max(state.last_change, rows[-1][0]) if rows else state.last_change
        gaps = [gap for low, high in state.gaps for gap in missing_ranges(seen, low, high)]
        gaps += missing_ranges(seen, state.last_change + 1, last_change)
        # The graph reads the current state of each changed object, so the order of the changes does not matter.
        return Batch(rows, read_changes(rows), last_change, gaps)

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
