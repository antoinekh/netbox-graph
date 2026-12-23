from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum

from django.apps import apps
from django.contrib.contenttypes.fields import GenericForeignKey, GenericRel, GenericRelation
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.db.models import FETCH_PEERS, ForeignObjectRel, Q
from extras.choices import CustomFieldTypeChoices
from extras.models import CustomField


class EdgeClass(str, Enum):
    IMPACT = "impact"
    CONTEXT = "context"


class RelationKind(str, Enum):
    FORWARD = "forward field"
    REVERSE = "reverse field"
    GENERIC = "generic relation"
    CUSTOM_FIELD = "custom field"


# The single place that says whether a failure propagates along a relation: the key is the model on the
# other side of the relation (or the model that stores it, for generic relations). Unlisted models are context.
EDGE_CLASSES: dict[str, EdgeClass] = {
    # Physical
    "dcim.cable": EdgeClass.IMPACT,
    "dcim.cabletermination": EdgeClass.IMPACT,
    "dcim.interface": EdgeClass.IMPACT,
    "dcim.frontport": EdgeClass.IMPACT,
    "dcim.rearport": EdgeClass.IMPACT,
    "dcim.consoleport": EdgeClass.IMPACT,
    "dcim.consoleserverport": EdgeClass.IMPACT,
    "dcim.device": EdgeClass.IMPACT,
    "dcim.module": EdgeClass.IMPACT,
    "dcim.virtualchassis": EdgeClass.IMPACT,
    "circuits.circuit": EdgeClass.IMPACT,
    "circuits.circuittermination": EdgeClass.IMPACT,
    "circuits.providernetwork": EdgeClass.IMPACT,
    # Power
    "dcim.powerport": EdgeClass.IMPACT,
    "dcim.poweroutlet": EdgeClass.IMPACT,
    "dcim.powerfeed": EdgeClass.IMPACT,
    "dcim.powerpanel": EdgeClass.IMPACT,
    # Virtualization
    "virtualization.cluster": EdgeClass.IMPACT,
    "virtualization.virtualmachine": EdgeClass.IMPACT,
    "virtualization.vminterface": EdgeClass.IMPACT,
    # Services
    "ipam.ipaddress": EdgeClass.IMPACT,
    "ipam.vlan": EdgeClass.IMPACT,
    "vpn.tunnel": EdgeClass.IMPACT,
    "vpn.tunneltermination": EdgeClass.IMPACT,
    "vpn.l2vpn": EdgeClass.IMPACT,
    "vpn.l2vpntermination": EdgeClass.IMPACT,
}


def edge_class_for(model_label: str) -> EdgeClass:
    return EDGE_CLASSES.get(model_label, EdgeClass.CONTEXT)


# Bookkeeping, schema and user records: they point to objects, but no asset depends on them.
IGNORED_APPS = frozenset({"admin", "auth", "contenttypes", "django_rq", "sessions", "social_django", "taggit", "users", "netbox_graph"})
IGNORED_MODELS = frozenset({
    "core.autosyncrecord", "core.configrevision", "core.job", "core.managedfile", "core.objectchange", "core.objecttype",
    "dcim.cablepath",
    "extras.bookmark", "extras.cachedvalue", "extras.dashboard", "extras.eventrule", "extras.notification",
    "extras.notificationgroup", "extras.savedfilter", "extras.subscription", "extras.tableconfig",
    "netbox_custom_objects.customobjecttype", "netbox_custom_objects.customobjecttypefield",
    "netbox_custom_objects.customobjecttypeconstraint", "netbox_custom_objects.customobjectobjecttype",
})


def is_ignored(model: type[models.Model] | None) -> bool:
    if model is None or model is ContentType:
        return True
    return model._meta.app_label in IGNORED_APPS or model._meta.label_lower in IGNORED_MODELS


@dataclass(frozen=True)
class LinkModel:
    """A record that only links the object of its generic key to another object, such as a tag or a cable."""

    object_field: str
    other_field: str


# Through these records, the object on the generic side is shown with the other end (the cable, not the
# cable termination row), and the other end is shown with the object (the tagged device, not the tagged item).
LINK_MODELS: dict[str, LinkModel] = {
    "circuits.circuitgroupassignment": LinkModel("member", "group"),
    "dcim.cabletermination": LinkModel("termination", "cable"),
    "extras.taggeditem": LinkModel("content_object", "tag"),
    "ipam.fhrpgroupassignment": LinkModel("interface", "group"),
    "tenancy.contactassignment": LinkModel("object", "contact"),
    "vpn.l2vpntermination": LinkModel("assigned_object", "l2vpn"),
    "vpn.tunneltermination": LinkModel("termination", "tunnel"),
}


