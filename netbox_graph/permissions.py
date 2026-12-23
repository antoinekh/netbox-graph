from collections import defaultdict
from collections.abc import Iterable
from dataclasses import replace
from itertools import pairwise

from django.apps import apps
from django.db import models

from .graph import Mention, Reason
from .impact import Asset, ChangeImpact, Connection, ImpactedAsset, PathStep, Reach
from .relations import Relation
from .simulation import ImpactReport, SinglePointOfFailure


def viewable(model: type[models.Model], user) -> models.QuerySet:
    """The objects of a model the user may view; a model without NetBox object permissions, such as a port mapping, uses its view permission."""
    queryset = model.objects.all()
    if hasattr(queryset, "restrict"):
        return queryset.restrict(user, "view")
    return queryset if user.has_perm(f"{model._meta.app_label}.view_{model._meta.model_name}") else queryset.none()


def viewable_keys(user, keys: Iterable[str]) -> set[str]:
    """Keep the `app_label.model:pk` keys of objects the user may view, with NetBox object permissions."""
    pks_by_model: dict[str, set[int]] = defaultdict(set)
    for key in keys:
        label, pk = key.split(":")
        pks_by_model[label].add(int(pk))

    allowed: set[str] = set()
    for label, pks in pks_by_model.items():
        visible = viewable(apps.get_model(label), user).filter(pk__in=pks).values_list("pk", flat=True)
        allowed |= {f"{label}:{pk}" for pk in visible}
    return allowed


HIDDEN_NAME = "hidden object"


def _mentioned(reasons: Iterable[Reason]) -> set[str]:
    return {part.key for reason in reasons for part in reason if isinstance(part, Mention)}


def _hide_mentions(reason: Reason, allowed: set[str]) -> Reason:
    """A reason keeps its sentence, but an object the user may not view is named as a hidden object."""
    return tuple(part if isinstance(part, str) or part.key in allowed else Mention(part.key, HIDDEN_NAME) for part in reason)


def _report_keys(report: ImpactReport) -> set[str]:
    impacts = [*report.failed, *report.impacted]
    # The drawing also holds healthy neighbours, which are neither failed nor impacted.
    drawn = {node["id"] for node in report.visual.get("nodes", ())}
    return {impact.key for impact in impacts} | drawn | _mentioned(impact.because for impact in impacts)


def _hide_report(report: ImpactReport, allowed: set[str]) -> ImpactReport:
    return replace(
        report,
        failed=[replace(impact, because=_hide_mentions(impact.because, allowed)) for impact in report.failed if impact.key in allowed],
        impacted=[replace(impact, because=_hide_mentions(impact.because, allowed)) for impact in report.impacted if impact.key in allowed],
        visual=_visible_visual(report.visual, allowed),
    )


def visible_report(report: ImpactReport, user) -> ImpactReport:
    """The simulation runs on all data; the user only sees the objects they may view."""
    return _hide_report(report, viewable_keys(user, _report_keys(report)))


def visible_relations(relations: list[Relation], user) -> list[Relation]:
    allowed = viewable_keys(user, [f"{relation.obj._meta.label_lower}:{relation.obj.pk}" for relation in relations])
    return [relation for relation in relations if f"{relation.obj._meta.label_lower}:{relation.obj.pk}" in allowed]


def visible_spofs(spofs: list[SinglePointOfFailure], user) -> list[SinglePointOfFailure]:
    # One permission check for every row, instead of one per row.
    allowed = viewable_keys(user, {spof.key for spof in spofs}.union(*(_report_keys(spof.report) for spof in spofs)))
    return [replace(spof, report=_hide_report(spof.report, allowed)) for spof in spofs if spof.key in allowed]


HIDDEN = Asset(key="", model="", verbose_name="object", name=HIDDEN_NAME, url="", site="")


def _visible_path(path: tuple[PathStep, ...], allowed: set[str]) -> tuple[PathStep, ...]:
    """A path keeps its length, but a step the user may not view is shown as a hidden object.

    A label names the ports at both ends of a cable, so it goes when either end is hidden. The path starts from the source,
    which the user may view.
    """
    visible = [True, *(step.asset.key in allowed for step in path)]
    return tuple(
        step if before and here else replace(step, asset=step.asset if here else HIDDEN, label="")
        for step, (before, here) in zip(path, pairwise(visible), strict=True)
    )


def _visible_items(items: list[ImpactedAsset], allowed: set[str]) -> list[ImpactedAsset]:
    return [replace(item, path=_visible_path(item.path, allowed)) for item in items if item.asset.key in allowed]


def visible_change_impact(impact: ChangeImpact, user) -> ChangeImpact:
    items = [*impact.dependents, *impact.dependencies]
    # The objects on the paths count too: a type filter keeps them in the graph, not in the results.
    contacts = impact.contacts
    keys = {impact.source.key, *(key for i in items for key in i.keys), *(c.asset.key for c in contacts), *_mentioned(c.because for c in contacts)}
    allowed = viewable_keys(user, keys)
    return replace(
        impact,
        dependents=_visible_items(impact.dependents, allowed),
        dependencies=_visible_items(impact.dependencies, allowed),
        contacts=[replace(c, because=_hide_mentions(c.because, allowed)) for c in contacts if c.asset.key in allowed],
        visual=_visible_visual(impact.visual, allowed),
    )


def visible_connection(connection: Connection, user) -> Connection:
    allowed = viewable_keys(user, [step.asset.key for path in connection.paths for step in path])
    paths = tuple(_visible_path(path, allowed) for path in connection.paths)
    start = {connection.start.key} if connection.start else set()
    return replace(connection, paths=paths, visual=_visible_visual(connection.visual, allowed | start))


def visible_reach(reach: Reach, user) -> Reach:
    allowed = viewable_keys(user, [reach.source.key, *(key for item in reach.items for key in item.keys)])
    return replace(reach, items=_visible_items(reach.items, allowed), visual=_visible_visual(reach.visual, allowed))


def _visible_visual(visual: dict, allowed: set[str]) -> dict:
    nodes = [node for node in visual.get("nodes", ()) if node["id"] in allowed]
    node_ids = {node["id"] for node in nodes}
    edges = [edge for edge in visual.get("edges", ()) if edge["source"] in node_ids and edge["target"] in node_ids]
    return {**visual, "nodes": nodes, "edges": edges}
