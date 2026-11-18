from dataclasses import dataclass

from django.apps import apps
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.db import models
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.views.generic import View
from netbox.plugins import get_plugin_config
from netbox.views import generic
from utilities.views import ViewTab, get_default_template, register_model_view

from .cache import GRAPH
from .forms import DependenciesForm, LimitsForm, PathForm, WhatIfForm
from .graph import node_key
from .impact import DIRECTION_LABELS, NO_LIMITS, Asset, Connection, Direction, Explorer, ImpactedAsset, Limits, max_results_from
from .jobs import SinglePointsOfFailureJob, latest_result, next_run, pending_run
from .permissions import (
    viewable_keys,
    visible_change_impact,
    visible_connection,
    visible_reach,
    visible_relations,
    visible_report,
    visible_spofs,
)
from .relations import EdgeClass, Relation, discover_relations, is_ignored
from .simulation import FAILABLE_MODELS, PLUGIN_NAME, ImpactReport, SinglePointOfFailure, simulate_failure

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
    return {"report": report, "sections": report_sections(report), "failure_legend": FAILURE_LEGEND}


# (label, node state): the graph styles each state, so the legend and the cards share one colour.
FAILURE_LEGEND = (("Failed", "failed"), ("Down", "down"), ("Degraded", "degraded"), ("Healthy neighbour", "ok"), ("To notify", "notify"))
IMPACT_LEGEND = (("Changed", "source"), ("Impacted", "dependent"), ("Depends on", "dependency"), ("On a path", "path"))
PATH_LEGEND = (("From", "source"), ("To", "target"), ("On a path", "path"))
DEPENDENCIES_LEGEND = (("Source", "source"), ("Result", "target"), ("On a path", "path"))


@dataclass(frozen=True)
class PanelStep:
    name: str
    url: str
    relation: str


@dataclass(frozen=True)
class PanelRow:
    """One result beside the graph: selecting it highlights `keys`, the path from the source."""

    name: str
    type: str
    hops: int
    keys: tuple[str, ...]
    steps: tuple[PanelStep, ...]


@dataclass(frozen=True)
class PanelSection:
    title: str
    rows: list[PanelRow]


def panel_rows(source: Asset, items: list[ImpactedAsset]) -> list[PanelRow]:
    start = PanelStep(source.name, source.url, "")
    return [
        PanelRow(
            name=item.asset.name,
            type=capitalize(item.asset.verbose_name),
            hops=item.hops,
            keys=item.keys,
            steps=(start, *(PanelStep(step.asset.name, step.asset.url, step.relation) for step in item.path)),
        )
        for item in sorted(items, key=lambda item: (item.hops, item.asset.name))
    ]


def path_rows(connection: Connection) -> list[PanelRow]:
    start = PanelStep(connection.start.name, connection.start.url, "")
    return [
        PanelRow(
            name=f"Path {index}",
            type=" > ".join(step.asset.name for step in path[:-1]) or "Direct link",
            hops=len(path),
            keys=keys,
            steps=(start, *(PanelStep(step.asset.name, step.asset.url, step.relation) for step in path)),
        )
        for index, (path, keys) in enumerate(connection.rows, start=1)
    ]


def change_impact_context(explorer: Explorer, obj, user, limits: Limits = NO_LIMITS) -> dict:
    impact = visible_change_impact(explorer.change_impact(obj, limits), user)
    return {
        "impact": impact,
        "dependent_groups": impact.groups(impact.dependents),
        "dependency_groups": impact.groups(impact.dependencies),
        "impact_legend": IMPACT_LEGEND,
        "graph_sections": [
            PanelSection("Impacted by the change", panel_rows(impact.source, impact.dependents)),
            PanelSection("Depends on", panel_rows(impact.source, impact.dependencies)),
        ],
    }


def explorer_url(key: str) -> str:
    return f"{reverse('plugins:netbox_graph_explorer:explorer')}?{urlencode({'mode': 'dependencies', 'source': key})}"


def what_if_url(model: str, pk: int) -> str | None:
    if model not in FAILABLE_MODELS:
        return None
    return f"{reverse('plugins:netbox_graph_explorer:what_if')}?{urlencode({'objects': f'{model}:{pk}'})}"


class ImpactView(generic.ObjectView):
    template_name = "netbox_graph_explorer/object_impact.html"

    def get_extra_context(self, request, instance):
        with GRAPH.explorer() as explorer:
            # Always bound, so a first visit without parameters gets the default max results too.
            form = LimitsForm(request.GET, types=explorer.types())
            limits = form.limits() if form.is_valid() else Limits(max_results=max_results_from(None))
            context = {"base_template": get_default_template(instance), "limits_form": form}
            if explorer.contains(instance):
                context.update(change_impact_context(explorer, instance, request.user, limits))
                context["what_if_url"] = what_if_url(instance._meta.label_lower, instance.pk)
                context["explorer_url"] = explorer_url(node_key(instance))
        return context


def tab_models() -> list[type[models.Model]]:
    """Every NetBox and plugin model with a page; a tab without a URL route is skipped, and custom objects route their own tabs."""
    return [
        model for model in apps.get_models()
        if hasattr(model, "get_absolute_url") and not is_ignored(model) and model._meta.app_label != "netbox_custom_objects"
    ]


def register_tab(view: type, model: type, name: str, label: str, weight: int) -> None:
    """Attach a tab to a core model; one subclass per model because a view serves a single queryset."""
    view_class = type(
        f"{model.__name__}{view.__name__}",
        (view,),
        {
            "queryset": model.objects.all(),
            "tab": ViewTab(label=label, permission=f"{model._meta.app_label}.view_{model._meta.model_name}", weight=weight),
        },
    )
    register_model_view(model, name, path=name)(view_class)


