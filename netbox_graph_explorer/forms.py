from collections import defaultdict

from django import forms
from django.apps import apps
from django.db import models
from django.urls import reverse
from utilities.forms.widgets import APISelectMultiple

from .impact import DIRECTION_LABELS, EXPLORABLE_MODELS, SEARCH_LAYERS, Limits, group_title, max_results_from
from .simulation import FAILABLE_MODELS, PORT_MODELS, get_settings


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
        self.fields["max_results"].widget.attrs.update(
            placeholder=str(default) if default else "no limit",
            title="0 means no limit",
        )

    def limits(self) -> Limits:
        return Limits(
            max_depth=self.cleaned_data["max_depth"],
            max_results=max_results_from(self.cleaned_data["max_results"]),
            target_models=frozenset(self.cleaned_data["target_types"]),
            layers=frozenset(self.cleaned_data["layers"]),
        )


class DependenciesForm(LimitsForm):
    source = forms.ChoiceField()
    direction = forms.ChoiceField(required=False, choices=[(direction.value, label) for direction, label in DIRECTION_LABELS.items()])
    field_order = ("source", "target_types", "direction", "layers", "max_depth", "max_results")

    def __init__(self, *args, objects: list, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["source"].choices = [("", "---------"), *objects]


class PathForm(forms.Form):
    source = forms.ChoiceField()
    destination = forms.ChoiceField()
    max_depth = forms.IntegerField(required=False, min_value=1, max_value=30, initial=10)
    max_paths = forms.IntegerField(required=False, min_value=1, max_value=100, initial=10)
    paths = forms.ChoiceField(required=False, choices=(("shortest", "Shortest paths only"), ("all", "Every path within the max depth")))

    def __init__(self, *args, objects: list, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["source"].choices = [("", "---------"), *objects]
        self.fields["destination"].choices = [("", "---------"), *objects]


def failable_label(obj: models.Model) -> str:
    """`dmi01-akron-rtr01 Gi0/0/0 (interface)`: a port reads better with its device, and the type tells apart same names."""
    name = f"{obj.device} {obj}" if obj._meta.label_lower in PORT_MODELS else str(obj)
    return f"{name} ({obj._meta.verbose_name})"


def viewable_failable(keys: list[str], user) -> dict[str, models.Model]:
    """The objects behind `app_label.model:pk` keys that can fail and that the user may view, by key."""
    pks_by_label: dict[str, list[str]] = defaultdict(list)
    for key in keys:
        label, _, pk = key.partition(":")
        if label in FAILABLE_MODELS and pk.isdigit():
            pks_by_label[label].append(pk)
    return {
        f"{label}:{obj.pk}": obj
        for label, pks in pks_by_label.items()
        for obj in apps.get_model(label).objects.restrict(user, "view").filter(pk__in=pks)
    }


class WhatIfForm(forms.Form):
    """One search across every type that can fail, so a site, a rack, a port or a VM fails as easily as a device."""

    objects = forms.MultipleChoiceField(label="Objects that fail")

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields["objects"].widget = APISelectMultiple(api_url=reverse("plugins-api:netbox_graph_explorer-api:failable"))
        # The selected objects must be choices, so the form shows them again after the simulation.
        selected = viewable_failable(self.data.getlist("objects") if self.is_bound else [], user)
        self.fields["objects"].choices = [(key, failable_label(obj)) for key, obj in selected.items()]
        self.selected = selected

    def clean_objects(self) -> list[models.Model]:
        return [self.selected[key] for key in self.cleaned_data["objects"]]