@dataclass(frozen=True)
class GenericSource:
    """A model that points to any object through a (content type, object id) pair."""

    model: str
    name: str
    type_field: str
    id_field: str

    @property
    def target(self) -> str | None:
        link = LINK_MODELS.get(self.model)
        return link.other_field if link and link.object_field == self.name else None


def generic_sources() -> tuple[GenericSource, ...]:
    """Every generic foreign key of every installed model, plugins and custom objects included."""
    return tuple(
        GenericSource(model._meta.label_lower, field.name, field.ct_field, field.fk_field)
        for model in apps.get_models()
        if not is_ignored(model)
        for field in model._meta.private_fields
        if isinstance(field, GenericForeignKey)
    )


@dataclass(frozen=True)
class PolymorphicThrough:
    """The link table of a polymorphic multi-object field of a custom object: not in the Django model metadata."""

    model: type[models.Model]

    @property
    def source_model(self) -> type[models.Model]:
        return self.model._meta.get_field("source").related_model

    @property
    def name(self) -> str:
        # The table is named `custom_objects_<type id>_<field name>`.
        return self.model._meta.db_table.split("_", 3)[3]


def polymorphic_throughs() -> tuple[PolymorphicThrough, ...]:
    columns = {"source", "content_type_id", "object_id"}
    return tuple(
        PolymorphicThrough(model)
        for model in apps.get_models()
        if model._meta.app_label == "netbox_custom_objects" and columns <= {field.name for field in model._meta.get_fields()}
    )


OBJECT_FIELD_TYPES = (CustomFieldTypeChoices.TYPE_OBJECT, CustomFieldTypeChoices.TYPE_MULTIOBJECT)

# Generic relations of a device or VM are mostly stored on its components (an IP is on an interface), so
# the components are queried too.
COMPONENT_ACCESSORS: dict[str, tuple[str, ...]] = {
    "dcim.device": ("interfaces", "frontports", "rearports", "consoleports", "consoleserverports", "powerports", "poweroutlets"),
    "virtualization.virtualmachine": ("interfaces",),
}


@dataclass(frozen=True)
class Relation:
    kind: RelationKind
    edge_class: EdgeClass
    label: str
    obj: models.Model
    via: models.Model | None = None


def discover_relations(obj: models.Model) -> list[Relation]:
    return [
        *_forward_relations(obj),
        *_reverse_relations(obj),
        *_generic_relations(obj),
        *_polymorphic_relations(obj),
        *_custom_field_relations(obj),
    ]


def field_label(name: str) -> str:
    """`device_type` reads as `device type`, like the NetBox field labels."""
    return name.replace("_", " ")


def _relation(kind: RelationKind, label: str, related: models.Model, via: models.Model | None = None, classify_as: str | None = None) -> Relation:
    edge_class = edge_class_for(classify_as or related._meta.label_lower)
    return Relation(kind=kind, edge_class=edge_class, label=field_label(label), obj=related, via=via)


def _is_hidden(field: models.Field) -> bool:
    # Leading-underscore fields are denormalized caches (_site, _path...) that repeat another relation.
    return field.name.startswith("_")


def _batched(queryset: models.QuerySet) -> models.QuerySet:
    """The other end of a link record, or the name of an object, comes from a related object: one query for all the rows."""
    return queryset.fetch_mode(FETCH_PEERS)


def _forward_relations(obj: models.Model) -> Iterable[Relation]:
    for field in obj._meta.get_fields():
        if _is_hidden(field) or isinstance(field, GenericRelation) or field.auto_created:
            continue
        if isinstance(field, GenericForeignKey):
            if related := getattr(obj, field.name):
                yield _relation(RelationKind.FORWARD, field.name, related)
            continue
        if not field.is_relation or is_ignored(field.related_model):
            continue
        if field.many_to_many:
            for related in _batched(getattr(obj, field.name).all()):
                yield _relation(RelationKind.FORWARD, field.name, related)
        elif related := getattr(obj, field.name, None):
            yield _relation(RelationKind.FORWARD, field.name, related)


