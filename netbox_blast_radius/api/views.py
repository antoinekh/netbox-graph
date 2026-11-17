from dataclasses import asdict

from dcim.models import Device
from django.shortcuts import get_object_or_404
from rest_framework.response import Response
from rest_framework.views import APIView

from ..permissions import visible_report
from ..simulation import ImpactReport, simulate_failure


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


class DeviceImpactView(APIView):
    # Read by NetBox's TokenPermissions to require dcim.view_device.
    queryset = Device.objects.all()

    def get(self, request, pk: int) -> Response:
        device = get_object_or_404(Device.objects.restrict(request.user, "view"), pk=pk)
        report = visible_report(simulate_failure([device]), request.user)
        return Response(report_as_dict(report))
