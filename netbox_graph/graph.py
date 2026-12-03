from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum, StrEnum

from circuits.models import Circuit, CircuitTermination, ProviderNetwork
from dcim.models import CablePath, Device, PowerFeed, PowerOutlet, PowerPanel, PowerPort, Site
from dcim.utils import decompile_path_node
from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.urls import NoReverseMatch
from ipam.models import VLAN, IPAddress
from tenancy.models import ContactAssignment
from virtualization.models import VirtualMachine
from vpn.models import L2VPNTermination, TunnelTermination

from .keyed import Edge, KeyedGraph
from .settings import Settings


class NameState(StrEnum):
    """Whether the name and URL of a node are loaded.

    A node gets its state when it is added; after that, only `describe` and `mark_stale` change it, and `copy_names`
    carries it to a new graph. A node keeps its last name while it is stale, so a reader always finds a name once loaded.
    """

    KEY_ONLY = "key only"  # added by its key, as the references layer does; no name yet
    NAMED = "named"
    STALE = "stale"  # changed since its name was loaded: `describe` loads it again
    MISSING = "missing"  # the key points to an object that no longer exists


class Role(StrEnum):
    """How the drawing shows an object; the graph script styles each value, and the legends name them."""

    SOURCE = "source"
    TARGET = "target"
    PATH = "path"
    DEPENDENT = "dependent"
    DEPENDENCY = "dependency"
    FAILED = "failed"
    DOWN = "down"
    DEGRADED = "degraded"
    HEALTHY = "ok"
    NOTIFY = "notify"


class Layer(str, Enum):
    PHYSICAL = "physical"
    POWER = "power"
    VIRTUALIZATION = "virtualization"
    SERVICES = "services"
    REFERENCES = "references"
    CONTEXT = "context"


def node_key(obj: models.Model) -> str:
    return f"{obj._meta.label_lower}:{obj.pk}"


@dataclass(frozen=True)
class Mention:
    """An object named in a reason; the permission filter hides its name from a user who may not view it."""

    key: str
    name: str


# A reason is text and mentions, such as ("no power (fed by ", Mention("dcim.device:41", "pdu01"), ")").
Reason = tuple[str | Mention, ...]


def reason_text(reason: Reason) -> str:
    return "".join(part if isinstance(part, str) else part.name for part in reason)


def listing(mentions: Iterable[Mention]) -> Reason:
    """The mentions in name order, separated by commas."""
    parts: list[str | Mention] = []
    for mention in sorted(set(mentions), key=lambda mention: mention.name):
        parts += [", ", mention] if parts else [mention]
    return tuple(parts)


def add_node(graph: KeyedGraph, obj: models.Model, **attrs) -> str:
    key = node_key(obj)
    if key not in graph:
        graph.add_node(key, {
            "model": obj._meta.label_lower,
            "pk": obj.pk,
            "name": str(obj),
            "url": obj.get_absolute_url(),
            "name_state": NameState.NAMED,
            "verbose_name": str(obj._meta.verbose_name),
            **attrs,
        })
    return key


def add_key_node(graph: KeyedGraph, key: str) -> str:
    """A node known only by its key; `describe` loads its name and URL when it is shown."""
    if key not in graph:
        label, pk = key.split(":")
        graph.add_node(key, {"model": label, "pk": int(pk), "name_state": NameState.KEY_ONLY, "verbose_name": str(apps.get_model(label)._meta.verbose_name)})
    return key


def describe(graph: KeyedGraph, keys: Iterable[str]) -> None:
    """Load the name and URL of the given nodes that have none yet or a stale one, with one query per model."""
    pending: dict[str, set[int]] = defaultdict(set)
    for key in keys:
        data = graph.node(key)
        if data["name_state"] in (NameState.KEY_ONLY, NameState.STALE):
            pending[data["model"]].add(data["pk"])
    for label, pks in pending.items():
        found = {obj.pk: obj for obj in apps.get_model(label)._default_manager.filter(pk__in=pks)}
        for pk in pks:
            if obj := found.get(pk):
                graph.node(f"{label}:{pk}").update(name=str(obj), url=_url(obj), name_state=NameState.NAMED)
            else:
                # A generic key or a custom field can point to an object that no longer exists.
                graph.node(f"{label}:{pk}").update(name=f"{label}:{pk} (missing)", url="", name_state=NameState.MISSING)


def mark_stale(graph: KeyedGraph, key: str) -> None:
    """A changed object: its name is loaded again the next time it is shown."""
    data = graph.node(key)
    if data["name_state"] in (NameState.NAMED, NameState.MISSING):
        data["name_state"] = NameState.STALE


