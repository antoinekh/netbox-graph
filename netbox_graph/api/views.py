from dataclasses import asdict

from django.apps import apps
from django.http import Http404
from django.shortcuts import get_object_or_404
from netbox.api.authentication import IsAuthenticatedOrLoginNotRequired
from netbox.search.backends import search_backend
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from ..cache import GRAPH
from ..forms import object_label
from ..graph import node_key
from ..impact import ChangeImpact, Connection, Direction, Limits, Reach, max_results_from, resolve_layers, resolve_types
from ..permissions import viewable, visible_change_impact, visible_connection, visible_reach, visible_report
from ..simulation import FAILABLE_MODELS, Impact, ImpactReport, simulate_failure


def impact_as_dict(impact: ChangeImpact) -> dict:
    def items(assets) -> list[dict]:
        return [{**asdict(item.asset), "hops": item.hops, "path": [asdict(step) for step in item.path]} for item in assets]

    return {
        "source": asdict(impact.source),
        "truncated": {"impacted": impact.dependents_truncated, "depends_on": impact.dependencies_truncated},
        "counts": {title: len(group) for title, group in impact.groups(impact.dependents)},
        "impacted": items(impact.dependents),
        "depends_on": items(impact.dependencies),
        "contacts": [{**asdict(contact.asset), "reason": contact.reason} for contact in impact.contacts],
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
        "kind": connection.kind.value,
        "start": asdict(connection.start) if connection.start else None,
        "end": asdict(connection.end) if connection.end else None,
        "paths": [[asdict(step) for step in path] for path in connection.paths],
        "graph": connection.visual,
    }


def failure_as_dict(impact: Impact) -> dict:
    data = asdict(impact)
    del data["because"]
    return {**data, "reason": impact.reason}


def report_as_dict(report: ImpactReport) -> dict:
    return {
        "failed": [failure_as_dict(impact) for impact in report.failed],
        "counts": {model: len(items) for groups in report.groups().values() for model, items in groups.items()},
        "impacted": {
            layer.value: {model: [failure_as_dict(impact) for impact in items] for model, items in groups.items()}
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


def int_param(params, name: str, default: int) -> int:
    """An integer query parameter; absent or empty means the default, anything else that is not a number is a 400."""
    try:
        return int(params.get(name) or default)
    except ValueError as error:
        raise ValidationError(f"{name} must be an integer") from error


def viewable_object(user, key: str):
    """The object behind `app_label.model:pk`, or a 404 when it does not exist or the user may not view it."""
    try:
        label, pk = key.split(":")
        model = apps.get_model(label)
    except (ValueError, LookupError) as error:
        raise ValidationError(f"{key!r} is not an object key like dcim.device:9") from error
    return get_object_or_404(viewable(model, user), pk=pk)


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


class FailureView(APIView):
    """Failure simulation, as on the What if page: `?objects=dcim.device:9&objects=dcim.cable:124`."""

    permission_classes = (IsAuthenticatedOrLoginNotRequired,)

    def get(self, request) -> Response:
        keys = request.query_params.getlist("objects")
        if not keys:
            raise ValidationError("give at least one object, such as objects=dcim.device:9")
        if cannot_fail := [key for key in keys if key.partition(":")[0] not in FAILABLE_MODELS]:
            raise ValidationError(f"these objects cannot fail: {', '.join(cannot_fail)}")
        objects = [viewable_object(request.user, key) for key in keys]
        try:
            with GRAPH.explorer() as explorer:
                report = simulate_failure(objects, explorer.topology)
        except ValueError as error:
            raise ValidationError(str(error)) from error
        return Response(report_as_dict(visible_report(report, request.user)))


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
                max_hops=int_param(params, "max_hops", 10),
                max_paths=int_param(params, "max_paths", 10),
                shortest_only=params.get("shortest", "true").lower() != "false",
            )
        return Response(connection_as_dict(visible_connection(connection, request.user)))


class ObjectSearchView(APIView):
    """Objects of the graph that match a name, for the search fields of the explorer and the What if page.

    `?q=erp` returns the objects in the graph; `?q=scranton&failable=true` the objects that can fail. The NetBox search
    index answers for every type in one query, custom objects included. The answer has the shape of a NetBox list, so
    the NetBox select widget reads it.
    """

    permission_classes = (IsAuthenticatedOrLoginNotRequired,)

    def get(self, request) -> Response:
        query = request.query_params.get("q", "").strip()
        failable = request.query_params.get("failable") == "true"
        limit = min(int_param(request.query_params, "limit", 50), 200)
        results: dict[str, dict] = {}
        if query:
            hits = search_backend.search(query, user=request.user)
            with GRAPH.explorer() as explorer:
                for hit in hits:
                    key = node_key(hit.object)
                    usable = key.partition(":")[0] in FAILABLE_MODELS if failable else key in explorer.dependencies
                    if usable:
                        results.setdefault(key, {"id": key, "display": object_label(hit.object), "url": hit.object.get_absolute_url()})
                    if len(results) >= limit:
                        break
        return Response({"count": len(results), "next": None, "previous": None, "results": list(results.values())})
