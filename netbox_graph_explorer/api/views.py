from dataclasses import asdict

from dcim.models import Device
from django.apps import apps
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from netbox.api.authentication import IsAuthenticatedOrLoginNotRequired
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from ..cache import GRAPH
from ..forms import failable_label
from ..graph import node_key
from ..impact import ChangeImpact, Connection, Direction, Limits, Reach, max_results_from, resolve_layers, resolve_types
from ..permissions import visible_change_impact, visible_connection, visible_reach, visible_report
from ..simulation import FAILABLE_MODELS, PORT_MODELS, ImpactReport, simulate_failure


def impact_as_dict(impact: ChangeImpact) -> dict:
    def items(assets) -> list[dict]:
        return [{**asdict(item.asset), "hops": item.hops, "path": [asdict(step) for step in item.path]} for item in assets]

    return {
        "source": asdict(impact.source),
        "truncated": {"impacted": impact.dependents_truncated, "depends_on": impact.dependencies_truncated},
        "counts": {title: len(group) for title, group in impact.groups(impact.dependents)},
        "impacted": items(impact.dependents),
        "depends_on": items(impact.dependencies),
        "contacts": [{**asdict(contact), "reason": reason} for contact, reason in impact.contacts],
        "graph": impact.visual,
    }


def reach_as_dict(reach: Reach) -> dict:
    return {
        "source": asdict(reach.source),
        "direction": reach.direction.value,
        "count": len(reach.items),
        "truncated": reach.truncated,
        "results": [{**asdict(item.asset), "depth": item.hops, "path": [asdict(step) for step in item.path]} for item in reach.items],
        "graph": reach.visual,
    }


def connection_as_dict(connection: Connection) -> dict:
    return {
        "kind": connection.kind,
        "start": asdict(connection.start) if connection.start else None,
        "end": asdict(connection.end) if connection.end else None,
        "paths": [[asdict(step) for step in path] for path in connection.paths],
        "graph": connection.visual,
    }


def report_as_dict(report: ImpactReport) -> dict:
    return {
        "failed": [asdict(impact) for impact in report.failed],
        "counts": {model: len(items) for groups in report.groups().values() for model, items in groups.items()},
        "impacted": {
            layer.value: {model: [asdict(impact) for impact in items] for model, items in groups.items()}
            for layer, groups in report.groups().items()
        },
        "graph": report.visual,
    }


def limits_from(params) -> Limits:
    """`types` (comma-separated, `vpn.tunnel` or `tunnel`), `layers`, `max_depth`, `max_results` (absent: the default, 0: no limit)."""
    try:
        return Limits(
            max_depth=int(params["max_depth"]) if params.get("max_depth") else None,
            max_results=max_results_from(int(params["max_results"]) if params.get("max_results") else None),
            target_models=resolve_types(params.get("types", "").split(",")),
            layers=resolve_layers(params.get("layers", "").split(",")),
        )
    except ValueError as error:
        raise ValidationError(str(error)) from error


def viewable_object(user, key: str):
    """The object behind `app_label.model:pk`, or a 404 when it does not exist or the user may not view it."""
    try:
        label, pk = key.split(":")
        model = apps.get_model(label)
    except (ValueError, LookupError) as error:
        raise ValidationError(f"{key!r} is not an object key like dcim.device:9") from error
    return get_object_or_404(model.objects.restrict(user, "view"), pk=pk)


class DeviceImpactView(APIView):
    # Read by NetBox's TokenPermissions to require dcim.view_device.
    queryset = Device.objects.all()

    def get(self, request, pk: int) -> Response:
        device = get_object_or_404(Device.objects.restrict(request.user, "view"), pk=pk)
        limits = limits_from(request.query_params)
        with GRAPH.explorer() as explorer:
            impact = explorer.change_impact(device, limits)
        return Response(impact_as_dict(visible_change_impact(impact, request.user)))


class DeviceFailureView(APIView):
    queryset = Device.objects.all()

    def get(self, request, pk: int) -> Response:
        device = get_object_or_404(Device.objects.restrict(request.user, "view"), pk=pk)
        with GRAPH.explorer() as explorer:
            report = simulate_failure([device], explorer.graph)
        return Response(report_as_dict(visible_report(report, request.user)))