for impact_model in tab_models():
    register_tab(ImpactView, impact_model, "impact", "Impact", 3000)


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
    template_name = "netbox_graph_explorer/dependencies.html"

    def get_extra_context(self, request, instance):
        relations = visible_relations(discover_relations(instance), request.user)
        return {
            "base_template": get_default_template(instance),
            "relation_columns": [
                ("Impact", group_relations(relations, EdgeClass.IMPACT)),
                ("Context", group_relations(relations, EdgeClass.CONTEXT)),
            ],
        }


for dependency_model in tab_models():
    register_tab(DependenciesView, dependency_model, "dependencies", "Dependencies", 3010)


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
    def what_if_url(self) -> str | None:
        return what_if_url(self.spof.model, int(self.spof.key.split(":")[1]))


class SinglePointsOfFailureView(PermissionRequiredMixin, View):
    """The result of the last background run; a full analysis per request would take minutes on a large network."""

    permission_required = "dcim.view_device"
    # Running the analysis loads the worker, so it needs the right to start a job.
    run_permission = "core.add_job"

    def post(self, request):
        if not request.user.has_perm(self.run_permission):
            return HttpResponseForbidden()
        if pending_run() is None:
            SinglePointsOfFailureJob.enqueue(user=request.user)
        return redirect(reverse("plugins:netbox_graph_explorer:spof"))

    def get(self, request):
        job, spofs = latest_result()
        spofs = visible_spofs(spofs, request.user)
        sites = sorted({site for spof in spofs for site in spof.site.split(", ") if site})
        site = request.GET.get("site", "")
        if site:
            spofs = [spof for spof in spofs if site in spof.site.split(", ")]
        sort = request.GET.get("sort", "devices")
        spofs.sort(key=SPOF_SORTS.get(sort, SPOF_SORTS["devices"]))
        rows = [SpofRow(spof) for spof in spofs]
        return render(request, "netbox_graph_explorer/spof.html", {
            "rows": rows,
            "columns": SPOF_COLUMNS,
            "sites": sites,
            "site": site,
            "sort": sort,
            "job": job,
            "pending": pending_run(),
            "next_run": next_run(),
            "can_run": request.user.has_perm(self.run_permission),
            "interval": get_plugin_config(PLUGIN_NAME, "spof_interval"),
        })


class WhatIfView(PermissionRequiredMixin, View):
    permission_required = "dcim.view_device"

    def get(self, request):
        form = WhatIfForm(request.GET or None, user=request.user)
        context = {"form": form}
        if form.is_valid():
            try:
                with GRAPH.explorer() as explorer:
                    report = simulate_failure(form.cleaned_data["objects"], explorer.graph)
            except ValueError as error:
                form.add_error("objects", str(error))
            else:
                context.update(report_context(report, request.user))
        return render(request, "netbox_graph_explorer/what_if.html", context)



class ExplorerView(PermissionRequiredMixin, View):
    """Infrahub-like graph traversal: everything of some types behind an object, or every path between two objects."""

    permission_required = "dcim.view_device"

    def get(self, request):
        with GRAPH.explorer() as explorer:
            return self.explore(request, explorer)

    def explore(self, request, explorer: Explorer):
        choices = explorer.choices()
        offered = {key for _, items in choices for key, _ in items}
        # Any object can be a source, from its Impact tab or the URL; the lists only offer the curated assets.
        selected = [request.GET[name] for name in ("source", "destination") if request.GET.get(name, "") in explorer.dependencies]
        allowed = viewable_keys(request.user, [*offered, *selected])
        objects = [(group, [(key, label) for key, label in items if key in allowed]) for group, items in choices]
        objects = [(group, items) for group, items in objects if items]
        if extra := [(key, explorer.asset(key).name) for key in dict.fromkeys(selected) if key in allowed and key not in offered]:
            objects.insert(0, ("Selected", extra))
        mode = "path" if request.GET.get("mode") == "path" else "dependencies"
        data = request.GET if "source" in request.GET else None
        context = {"mode": mode}

        if mode == "path":
            form = PathForm(data, objects=objects)
            if form.is_valid():
                connection = explorer.paths_between(
                    explorer.resolve(form.cleaned_data["source"]),
                    explorer.resolve(form.cleaned_data["destination"]),
                    max_hops=form.cleaned_data["max_depth"] or 10,
                    max_paths=form.cleaned_data["max_paths"] or 10,
                    shortest_only=form.cleaned_data["paths"] != "all",
                )
                connection = visible_connection(connection, request.user)
                context.update({
                    "connection": connection,
                    "path_legend": PATH_LEGEND,
                    "graph_sections": [PanelSection("Paths", path_rows(connection))] if connection.paths else [],
                })
        else:
            form = DependenciesForm(data, objects=objects, types=explorer.types())
            if form.is_valid():
                direction = Direction(form.cleaned_data["direction"] or Direction.DOWNSTREAM)
                reach = explorer.dependencies_of(explorer.resolve(form.cleaned_data["source"]), direction, form.limits())
                reach = visible_reach(reach, request.user)
                context.update({
                    "reach": reach,
                    "direction_label": DIRECTION_LABELS[direction],
                    "dependencies_legend": DEPENDENCIES_LEGEND,
                    "graph_sections": [PanelSection("Results", panel_rows(reach.source, reach.items))],
                })
        context["form"] = form
        return render(request, "netbox_graph_explorer/explorer.html", context)
