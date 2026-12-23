from collections.abc import Iterable
from dataclasses import dataclass

from django.apps import apps
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from extras.models import CustomField
from taggit.managers import TaggableManager

from .graph import Layer, add_edge, add_key_node
from .keyed import KeyedGraph
from .relations import LINK_MODELS, OBJECT_FIELD_TYPES, LinkModel, PolymorphicThrough, is_ignored, polymorphic_throughs

# The curated layers already model these links with their own rules (cable orientation, tunnel roles, contacts).
CURATED_LINKS = frozenset({"dcim.cabletermination", "vpn.tunneltermination", "vpn.l2vpntermination", "tenancy.contactassignment"})


@dataclass(frozen=True)
class Reference:
    """A stored link: the object at `holder` depends on the object at `target`, through the field `relation`.

    `source` is the model whose rows store the link: the holder's model, or a link model such as a tagged item.
    """

    target: str
    holder: str
    relation: str
    source: str


def _within(queryset: models.QuerySet, column: str, values: Iterable[int] | None) -> models.QuerySet:
    # The default order of a model can join and sort by name: on a whole table, that takes longer than the read.
    rows = queryset.order_by("pk")
    return rows if values is None else rows.filter(**{f"{column}__in": list(values)})


class ReferenceReader:
    """Reads stored links between objects with a few bulk queries, without loading the objects.

    Every reader takes an optional list of primary keys, so the same code reads the whole database or a few changed objects.
    """

    def __init__(self, excluded: frozenset[str]):
        self.labels = {content_type.pk: f"{content_type.app_label}.{content_type.model}" for content_type in ContentType.objects.all()}
        self.excluded = excluded
        self.throughs = polymorphic_throughs()
        self.through_models = {through.model for through in self.throughs}

    def skipped(self, model: type[models.Model] | None) -> bool:
        return is_ignored(model) or model._meta.label_lower in self.excluded

    def skipped_label(self, label: str) -> bool:
        try:
            return self.skipped(apps.get_model(label))
        except LookupError:
            return True

    def reads(self, model: type[models.Model]) -> bool:
        """Whether rows of this model hold references of their own."""
        return not (self.skipped(model) or model._meta.label_lower in CURATED_LINKS or model in self.through_models)

    def references(self) -> Iterable[Reference]:
        for model in apps.get_models():
            if not self.reads(model):
                continue
            label = model._meta.label_lower
            if label in LINK_MODELS:
                yield from self._link(model, LINK_MODELS[label])
            else:
                yield from self._held_by(model, None)
        for through in self.throughs:
            yield from self._polymorphic(through, None)
        yield from self._custom_fields(None, None)

    def references_of(self, model: type[models.Model], pks: list[int]) -> Iterable[Reference]:
        """Every link held by these objects: their fields, the link records about them, their custom fields."""
        if not self.reads(model) or model._meta.label_lower in LINK_MODELS:
            return
        yield from self._held_by(model, pks)
        content_type_id = ContentType.objects.get_for_model(model).pk
        for label, link in LINK_MODELS.items():
            link_model = apps.get_model(label)
            if self.reads(link_model):
                yield from self._link(link_model, link, about=(content_type_id, pks))
        for through in self.throughs:
            if through.source_model is model:
                yield from self._polymorphic(through, pks)
        yield from self._custom_fields(model, pks)

    def link_references(self, model: type[models.Model]) -> Iterable[Reference]:
        """Every link stored by one link model, such as every tag assignment."""
        if self.reads(model) and model._meta.label_lower in LINK_MODELS:
            yield from self._link(model, LINK_MODELS[model._meta.label_lower])

    def _held_by(self, model: type[models.Model], pks: list[int] | None) -> Iterable[Reference]:
        yield from self._foreign_keys(model, pks)
        yield from self._many_to_many(model, pks)
        yield from self._generic_keys(model, pks)

    def _foreign_keys(self, model: type[models.Model], pks: list[int] | None) -> Iterable[Reference]:
        fields = [
            field for field in model._meta.concrete_fields
            if field.is_relation and not field.name.startswith("_") and not field.remote_field.parent_link
            and field.target_field.primary_key and not self.skipped(field.related_model)
        ]
        if not fields:
            return
        label = model._meta.label_lower
        rows = _within(model._default_manager.all(), "pk", pks).values_list("pk", *(field.attname for field in fields))
        for pk, *values in rows:
            for field, value in zip(fields, values, strict=True):
                if value is not None:
                    yield Reference(f"{field.related_model._meta.label_lower}:{value}", f"{label}:{pk}", field.name, label)

    def _many_to_many(self, model: type[models.Model], pks: list[int] | None) -> Iterable[Reference]:
        label = model._meta.label_lower
        for field in model._meta.many_to_many:
            # Tags are read from their link records, for every model at once.
            if isinstance(field, TaggableManager) or field.name.startswith("_") or self.skipped(field.related_model):
                continue
            through = field.remote_field.through
            source = through._meta.get_field(field.m2m_field_name()).attname
            target = through._meta.get_field(field.m2m_reverse_field_name()).attname
            target_label = field.related_model._meta.label_lower
            for holder_pk, target_pk in _within(through._default_manager.all(), source, pks).values_list(source, target):
                yield Reference(f"{target_label}:{target_pk}", f"{label}:{holder_pk}", field.name, label)

    def _generic(self, content_type_id: int | None, object_id: int | None) -> str | None:
        label = self.labels.get(content_type_id)
        if label is None or object_id is None or self.skipped_label(label):
            return None
        return f"{label}:{object_id}"

    def _generic_keys(self, model: type[models.Model], pks: list[int] | None) -> Iterable[Reference]:
        label = model._meta.label_lower
        for field in model._meta.private_fields:
            if not isinstance(field, GenericForeignKey):
                continue
            type_column = model._meta.get_field(field.ct_field).attname
            for pk, content_type_id, object_id in _within(model._default_manager.all(), "pk", pks).values_list("pk", type_column, field.fk_field):
                if target := self._generic(content_type_id, object_id):
                    yield Reference(target, f"{label}:{pk}", field.name, label)

    def _link(self, model: type[models.Model], link: LinkModel, about: tuple[int, list[int]] | None = None) -> Iterable[Reference]:
        """A tagged item says "this device depends on this tag": the link record itself is not an asset."""
        generic = next(field for field in model._meta.private_fields if isinstance(field, GenericForeignKey) and field.name == link.object_field)
        other = model._meta.get_field(link.other_field)
        if self.skipped(other.related_model):
            return
        type_column = model._meta.get_field(generic.ct_field).attname
        rows = _within(model._default_manager.all(), generic.fk_field, None if about is None else about[1])
        if about is not None:
            rows = rows.filter(**{type_column: about[0]})
        other_label = other.related_model._meta.label_lower
        label = model._meta.label_lower
        for content_type_id, object_id, other_pk in rows.values_list(type_column, generic.fk_field, other.attname):
            if (holder := self._generic(content_type_id, object_id)) and other_pk is not None:
                yield Reference(f"{other_label}:{other_pk}", holder, link.other_field, label)

    def _polymorphic(self, through: PolymorphicThrough, pks: list[int] | None) -> Iterable[Reference]:
        source_label = through.source_model._meta.label_lower
        rows = _within(through.model.objects.all(), "source_id", pks).values_list("source_id", "content_type_id", "object_id")
        for source_pk, content_type_id, object_id in rows:
            if target := self._generic(content_type_id, object_id):
                yield Reference(target, f"{source_label}:{source_pk}", through.name, source_label)

    def _custom_fields(self, holder_model: type[models.Model] | None, pks: list[int] | None) -> Iterable[Reference]:
        fields = CustomField.objects.filter(type__in=OBJECT_FIELD_TYPES).select_related("related_object_type").prefetch_related("object_types")
        for field in fields:
            target_model = field.related_object_type.model_class() if field.related_object_type else None
            if self.skipped(target_model):
                continue
            target_label = target_model._meta.label_lower
            for object_type in field.object_types.all():
                model = object_type.model_class()
                if self.skipped(model) or (holder_model is not None and model is not holder_model):
                    continue
                label = model._meta.label_lower
                rows = _within(model._default_manager.filter(custom_field_data__has_key=field.name), "pk", pks)
                for pk, value in rows.values_list("pk", f"custom_field_data__{field.name}"):
                    for target_pk in value if isinstance(value, list) else [value]:
                        if target_pk is not None:
                            yield Reference(f"{target_label}:{target_pk}", f"{label}:{pk}", field.name, label)


def add_references(graph: KeyedGraph, references: Iterable[Reference]) -> set[str]:
    """Add the references as edges from the referenced object to the holder; return the holders."""
    holders: set[str] = set()
    for reference in references:
        if reference.target == reference.holder:
            continue
        add_key_node(graph, reference.target)
        add_key_node(graph, reference.holder)
        add_edge(graph, reference.target, reference.holder, Layer.REFERENCES, reference.relation, source=reference.source)
        holders.add(reference.holder)
    return holders


def add_references_layer(graph: KeyedGraph, excluded: frozenset[str] = frozenset()) -> None:
    """Every stored link between two objects becomes an edge from the referenced object to the holder."""
    add_references(graph, ReferenceReader(excluded).references())