class ObjectImpactView(APIView):
    """Change impact of any object in the graph: `?object=dcim.device:9&types=tunnel&max_depth=3&max_results=50`."""

    permission_classes = (IsAuthenticatedOrLoginNotRequired,)

    def get(self, request) -> Response:
        obj = viewable_object(request.user, request.query_params.get("object", ""))
        limits = limits_from(request.query_params)
        with GRAPH.explorer() as explorer:
            if not explorer.contains(obj):
                raise Http404(f"{obj} is not part of the dependency graph")
            impact = explorer.change_impact(obj, limits)
        return Response(impact_as_dict(visible_change_impact(impact, request.user)))


class DependenciesView(APIView):
    """Dependency mode: `?source=dcim.powerfeed:51&types=virtualization.virtualmachine&direction=downstream&max_depth=6`."""

    permission_classes = (IsAuthenticatedOrLoginNotRequired,)

    def get(self, request) -> Response:
        params = request.query_params
        obj = viewable_object(request.user, params.get("source", ""))
        try:
            direction = Direction(params.get("direction", Direction.DOWNSTREAM.value))
        except ValueError as error:
            raise ValidationError(f"direction must be one of {[d.value for d in Direction]}") from error
        limits = limits_from(params)
        with GRAPH.explorer() as explorer:
            if not explorer.contains(obj):
                raise Http404(f"{obj} is not part of the dependency graph")
            reach = explorer.dependencies_of(obj, direction, limits)
        return Response(reach_as_dict(visible_reach(reach, request.user)))


class PathView(APIView):
    """How two objects are linked: `?a=dcim.powerfeed:51&b=virtualization.virtualmachine:545&max_hops=10&max_paths=10&shortest=false`."""

    permission_classes = (IsAuthenticatedOrLoginNotRequired,)

    def get(self, request) -> Response:
        a = viewable_object(request.user, request.query_params.get("a", ""))
        b = viewable_object(request.user, request.query_params.get("b", ""))
        params = request.query_params
        with GRAPH.explorer() as explorer:
            connection = explorer.paths_between(
                a,
                b,
                max_hops=int(params.get("max_hops", 10)),
                max_paths=int(params.get("max_paths", 10)),
                shortest_only=params.get("shortest", "true").lower() != "false",
            )
        return Response(connection_as_dict(visible_connection(connection, request.user)))


# The fields a person types to find an object; a NetBox filterset searches more, but takes 30 ms to build per type.
SEARCH_FIELDS = {"circuits.circuit": ("cid",), "dcim.cable": ("label",), "ipam.vlan": ("name",)}


def search_lookup(label: str, query: str) -> Q:
    lookup = Q()
    for name in SEARCH_FIELDS.get(label, ("name",)):
        lookup |= Q(**{f"{name}__icontains": query})
    if label in PORT_MODELS:
        lookup |= Q(device__name__icontains=query)
    if query.isdigit() and label in ("dcim.cable", "ipam.vlan"):
        lookup |= Q(pk=int(query)) if label == "dcim.cable" else Q(vid=int(query))
    return lookup


class FailableObjectsView(APIView):
    """The objects a What if can fail, of every type at once, for the search field of the What if page: `?q=scranton`.

    The answer has the shape of a NetBox list, so the NetBox select widget reads it.
    """

    permission_classes = (IsAuthenticatedOrLoginNotRequired,)

    def get(self, request) -> Response:
        query = request.query_params.get("q", "").strip()
        limit = min(int(request.query_params.get("limit") or 50), 200)
        # With a search, each type gets a share, so a site is not hidden behind fifty matching interfaces.
        per_type = max(5, limit // len(FAILABLE_MODELS)) if query else limit
        results = []
        for label in FAILABLE_MODELS:
            queryset = apps.get_model(label).objects.restrict(request.user, "view")
            if label in PORT_MODELS:
                queryset = queryset.select_related("device")
            if query:
                queryset = queryset.filter(search_lookup(label, query))
            for obj in queryset[: min(per_type, limit - len(results))]:
                results.append({"id": node_key(obj), "display": failable_label(obj), "url": obj.get_absolute_url()})
            if len(results) >= limit:
                break
        return Response({"count": len(results), "next": None, "previous": None, "results": results})