def copy_names(source: KeyedGraph, target: KeyedGraph) -> None:
    """Carry the loaded names to a new graph, for the nodes that it adds by their key only."""
    for key, data in target.nodes():
        if data["name_state"] == NameState.KEY_ONLY and key in source and (loaded := source.node(key))["name_state"] != NameState.KEY_ONLY:
            data.update(name=loaded["name"], url=loaded["url"], name_state=loaded["name_state"])


def _url(obj: models.Model) -> str:
    # Component templates and some link records have no page of their own.
    try:
        return obj.get_absolute_url()
    except (AttributeError, NoReverseMatch):
        return ""


def add_edge(graph: KeyedGraph, supplier: str, dependent: str, layer: Layer, relation: str, **attrs) -> None:
    """Edges point from what is needed to what needs it; `relation` is the model label that carries the link."""
    graph.add_edge(supplier, dependent, {"layer": layer.value, "relation": relation, **attrs})


def build_graph() -> KeyedGraph:
    graph = KeyedGraph()
    _add_devices_and_circuits(graph)
    _add_physical_layer(graph)
    _add_power_layer(graph)
    _add_virtualization_layer(graph)
    _add_services_layer(graph)
    _add_context_layer(graph)
    return graph


def edges_by_layer(graph: KeyedGraph) -> dict[Layer, list[Edge]]:
    """The edges of each layer, read in one pass: an analysis reads several layers, and each pass reads every edge."""
    grouped: dict[str, list[Edge]] = defaultdict(list)
    for edge in graph.edges():
        grouped[edge[2]["layer"]].append(edge)
    return {layer: grouped[layer.value] for layer in Layer}


def physical_graph(graph: KeyedGraph, cabling: list[Edge]) -> KeyedGraph:
    """Undirected view of the cabling, from the edges of the physical layer: every device, circuit and provider network, even uncabled ones."""
    physical = KeyedGraph(directed=False)
    physical.add_nodes(
        (key, data) for key, data in graph.nodes()
        if data["model"] in ("dcim.device", "circuits.circuit", "circuits.providernetwork")
    )
    physical.add_edges(cabling)
    return physical


#
# Roots: where traffic must be able to reach
#

def find_roots(physical: KeyedGraph, settings: Settings) -> set[str]:
    roots = {key for key, data in physical.nodes() if data.get("role") in settings.root_roles}
    if settings.root_provider_networks:
        roots |= {key for key, data in physical.nodes() if data["model"] == "circuits.providernetwork"}
    roots |= {key for key, data in physical.nodes() if data.get("circuit_type") in settings.root_circuit_types}

    # A site that cannot reach any root uses its highest-tier devices as roots, so its devices still have a direction.
    reachable = reachable_from(physical, roots)
    devices_by_site: dict[str, list[str]] = defaultdict(list)
    for key, data in physical.nodes():
        if data["model"] == "dcim.device":
            devices_by_site[data["site"]].append(key)
    for devices in devices_by_site.values():
        if reachable.intersection(devices):
            continue
        for role in settings.role_tiers:
            tier = [key for key in devices if physical.node(key)["role"] == role]
            if tier:
                roots.update(tier)
                break
    return roots


def reachable_from(physical: KeyedGraph, roots: Iterable[str]) -> set[str]:
    reachable: set[str] = set()
    for root in roots:
        if root in physical and root not in reachable:
            reachable |= physical.component(root)
    return reachable


#
# Nodes
#

def _add_devices_and_circuits(graph: KeyedGraph) -> None:
    for device in Device.objects.select_related("role", "site"):
        add_node(graph, device, role=device.role.slug, site=device.site.name, site_pk=device.site_id)

    circuit_sites: dict[int, set[str]] = defaultdict(set)
    for termination in CircuitTermination.objects.select_related("_site"):
        if termination._site:
            circuit_sites[termination.circuit_id].add(termination._site.name)
    for circuit in Circuit.objects.select_related("type"):
        add_node(graph, circuit, site=", ".join(sorted(circuit_sites[circuit.pk])), circuit_type=circuit.type.slug)

    for network in ProviderNetwork.objects.all():
        add_node(graph, network, site="")


#
# Physical: one edge per cable (or circuit hop) between the objects that own each end of a traced path
#

@dataclass(frozen=True)
class PathHop:
    owner: str | None
    name: str
    cable: int | None = None


# Path elements whose owner is the parent device; other elements own themselves or belong to a circuit.
DEVICE_COMPONENT_MODELS = ("dcim.interface", "dcim.frontport", "dcim.rearport", "dcim.consoleport", "dcim.consoleserverport", "dcim.powerport", "dcim.poweroutlet")


