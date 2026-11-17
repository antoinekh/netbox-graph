from dataclasses import dataclass

from circuits.models import Circuit
from dcim.models import Cable, Device, Interface, PowerFeed, PowerPanel, Site
from django.apps import apps
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.shortcuts import render
from django.urls import reverse
from django.utils.http import urlencode
from django.views.generic import View
from ipam.models import VLAN, IPAddress
from netbox.views import generic
from tenancy.models import Contact
from utilities.views import ViewTab, get_default_template, register_model_view
from virtualization.models import Cluster, VirtualMachine
from vpn.models import L2VPN, Tunnel

from .forms import WHAT_IF_FIELDS, WhatIfForm
from .permissions import visible_relations, visible_report, visible_spofs
from .relations import EdgeClass, Relation, discover_relations
from .simulation import ImpactReport, SinglePointOfFailure, simulate_failure, single_points_of_failure

RELATIONS_SHOWN_PER_GROUP = 25


@dataclass
class ResultGroup:
    title: str
    items: list


def capitalize(text: str) -> str:
    """Upper-case the first letter only, so `IP addresses` keeps its acronym."""
    text = str(text)
    return text[:1].upper() + text[1:]


def report_sections(report: ImpactReport) -> list[tuple[str, list[ResultGroup]]]:
    """Impacted objects as (layer title, groups) pairs, ready for the template."""
    return [
        (layer.value.title(), [ResultGroup(capitalize(apps.get_model(model)._meta.verbose_name_plural), items) for model, items in groups.items()])
        for layer, groups in report.groups().items()
    ]


def report_context(report: ImpactReport, user) -> dict:
    report = visible_report(report, user)
    return {"report": report, "sections": report_sections(report)}


@register_model_view(Device, "blast_radius", path="blast-radius")
class DeviceBlastRadiusView(generic.ObjectView):
    queryset = Device.objects.all()
    template_name = "netbox_blast_radius/device_blast_radius.html"
    tab = ViewTab(label="Blast radius", permission="dcim.view_device", weight=3000)

    def get_extra_context(self, request, instance):
        return report_context(simulate_failure([instance]), request.user)


@dataclass
class RelationGroup:
    kind: str
    label: str
    relations: list[Relation]

    @property
    def shown(self) -> list[Relation]:
        return self.relations[:RELATIONS_SHOWN_PER_GROUP]

    @property
    def hidden_count(self) -> int:
        return max(0, len(self.relations) - RELATIONS_SHOWN_PER_GROUP)


def group_relations(relations: list[Relation], edge_class: EdgeClass) -> list[RelationGroup]:
    groups: dict[tuple[str, str], RelationGroup] = {}
    for relation in relations:
        if relation.edge_class != edge_class:
            continue
        key = (relation.kind.value, relation.label)
        groups.setdefault(key, RelationGroup(relation.kind.value, relation.label, [])).relations.append(relation)
    return sorted(groups.values(), key=lambda group: (group.kind, group.label))


class DependenciesView(generic.ObjectView):
    template_name = "netbox_blast_radius/dependencies.html"

    def get_extra_context(self, request, instance):
        relations = visible_relations(discover_relations(instance), request.user)
        return {
            "base_template": get_default_template(instance),
            "relation_columns": [
                ("Impact", group_relations(relations, EdgeClass.IMPACT)),
                ("Context", group_relations(relations, EdgeClass.CONTEXT)),
            ],
        }


DEPENDENCY_MODELS = (Device, Interface, Cable, PowerFeed, PowerPanel, Site, Circuit, Cluster, VirtualMachine, Tunnel, L2VPN, VLAN, IPAddress, Contact)

for dependency_model in DEPENDENCY_MODELS:
    view_class = type(
        f"{dependency_model.__name__}DependenciesView",
        (DependenciesView,),
        {
            "queryset": dependency_model.objects.all(),
            "tab": ViewTab(
                label="Dependencies",
                permission=f"{dependency_model._meta.app_label}.view_{dependency_model._meta.model_name}",
                weight=3010,
            ),
        },
    )
    register_model_view(dependency_model, "dependencies", path="dependencies")(view_class)


SPOF_COLUMNS = (("name", "Object"), ("kind", "Kind"), ("site", "Site"), ("devices", "Devices"), ("vms", "VMs"), ("services", "Services"))
SPOF_SORTS = {
    "devices": lambda spof: (-spof.impacted_devices, spof.name),
    "vms": lambda spof: (-spof.impacted_vms, spof.name),
    "services": lambda spof: (-spof.impacted_services, spof.name),
    "name": lambda spof: spof.name,
    "site": lambda spof: (spof.site, spof.name),
    "kind": lambda spof: (spof.kind, spof.name),
}


@dataclass
class SpofRow:
    spof: SinglePointOfFailure

    @property
    def device_names(self) -> str:
        return ", ".join(impact.name for impact in self.spof.report.impacted if impact.model == "dcim.device")

    @property
    def what_if_url(self) -> str:
        field = WHAT_IF_FIELDS[self.spof.model]
        pk = self.spof.key.split(":")[1]
        return f"{reverse('plugins:netbox_blast_radius:what_if')}?{urlencode({field: pk})}"


class SinglePointsOfFailureView(PermissionRequiredMixin, View):
    permission_required = "dcim.view_device"

    def get(self, request):
        spofs = visible_spofs(single_points_of_failure(), request.user)
        sites = sorted({site for spof in spofs for site in spof.site.split(", ") if site})
        site = request.GET.get("site", "")
        if site:
            spofs = [spof for spof in spofs if site in spof.site.split(", ")]
        sort = request.GET.get("sort", "devices")
        spofs.sort(key=SPOF_SORTS.get(sort, SPOF_SORTS["devices"]))
        rows = [SpofRow(spof) for spof in spofs]
        return render(request, "netbox_blast_radius/spof.html", {"rows": rows, "columns": SPOF_COLUMNS, "sites": sites, "site": site, "sort": sort})


class WhatIfView(PermissionRequiredMixin, View):
    permission_required = "dcim.view_device"

    def get(self, request):
        form = WhatIfForm(request.GET or None)
        form.restrict_to(request.user)
        context = {"form": form}
        if form.is_valid() and (selected := form.selected_objects()):
            context.update(report_context(simulate_failure(selected), request.user))
        return render(request, "netbox_blast_radius/what_if.html", context)

