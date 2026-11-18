from collections import defaultdict

from circuits.models import Circuit
from dcim.models import Cable, Device, PowerFeed, PowerPanel
from django import forms
from django.apps import apps
from utilities.forms.fields import DynamicModelMultipleChoiceField

from .impact import DIRECTION_LABELS, EXPLORABLE_MODELS, SEARCH_LAYERS, Limits, group_title, max_results_from
from .simulation import get_settings

# Form field that selects each model, used to link a single point of failure to its simulation.
WHAT_IF_FIELDS = {
    "dcim.device": "devices",
    "dcim.powerpanel": "power_panels",
    "dcim.powerfeed": "power_feeds",
    "circuits.circuit": "circuits",
    "dcim.cable": "cables",
}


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


class WhatIfForm(forms.Form):
    devices = DynamicModelMultipleChoiceField(queryset=Device.objects.all(), required=False)
    power_panels = DynamicModelMultipleChoiceField(queryset=PowerPanel.objects.all(), required=False)
    power_feeds = DynamicModelMultipleChoiceField(queryset=PowerFeed.objects.all(), required=False)
    circuits = DynamicModelMultipleChoiceField(queryset=Circuit.objects.all(), required=False)
    cables = DynamicModelMultipleChoiceField(queryset=Cable.objects.all(), required=False)

    def restrict_to(self, user) -> None:
        for field in self.fields.values():
            field.queryset = field.queryset.restrict(user, "view")

    def selected_objects(self) -> list:
        return [obj for name in self.fields for obj in self.cleaned_data.get(name) or ()]
