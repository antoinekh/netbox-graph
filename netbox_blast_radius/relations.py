from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum

from django.apps import apps
from django.contrib.contenttypes.fields import GenericForeignKey, GenericRel, GenericRelation
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ObjectDoesNotExist
from django.db import models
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
    # Context only (listed for readability, this is also the default)
    "extras.tag": EdgeClass.CONTEXT,
    "extras.journalentry": EdgeClass.CONTEXT,
    "extras.imageattachment": EdgeClass.CONTEXT,
    "extras.customfield": EdgeClass.CONTEXT,
    "tenancy.tenant": EdgeClass.CONTEXT,
    "tenancy.contact": EdgeClass.CONTEXT,
    "tenancy.contactassignment": EdgeClass.CONTEXT,
    "dcim.site": EdgeClass.CONTEXT,
    "dcim.location": EdgeClass.CONTEXT,
    "dcim.rack": EdgeClass.CONTEXT,
}


def edge_class_for(model_label: str) -> EdgeClass:
    return EDGE_CLASSES.get(model_label, EdgeClass.CONTEXT)


@dataclass(frozen=True)
class GenericSource:
    """A model that points to any object through a (content type, object id) pair."""

    model: str
    type_field: str
    id_field: str
    target: str | None = None


# `target` names the attribute shown to the user instead of the intermediate record (the cable, not the
# cable termination row).
GENERIC_SOURCES: tuple[GenericSource, ...] = (
    GenericSource("tenancy.contactassignment", "object_type", "object_id", target="contact"),
    GenericSource("extras.journalentry", "assigned_object_type", "assigned_object_id"),
    GenericSource("extras.imageattachment", "object_type", "object_id"),
    GenericSource("ipam.ipaddress", "assigned_object_type", "assigned_object_id"),
    GenericSource("dcim.cabletermination", "termination_type", "termination_id", target="cable"),
    GenericSource("vpn.tunneltermination", "termination_type", "termination_id", target="tunnel"),
    GenericSource("vpn.l2vpntermination", "assigned_object_type", "assigned_object_id", target="l2vpn"),
    GenericSource("circuits.circuittermination", "termination_type", "termination_id", target="circuit"),
)

# Generic relations of a device or VM are mostly stored on its components (an IP is on an interface), so
# the components are queried too.
COMPONENT_ACCESSORS: dict[str, tuple[str, ...]] = {
    "dcim.device": ("interfaces", "frontports", "rearports", "consoleports", "consoleserverports", "powerports", "poweroutlets"),
    "virtualization.virtualmachine": ("interfaces",),
}

OBJECT_FIELD_TYPES = (CustomFieldTypeChoices.TYPE_OBJECT, CustomFieldTypeChoices.TYPE_MULTIOBJECT)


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
        *_custom_field_relations(obj),
    ]


def _relation(kind: RelationKind, label: str, related: models.Model, via: models.Model | None = None, classify_as: str | None = None) -> Relation:
    edge_class = edge_class_for(classify_as or related._meta.label_lower)
    return Relation(kind=kind, edge_class=edge_class, label=label, obj=related, via=via)


def _is_hidden(field: models.Field) -> bool:
    # Leading-underscore fields are denormalized caches (_site, _path...) that repeat another relation.
    return field.name.startswith("_")


def _forward_relations(obj: models.Model) -> Iterable[Relation]:
    for field in obj._meta.get_fields():
        if _is_hidden(field) or isinstance(field, GenericRelation) or field.auto_created:
            continue
        if isinstance(field, GenericForeignKey):
            if related := getattr(obj, field.name):
                yield _relation(RelationKind.FORWARD, field.name, related)
            continue
        if not field.is_relation or field.related_model is ContentType:
            continue
        if field.many_to_many:
            for related in getattr(obj, field.name).all():
                yield _relation(RelationKind.FORWARD, field.name, related)
        elif related := getattr(obj, field.name, None):
            yield _relation(RelationKind.FORWARD, field.name, related)


def _reverse_relations(obj: models.Model) -> Iterable[Relation]:
    for rel in obj._meta.related_objects:
        accessor = rel.get_accessor_name()
        if not accessor or accessor.endswith("+") or isinstance(rel, GenericRel) or _is_hidden(rel.field):
            continue
        if rel.one_to_one:
            try:
                yield _relation(RelationKind.REVERSE, accessor, getattr(obj, accessor))
            except ObjectDoesNotExist:
                pass
            continue
        for related in getattr(obj, accessor).all():
            yield _relation(RelationKind.REVERSE, accessor, related)


def _generic_relations(obj: models.Model) -> Iterable[Relation]:
    holders: dict[ContentType, dict[int, models.Model | None]] = {ContentType.objects.get_for_model(obj): {obj.pk: None}}
    for accessor in COMPONENT_ACCESSORS.get(obj._meta.label_lower, ()):
        for component in getattr(obj, accessor).all():
            holders.setdefault(ContentType.objects.get_for_model(component), {})[component.pk] = component

    for source in GENERIC_SOURCES:
        model = apps.get_model(source.model)
        for content_type, by_pk in holders.items():
            records = model.objects.filter(**{source.type_field: content_type, f"{source.id_field}__in": list(by_pk)})
            for record in records:
                related = getattr(record, source.target) if source.target else record
                if related is None:
                    continue
                via = by_pk[getattr(record, source.id_field)]
                yield _relation(RelationKind.GENERIC, model._meta.verbose_name, related, via=via, classify_as=source.model)


def _custom_field_relations(obj: models.Model) -> Iterable[Relation]:
    content_type = ContentType.objects.get_for_model(obj)

    # Other objects whose object custom field points to this object.
    for field in CustomField.objects.filter(type__in=OBJECT_FIELD_TYPES, related_object_type=content_type):
        if field.type == CustomFieldTypeChoices.TYPE_OBJECT:
            lookup = {f"custom_field_data__{field.name}": obj.pk}
        else:
            lookup = {f"custom_field_data__{field.name}__contains": [obj.pk]}
        for object_type in field.object_types.all():
            for related in object_type.model_class().objects.filter(**lookup):
                yield _relation(RelationKind.CUSTOM_FIELD, f"{field.name} (points here)", related, classify_as="extras.customfield")

    # Objects this object points to through its own object custom fields.
    for field in CustomField.objects.filter(type__in=OBJECT_FIELD_TYPES, object_types=content_type):
        value = obj.custom_field_data.get(field.name)
        if not value:
            continue
        pks = value if isinstance(value, list) else [value]
        for related in field.related_object_type.model_class().objects.filter(pk__in=pks):
            yield _relation(RelationKind.CUSTOM_FIELD, field.name, related, classify_as="extras.customfield")
