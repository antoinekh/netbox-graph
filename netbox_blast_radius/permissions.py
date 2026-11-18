from collections import defaultdict
from collections.abc import Iterable
from dataclasses import replace

from django.apps import apps

from .impact import Asset, ChangeImpact, Connection, Reach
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
    # The drawing also holds healthy neighbours, which are neither failed nor impacted.
    drawn = [node["id"] for node in report.visual.get("nodes", ())]
    allowed = viewable_keys(user, [*(impact.key for impact in [*report.failed, *report.impacted]), *drawn])
    return replace(
        report,
        failed=[impact for impact in report.failed if impact.key in allowed],
        impacted=[impact for impact in report.impacted if impact.key in allowed],
        visual=_visible_visual(report.visual, allowed),
    )


def visible_relations(relations: list[Relation], user) -> list[Relation]:
    allowed = viewable_keys(user, [f"{relation.obj._meta.label_lower}:{relation.obj.pk}" for relation in relations])
    return [relation for relation in relations if f"{relation.obj._meta.label_lower}:{relation.obj.pk}" in allowed]


def visible_spofs(spofs: list[SinglePointOfFailure], user) -> list[SinglePointOfFailure]:
    allowed = viewable_keys(user, [spof.key for spof in spofs])
    return [replace(spof, report=visible_report(spof.report, user)) for spof in spofs if spof.key in allowed]


def visible_change_impact(impact: ChangeImpact, user) -> ChangeImpact:
    items = [*impact.dependents, *impact.dependencies]
    # The objects on the paths count too: a type filter keeps them in the graph, not in the results.
    allowed = viewable_keys(user, [impact.source.key, *(key for i in items for key in i.keys), *(c.key for c, _ in impact.contacts)])
    return replace(
        impact,
        dependents=[i for i in impact.dependents if i.asset.key in allowed],
        dependencies=[i for i in impact.dependencies if i.asset.key in allowed],
        contacts=[(c, reason) for c, reason in impact.contacts if c.key in allowed],
        visual=_visible_visual(impact.visual, allowed),
    )


def visible_connection(connection: Connection, user) -> Connection:
    """A path keeps its length, but a step the user may not view is shown as a hidden object."""
    allowed = viewable_keys(user, [step.asset.key for path in connection.paths for step in path])
    hidden = Asset(key="", model="", verbose_name="object", name="hidden object", url="", site="")
    paths = tuple(tuple(step if step.asset.key in allowed else replace(step, asset=hidden) for step in path) for path in connection.paths)
    start = {connection.start.key} if connection.start else set()
    return replace(connection, paths=paths, visual=_visible_visual(connection.visual, allowed | start))


def visible_reach(reach: Reach, user) -> Reach:
    allowed = viewable_keys(user, [reach.source.key, *(key for item in reach.items for key in item.keys)])
    return replace(reach, items=[i for i in reach.items if i.asset.key in allowed], visual=_visible_visual(reach.visual, allowed))


def _visible_visual(visual: dict, allowed: set[str]) -> dict:
    nodes = [node for node in visual.get("nodes", ()) if node["id"] in allowed]
    node_ids = {node["id"] for node in nodes}
    edges = [edge for edge in visual.get("edges", ()) if edge["source"] in node_ids and edge["target"] in node_ids]
    return {**visual, "nodes": nodes, "edges": edges}