def _reverse_relations(obj: models.Model) -> Iterable[Relation]:
    through_models = {through.model for through in polymorphic_throughs()}
    # Hidden relations (related_name="+") count too: a device points to its primary IP without a reverse accessor.
    for rel in (field for field in obj._meta.get_fields(include_hidden=True) if isinstance(field, ForeignObjectRel)):
        holder = rel.related_model
        if isinstance(rel, GenericRel) or _is_hidden(rel.field) or is_ignored(holder) or holder._meta.auto_created or holder in through_models:
            continue
        # The `tags` field of each model lists the tagged objects by type already.
        if holder._meta.label_lower == "extras.taggeditem":
            continue
        label = f"{holder._meta.verbose_name} ({rel.field.name})"
        link = LINK_MODELS.get(holder._meta.label_lower)
        shows_object = link is not None and link.other_field == rel.field.name
        for record in _batched(holder._default_manager.filter(**{rel.field.name: obj})):
            related = getattr(record, link.object_field) if shows_object else record
            if related is not None:
                yield _relation(RelationKind.REVERSE, label, related, classify_as=holder._meta.label_lower if shows_object else None)


def _generic_relations(obj: models.Model) -> Iterable[Relation]:
    holders: dict[int, dict[int, models.Model | None]] = {ContentType.objects.get_for_model(obj).pk: {obj.pk: None}}
    for accessor in COMPONENT_ACCESSORS.get(obj._meta.label_lower, ()):
        for component in getattr(obj, accessor).all():
            holders.setdefault(ContentType.objects.get_for_model(component).pk, {})[component.pk] = component

    for source in generic_sources():
        # The `tags` field of the object lists its tags already.
        if source.model == "extras.taggeditem":
            continue
        model = apps.get_model(source.model)
        type_column = model._meta.get_field(source.type_field).attname
        pointing_here = Q()
        for content_type_id, by_pk in holders.items():
            pointing_here |= Q(**{type_column: content_type_id, f"{source.id_field}__in": list(by_pk)})
        for record in _batched(model._default_manager.filter(pointing_here)):
            related = getattr(record, source.target) if source.target else record
            if related is None:
                continue
            via = holders[getattr(record, type_column)][getattr(record, source.id_field)]
            label = f"{model._meta.verbose_name} ({source.name})"
            yield _relation(RelationKind.GENERIC, label, related, via=via, classify_as=source.model)


def objects_by_type(pairs: Iterable[tuple[int, int]]) -> Iterable[models.Model]:
    """The objects behind (content type id, object id) pairs, with one query per type."""
    pks_by_type: dict[int, set[int]] = defaultdict(set)
    for content_type_id, object_id in pairs:
        pks_by_type[content_type_id].add(object_id)
    for content_type_id, pks in pks_by_type.items():
        if model := ContentType.objects.get_for_id(content_type_id).model_class():
            yield from _batched(model._default_manager.filter(pk__in=pks))


def _polymorphic_relations(obj: models.Model) -> Iterable[Relation]:
    content_type = ContentType.objects.get_for_model(obj)
    for through in polymorphic_throughs():
        if isinstance(obj, through.source_model):
            pairs = through.model.objects.filter(source=obj).values_list("content_type_id", "object_id")
            for related in objects_by_type(pairs):
                yield _relation(RelationKind.GENERIC, through.name, related)
        for row in through.model.objects.filter(content_type_id=content_type.pk, object_id=obj.pk).select_related("source"):
            yield _relation(RelationKind.GENERIC, f"{through.source_model._meta.verbose_name} ({through.name})", row.source)


def _custom_field_relations(obj: models.Model) -> Iterable[Relation]:
    content_type = ContentType.objects.get_for_model(obj)

    # Other objects whose object custom field points to this object.
    for field in CustomField.objects.filter(type__in=OBJECT_FIELD_TYPES, related_object_type=content_type):
        if field.type == CustomFieldTypeChoices.TYPE_OBJECT:
            lookup = {f"custom_field_data__{field.name}": obj.pk}
        else:
            lookup = {f"custom_field_data__{field.name}__contains": [obj.pk]}
        for object_type in field.object_types.all():
            if model := object_type.model_class():
                for related in _batched(model._default_manager.filter(**lookup)):
                    yield _relation(RelationKind.CUSTOM_FIELD, f"{model._meta.verbose_name} ({field.name})", related, classify_as="extras.customfield")

    # Objects this object points to through its own object custom fields.
    for field in CustomField.objects.filter(type__in=OBJECT_FIELD_TYPES, object_types=content_type):
        value = (getattr(obj, "custom_field_data", None) or {}).get(field.name)
        if not value or not (model := field.related_object_type.model_class()):
            continue
        pks = value if isinstance(value, list) else [value]
        for related in _batched(model._default_manager.filter(pk__in=pks)):
            yield _relation(RelationKind.CUSTOM_FIELD, field.name, related, classify_as="extras.customfield")
