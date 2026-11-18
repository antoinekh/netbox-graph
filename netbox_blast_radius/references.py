from collections.abc import Iterable
from dataclasses import dataclass

import networkx as nx
from django.apps import apps
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from extras.models import CustomField
from taggit.managers import TaggableManager

from .graph import Layer, add_edge, add_key_node
from .relations import LINK_MODELS, OBJECT_FIELD_TYPES, LinkModel, PolymorphicThrough, is_ignored, polymorphic_throughs

# The curated layers already model these links with their own rules (cable orientation, tunnel roles, contacts).
CURATED_LINKS = frozenset({"dcim.cabletermination", "vpn.tunneltermination", "vpn.l2vpntermination", "tenancy.contactassignment"})


@dataclass(frozen=True)
class Reference:
    """A stored link: the object at `holder` depends on the object at `target`, through the field `relation`."""

    target: str
    holder: str
    relation: str


class ReferenceReader:
    """Reads every stored link between two objects with a few bulk queries, without loading the objects."""

    def __init__(self, excluded: frozenset[str]):
        self.labels = {content_type.pk: f"{content_type.app_label}.{content_type.model}" for content_type in ContentType.objects.all()}
        self.excluded = excluded
        self.throughs = polymorphic_throughs()

    def skipped(self, model: type[models.Model] | None) -> bool:
        return is_ignored(model) or model._meta.label_lower in self.excluded

    def skipped_label(self, label: str) -> bool:
        try:
            return self.skipped(apps.get_model(label))
        except LookupError:
            return True

    def references(self) -> Iterable[Reference]:
        through_models = {through.model for through in self.throughs}
        for model in apps.get_models():
            label = model._meta.label_lower
            if self.skipped(model) or label in CURATED_LINKS or model in through_models:
                continue
            if label in LINK_MODELS:
                yield from self._link(model, LINK_MODELS[label])
                continue
            yield from self._foreign_keys(model)
            yield from self._many_to_many(model)
            yield from self._generic_keys(model)
        for through in self.throughs:
            yield from self._polymorphic(through)
        yield from self._custom_fields()

    def _foreign_keys(self, model: type[models.Model]) -> Iterable[Reference]:
        fields = [
            field for field in model._meta.concrete_fields
            if field.is_relation and not field.name.startswith("_") and not field.remote_field.parent_link
            and field.target_field.primary_key and not self.skipped(field.related_model)
        ]
        if not fields:
            return
        label = model._meta.label_lower
        for pk, *values in model._default_manager.values_list("pk", *(field.attname for field in fields)):
            for field, value in zip(fields, values, strict=True):
                if value is not None:
                    yield Reference(f"{field.related_model._meta.label_lower}:{value}", f"{label}:{pk}", field.name)

    def _many_to_many(self, model: type[models.Model]) -> Iterable[Reference]:
        label = model._meta.label_lower
        for field in model._meta.many_to_many:
            # Tags are read once for every model, from their link records.
            if isinstance(field, TaggableManager) or field.name.startswith("_") or self.skipped(field.related_model):
                continue
            through = field.remote_field.through
            source = through._meta.get_field(field.m2m_field_name()).attname
            target = through._meta.get_field(field.m2m_reverse_field_name()).attname
            target_label = field.related_model._meta.label_lower
            for holder_pk, target_pk in through._default_manager.values_list(source, target):
                yield Reference(f"{target_label}:{target_pk}", f"{label}:{holder_pk}", field.name)

    def _generic(self, content_type_id: int | None, object_id: int | None) -> str | None:
        label = self.labels.get(content_type_id)
        if label is None or object_id is None or self.skipped_label(label):
            return None
        return f"{label}:{object_id}"

    def _generic_keys(self, model: type[models.Model]) -> Iterable[Reference]:
        label = model._meta.label_lower
        for field in model._meta.private_fields:
            if not isinstance(field, GenericForeignKey):
                continue
            type_column = model._meta.get_field(field.ct_field).attname
            for pk, content_type_id, object_id in model._default_manager.values_list("pk", type_column, field.fk_field):
                if target := self._generic(content_type_id, object_id):
                    yield Reference(target, f"{label}:{pk}", field.name)

    def _link(self, model: type[models.Model], link: LinkModel) -> Iterable[Reference]:
        """A tagged item says "this device depends on this tag": the link record itself is not an asset."""
        generic = next(field for field in model._meta.private_fields if isinstance(field, GenericForeignKey) and field.name == link.object_field)
        other = model._meta.get_field(link.other_field)
        if self.skipped(other.related_model):
            return
        type_column = model._meta.get_field(generic.ct_field).attname
        other_label = other.related_model._meta.label_lower
        for content_type_id, object_id, other_pk in model._default_manager.values_list(type_column, generic.fk_field, other.attname):
            if (holder := self._generic(content_type_id, object_id)) and other_pk is not None:
                yield Reference(f"{other_label}:{other_pk}", holder, link.other_field)

    def _polymorphic(self, through: PolymorphicThrough) -> Iterable[Reference]:
        source_label = through.source_model._meta.label_lower
        for source_pk, content_type_id, object_id in through.model.objects.values_list("source_id", "content_type_id", "object_id"):
            if target := self._generic(content_type_id, object_id):
                yield Reference(target, f"{source_label}:{source_pk}", through.name)

    def _custom_fields(self) -> Iterable[Reference]:
        fields = CustomField.objects.filter(type__in=OBJECT_FIELD_TYPES).select_related("related_object_type").prefetch_related("object_types")
        for field in fields:
            target_model = field.related_object_type.model_class() if field.related_object_type else None
            if self.skipped(target_model):
                continue
            target_label = target_model._meta.label_lower
            for object_type in field.object_types.all():
                holder_model = object_type.model_class()
                if self.skipped(holder_model):
                    continue
                holder_label = holder_model._meta.label_lower
                rows = holder_model._default_manager.filter(custom_field_data__has_key=field.name).values_list("pk", f"custom_field_data__{field.name}")
                for pk, value in rows:
                    for target_pk in value if isinstance(value, list) else [value]:
                        if target_pk is not None:
                            yield Reference(f"{target_label}:{target_pk}", f"{holder_label}:{pk}", field.name)


def add_references_layer(graph: nx.MultiDiGraph, excluded: frozenset[str] = frozenset()) -> None:
    """Every stored link between two objects becomes an edge from the referenced object to the holder."""
    for reference in ReferenceReader(excluded).references():
        if reference.target == reference.holder:
            continue
        add_key_node(graph, reference.target)
        add_key_node(graph, reference.holder)
        add_edge(graph, reference.target, reference.holder, Layer.REFERENCES, reference.relation)
