from collections import defaultdict
from collections.abc import Iterable
from dataclasses import replace

from django.apps import apps

from .relations import Relation
from .simulation import ImpactReport, SinglePointOfFailure


def viewable_keys(user, keys: Iterable[str]) -> set[str]:
    """Keep the `app_label.model:pk` keys of objects the user may view, with NetBox object permissions."""
    pks_by_model: dict[str, set[int]] = defaultdict(set)
    for key in keys:
        label, pk = key.split(":")
        pks_by_model[label].add(int(pk))

    allowed: set[str] = set()
    for label, pks in pks_by_model.items():
        model = apps.get_model(label)
        queryset = model.objects.filter(pk__in=pks)
        if hasattr(queryset, "restrict"):
            visible = queryset.restrict(user, "view").values_list("pk", flat=True)
        elif user.has_perm(f"{model._meta.app_label}.view_{model._meta.model_name}"):
            visible = pks
        else:
            visible = ()
        allowed |= {f"{label}:{pk}" for pk in visible}
    return allowed


def visible_report(report: ImpactReport, user) -> ImpactReport:
    """The simulation runs on all data; the user only sees the objects they may view."""
    allowed = viewable_keys(user, [impact.key for impact in [*report.failed, *report.impacted]])
    nodes = [node for node in report.visual.get("nodes", ()) if node["id"] in allowed]
    node_ids = {node["id"] for node in nodes}
    edges = [edge for edge in report.visual.get("edges", ()) if edge["source"] in node_ids and edge["target"] in node_ids]
    return replace(
        report,
        failed=[impact for impact in report.failed if impact.key in allowed],
        impacted=[impact for impact in report.impacted if impact.key in allowed],
        visual={"nodes": nodes, "edges": edges},
    )


def visible_relations(relations: list[Relation], user) -> list[Relation]:
    allowed = viewable_keys(user, [f"{relation.obj._meta.label_lower}:{relation.obj.pk}" for relation in relations])
    return [relation for relation in relations if f"{relation.obj._meta.label_lower}:{relation.obj.pk}" in allowed]


def visible_spofs(spofs: list[SinglePointOfFailure], user) -> list[SinglePointOfFailure]:
    allowed = viewable_keys(user, [spof.key for spof in spofs])
    return [replace(spof, report=visible_report(spof.report, user)) for spof in spofs if spof.key in allowed]
