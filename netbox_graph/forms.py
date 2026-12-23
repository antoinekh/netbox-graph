from collections import defaultdict
from collections.abc import Callable
from enum import StrEnum

from django import forms
from django.apps import apps
from django.db import models
from django.urls import reverse
from utilities.forms.widgets import APISelect, APISelectMultiple

from .impact import DIRECTION_LABELS, EXPLORABLE_MODELS, MAX_PATH_HOPS, MAX_PATHS, SEARCH_LAYERS, Limits, group_title, max_results_from
from .permissions import viewable
from .settings import get_settings
from .simulation import FAILABLE_MODELS, PORT_MODELS


def type_choices(types: list[str]) -> list[tuple[str, list[tuple[str, str]]]]:
    """The curated assets first, then every other type under its app."""
    by_app: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for model in types:
        group = "Assets" if model in EXPLORABLE_MODELS else str(apps.get_app_config(model.split(".")[0]).verbose_name)
        by_app[group].append((model, group_title(model)))
    assets = by_app.pop("Assets", [])
    return [("Assets", assets), *sorted(by_app.items())] if assets else sorted(by_app.items())


class LimitsForm(forms.Form):
    """Target types, layers, max depth and max results; an empty field means no limit."""

    target_types = forms.MultipleChoiceField(required=False, label="Target types")
    layers = forms.MultipleChoiceField(required=False, choices=[(layer.value, layer.value.title()) for layer in SEARCH_LAYERS])
    max_depth = forms.IntegerField(required=False, min_value=1)
    max_results = forms.IntegerField(required=False, min_value=0)

    def __init__(self, *args, types: list[str], **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["target_types"].choices = type_choices(types)
        default = get_settings().default_max_results
        self.fields["max_depth"].widget.attrs.update({"class": "form-control", "placeholder": "no limit"})
        self.fields["max_results"].widget.attrs.update(
            {"class": "form-control", "placeholder": str(default) if default else "no limit", "title": "0 means no limit"}
        )

    def limits(self) -> Limits:
        return Limits(
            max_depth=self.cleaned_data["max_depth"],
            max_results=max_results_from(self.cleaned_data["max_results"]),
            target_models=frozenset(self.cleaned_data["target_types"]),
            layers=frozenset(self.cleaned_data["layers"]),
        )


def object_label(obj: models.Model) -> str:
    """`dmi01-akron-rtr01 Gi0/0/0 (interface)`: a port reads better with its device, and the type tells apart same names."""
    name = f"{obj.device} {obj}" if obj._meta.label_lower in PORT_MODELS else str(obj)
    return f"{name} ({obj._meta.verbose_name})"


def viewable_objects(keys: list[str], user, accept: Callable[[str], bool]) -> dict[str, models.Model]:
    """The objects behind accepted `app_label.model:pk` keys that the user may view, by key."""
    pks_by_label: dict[str, list[str]] = defaultdict(list)
    for key in keys:
        label, _, pk = key.partition(":")
        if pk.isdigit() and accept(key):
            pks_by_label[label].append(pk)
    found: dict[str, models.Model] = {}
    for label, pks in pks_by_label.items():
        try:
            model = apps.get_model(label)
        except (LookupError, ValueError):
            continue
        found |= {f"{label}:{obj.pk}": obj for obj in viewable(model, user).filter(pk__in=pks)}
    return found


def object_search(multiple: bool = False, failable: bool = False) -> forms.Widget:
    """A NetBox select that searches every object of the graph, custom objects included, as the user types."""
    widget = (APISelectMultiple if multiple else APISelect)(api_url=reverse("plugins-api:netbox_graph-api:objects"))
    if failable:
        widget.add_query_param("failable", "true")
    widget.attrs["placeholder"] = "Type a name to search"
    return widget


class ObjectChoicesMixin:
    """The search fields hold `app_label.model:pk` keys; a submitted key must be a choice to be valid and shown again."""

    object_fields: tuple[str, ...] = ()

    def __init__(self, *args, selected: dict[str, models.Model], **kwargs):
        super().__init__(*args, **kwargs)
        for name in self.object_fields:
            self.fields[name].widget = object_search()
            self.fields[name].choices = [("", "---------"), *((key, object_label(obj)) for key, obj in selected.items())]


class DependenciesForm(ObjectChoicesMixin, LimitsForm):
    source = forms.ChoiceField()
    direction = forms.ChoiceField(required=False, choices=[(direction.value, label) for direction, label in DIRECTION_LABELS.items()])
    field_order = ("source", "target_types", "direction", "layers", "max_depth", "max_results")
    object_fields = ("source",)


class ExplorerMode(StrEnum):
    DEPENDENCIES = "dependencies"
    PATH = "path"


class PathChoice(StrEnum):
    SHORTEST = "shortest"
    ALL = "all"


class PathForm(ObjectChoicesMixin, forms.Form):
    source = forms.ChoiceField()
    destination = forms.ChoiceField()
    max_depth = forms.IntegerField(required=False, min_value=1, max_value=MAX_PATH_HOPS, initial=10, widget=forms.NumberInput(attrs={"class": "form-control"}))
    max_paths = forms.IntegerField(required=False, min_value=1, max_value=MAX_PATHS, initial=10, widget=forms.NumberInput(attrs={"class": "form-control"}))
    paths = forms.ChoiceField(
        required=False,
        choices=((PathChoice.SHORTEST, "Shortest paths only"), (PathChoice.ALL, "Every path within the max depth")),
    )
    object_fields = ("source", "destination")


class WhatIfForm(forms.Form):
    """One search across every type that can fail, so a site, a rack, a port or a VM fails as easily as a device."""

    objects = forms.MultipleChoiceField(label="Objects that fail")

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["objects"].widget = object_search(multiple=True, failable=True)
        # The selected objects must be choices, so the form shows them again after the simulation.
        keys = self.data.getlist("objects") if self.is_bound else []
        selected = viewable_objects(keys, user, accept=lambda key: key.partition(":")[0] in FAILABLE_MODELS)
        self.fields["objects"].choices = [(key, object_label(obj)) for key, obj in selected.items()]
        self.selected = selected

    def clean_objects(self) -> list[models.Model]:
        return [self.selected[key] for key in self.cleaned_data["objects"]]