def _resolve_path_elements(paths: list[CablePath]) -> dict[tuple[int, int], PathHop]:
    by_type: dict[int, set[int]] = defaultdict(set)
    for path in paths:
        for step in path.path:
            for element in step:
                content_type_id, object_id = decompile_path_node(element)
                by_type[content_type_id].add(object_id)

    hops: dict[tuple[int, int], PathHop] = {}
    for content_type_id, object_ids in by_type.items():
        model = ContentType.objects.get_for_id(content_type_id).model_class()
        label = model._meta.label_lower
        for obj in model.objects.filter(pk__in=object_ids):
            if label in DEVICE_COMPONENT_MODELS:
                hop = PathHop(owner=f"dcim.device:{obj.device_id}", name=obj.name)
            elif label == "circuits.circuittermination":
                hop = PathHop(owner=f"circuits.circuit:{obj.circuit_id}", name=f"term {obj.term_side}")
            elif label == "dcim.cable":
                hop = PathHop(owner=None, name=str(obj), cable=obj.pk)
            else:
                hop = PathHop(owner=node_key(obj), name=str(obj))
            hops[(content_type_id, obj.pk)] = hop
    return hops


def _path_segments(path: CablePath, hops: dict[tuple[int, int], PathHop]):
    """Yield (owner A, owner B, cable pks, A port, B port) for each hop of a path that changes owner."""
    previous: list[PathHop] = []
    cables: list[int] = []
    for step in path.path:
        step_hops = [hops[decompile_path_node(element)] for element in step if decompile_path_node(element) in hops]
        if not step_hops:
            continue
        if step_hops[0].cable is not None:
            cables = [hop.cable for hop in step_hops]
            continue
        for before in previous:
            for after in step_hops:
                if before.owner != after.owner:
                    yield before.owner, after.owner, tuple(sorted(cables)), before.name, after.name
        previous, cables = step_hops, []


def _add_physical_layer(graph: KeyedGraph) -> None:
    power_type_ids = {ContentType.objects.get_for_model(model).pk for model in (PowerPort, PowerOutlet, PowerFeed)}
    paths = [path for path in CablePath.objects.all() if path.path and decompile_path_node(path.path[0][0])[0] not in power_type_ids]
    hops = _resolve_path_elements(paths)

    # Each path is traced from both ends, so the same hop shows up twice.
    seen: set[tuple[frozenset[str], tuple[int, ...]]] = set()
    for path in paths:
        for owner_a, owner_b, cables, port_a, port_b in _path_segments(path, hops):
            key = (frozenset((owner_a, owner_b)), cables)
            if key in seen or owner_a not in graph or owner_b not in graph:
                continue
            seen.add(key)
            relation = "dcim.cable" if cables else "circuits.circuittermination"
            add_edge(graph, owner_a, owner_b, Layer.PHYSICAL, relation, cables=cables, label=f"{port_a} - {port_b}")


#
# Power: panel -> feed -> PDU -> device
#

def _add_power_layer(graph: KeyedGraph) -> None:
    for panel in PowerPanel.objects.select_related("site"):
        add_node(graph, panel, site=panel.site.name, site_pk=panel.site_id)
    for feed in PowerFeed.objects.select_related("power_panel__site"):
        add_node(graph, feed, site=feed.power_panel.site.name, site_pk=feed.power_panel.site_id)
        add_edge(graph, node_key(feed.power_panel), node_key(feed), Layer.POWER, "dcim.powerpanel")

    # CablePath.destinations loads each path on its own, so the last hop of every path is resolved in bulk instead.
    ports = [port for port in PowerPort.objects.filter(_path__isnull=False).select_related("_path") if port._path.is_complete]
    hops = _resolve_path_elements([port._path for port in ports])
    for port in ports:
        for element in port._path.path[-1]:
            content_type_id, object_id = decompile_path_node(element)
            supplier = hops.get((content_type_id, object_id))
            if supplier is None or supplier.owner is None:
                continue
            add_edge(
                graph,
                supplier.owner,
                f"dcim.device:{port.device_id}",
                Layer.POWER,
                ContentType.objects.get_for_id(content_type_id).model_class()._meta.label_lower,
                cables=(port.cable_id,),
                label=f"{supplier.name} - {port.name}",
            )


#
# Virtualization: host device -> cluster -> VM, and host device -> pinned VM
#

def _add_virtualization_layer(graph: KeyedGraph) -> None:
    for device in Device.objects.filter(cluster__isnull=False).select_related("cluster___site"):
        add_node(graph, device.cluster, site=device.cluster._site.name if device.cluster._site else "")
        add_edge(graph, node_key(device), node_key(device.cluster), Layer.VIRTUALIZATION, "virtualization.cluster")

    for vm in VirtualMachine.objects.select_related("cluster___site", "site"):
        add_node(graph, vm, site=vm.site.name if vm.site else "")
        if vm.cluster:
            add_node(graph, vm.cluster, site=vm.cluster._site.name if vm.cluster._site else "")
            add_edge(graph, node_key(vm.cluster), node_key(vm), Layer.VIRTUALIZATION, "virtualization.virtualmachine")
        if vm.device_id:
            add_edge(graph, f"dcim.device:{vm.device_id}", node_key(vm), Layer.VIRTUALIZATION, "virtualization.virtualmachine")


