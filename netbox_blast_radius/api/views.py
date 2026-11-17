from dataclasses import asdict

from dcim.models import Device
from django.apps import apps
from django.http import Http404
from django.shortcuts import get_object_or_404
from netbox.api.authentication import IsAuthenticatedOrLoginNotRequired
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from ..impact import ChangeImpact, Connection, Explorer
from ..permissions import visible_change_impact, visible_connection, visible_report
from ..simulation import ImpactReport, simulate_failure


def impact_as_dict(impact: ChangeImpact) -> dict:
    def items(assets) -> list[dict]:
        return [{**asdict(item.asset), "hops": item.hops, "path": [asdict(step) for step in item.path]} for item in assets]

    return {
        "source": asdict(impact.source),
        "counts": {title: len(group) for title, group in impact.groups(impact.dependents)},
        "impacted": items(impact.dependents),
        "depends_on": items(impact.dependencies),
        "contacts": [{**asdict(contact), "reason": reason} for contact, reason in impact.contacts],
        "graph": impact.visual,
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
        impact = Explorer().change_impact(device)
        return Response(impact_as_dict(visible_change_impact(impact, request.user)))


class DeviceFailureView(APIView):
    queryset = Device.objects.all()

    def get(self, request, pk: int) -> Response:
        device = get_object_or_404(Device.objects.restrict(request.user, "view"), pk=pk)
        return Response(report_as_dict(visible_report(simulate_failure([device]), request.user)))


class ObjectImpactView(APIView):
    """Change impact of any object in the graph: `?object=dcim.powerfeed:51&hops=3`."""

    permission_classes = (IsAuthenticatedOrLoginNotRequired,)

    def get(self, request) -> Response:
        obj = viewable_object(request.user, request.query_params.get("object", ""))
        hops = request.query_params.get("hops")
        explorer = Explorer()
        if not explorer.contains(obj):
            raise Http404(f"{obj} is not part of the dependency graph")
        impact = explorer.change_impact(obj, int(hops) if hops else None)
        return Response(impact_as_dict(visible_change_impact(impact, request.user)))


class PathView(APIView):
    """How two objects are linked: `?a=dcim.powerfeed:51&b=virtualization.virtualmachine:545&max_hops=10&max_paths=10&shortest=false`."""

    permission_classes = (IsAuthenticatedOrLoginNotRequired,)

    def get(self, request) -> Response:
        a = viewable_object(request.user, request.query_params.get("a", ""))
        b = viewable_object(request.user, request.query_params.get("b", ""))
        params = request.query_params
        connection = Explorer().paths_between(
            a,
            b,
            max_hops=int(params.get("max_hops", 10)),
            max_paths=int(params.get("max_paths", 10)),
            shortest_only=params.get("shortest", "true").lower() != "false",
        )
        return Response(connection_as_dict(visible_connection(connection, request.user)))