#
# Services: device -> interface -> tunnel / L2VPN / IP, and interface -> VLAN -> L2VPN
#

def _parent_key(interface: models.Model) -> str:
    if interface._meta.label_lower == "virtualization.vminterface":
        return f"virtualization.virtualmachine:{interface.virtual_machine_id}"
    return f"dcim.device:{interface.device_id}"


INTERFACE_MODELS = ("dcim.interface", "virtualization.vminterface")
INTERFACE_OWNER_MODELS = ("dcim.device", "virtualization.virtualmachine")


def interface_owner(graph: KeyedGraph, key: str) -> str:
    """The device or VM of an interface; other layers add more predecessors, so the model tells them apart."""
    return next(p for p in graph.predecessors(key) if graph.node(p)["model"] in INTERFACE_OWNER_MODELS)


def _add_interface(graph: KeyedGraph, interface: models.Model) -> str:
    key = add_node(graph, interface)
    if not graph.has_edge(_parent_key(interface), key):
        add_edge(graph, _parent_key(interface), key, Layer.SERVICES, interface._meta.label_lower)
    return key


def _add_services_layer(graph: KeyedGraph) -> None:
    for termination in TunnelTermination.objects.select_related("tunnel").prefetch_related("termination"):
        interface_key = _add_interface(graph, termination.termination)
        tunnel_key = add_node(graph, termination.tunnel)
        add_edge(graph, interface_key, tunnel_key, Layer.SERVICES, "vpn.tunneltermination", role=termination.role)

    for termination in L2VPNTermination.objects.select_related("l2vpn").prefetch_related("assigned_object"):
        assigned = termination.assigned_object
        if isinstance(assigned, VLAN):
            source_key = add_node(graph, assigned, site=assigned.site.name if assigned.site else "")
            interfaces = [*assigned.interfaces_as_tagged.all(), *assigned.interfaces_as_untagged.all(),
                          *assigned.vminterfaces_as_tagged.all(), *assigned.vminterfaces_as_untagged.all()]
            for interface in interfaces:
                add_edge(graph, _add_interface(graph, interface), source_key, Layer.SERVICES, "ipam.vlan")
        else:
            source_key = _add_interface(graph, assigned)
        add_edge(graph, source_key, add_node(graph, termination.l2vpn), Layer.SERVICES, "vpn.l2vpntermination")

    for address in IPAddress.objects.filter(assigned_object_id__isnull=False).prefetch_related("assigned_object"):
        interface = address.assigned_object
        if interface is None or not hasattr(interface, "name"):
            continue
        add_edge(graph, _add_interface(graph, interface), add_node(graph, address), Layer.SERVICES, "ipam.ipaddress")


#
# Context: site -> device and contact -> object; these never propagate a failure
#

def _add_context_layer(graph: KeyedGraph) -> None:
    for site in Site.objects.filter(devices__isnull=False).distinct():
        site_key = add_node(graph, site)
        for device_pk in site.devices.values_list("pk", flat=True):
            add_edge(graph, site_key, f"dcim.device:{device_pk}", Layer.CONTEXT, "dcim.site")

    for assignment in ContactAssignment.objects.select_related("contact", "role", "object_type"):
        target_key = f"{assignment.object_type.app_label}.{assignment.object_type.model}:{assignment.object_id}"
        if target_key not in graph:
            continue
        add_edge(graph, add_node(graph, assignment.contact), target_key, Layer.CONTEXT, "tenancy.contactassignment",
                 role=str(assignment.role) if assignment.role else "")


def contacts_for(graph: KeyedGraph, keys: set[str]) -> dict[str, Reason]:
    """Contacts of the given objects and of the sites of the given devices, with the reason to notify each one."""
    concerned = set(keys)
    for key in keys:
        if key in graph and graph.node(key)["model"] == "dcim.device":
            concerned |= {site for site, _, data in graph.in_edges(key) if data["layer"] == Layer.CONTEXT.value}

    reasons: dict[str, list[Reason]] = defaultdict(list)
    for target in concerned:
        if target not in graph:
            continue
        for contact, _, data in graph.in_edges(target):
            if data["layer"] == Layer.CONTEXT.value and data["relation"] == "tenancy.contactassignment":
                role = f"{data['role']} contact" if data["role"] else "contact"
                reasons[contact].append((f"{role} of {graph.node(target)['verbose_name']} ", Mention(target, graph.node(target)["name"])))
    return {
        contact: tuple(part for index, line in enumerate(sorted(lines, key=reason_text)) for part in ((("; ",) if index else ()) + line))
        for contact, lines in reasons.items()
    }
