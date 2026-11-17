from circuits.models import Circuit
from dcim.models import Cable, Device, PowerFeed, PowerPanel
from django import forms
from utilities.forms.fields import DynamicModelMultipleChoiceField

from .impact import DIRECTION_LABELS, EXPLORABLE_MODELS, group_title

# Form field that selects each model, used to link a single point of failure to its simulation.
WHAT_IF_FIELDS = {
    "dcim.device": "devices",
    "dcim.powerpanel": "power_panels",
    "dcim.powerfeed": "power_feeds",
    "circuits.circuit": "circuits",
    "dcim.cable": "cables",
}


class DependenciesForm(forms.Form):
    source = forms.ChoiceField()
    target_types = forms.MultipleChoiceField(required=False, label="Target types")
    direction = forms.ChoiceField(required=False, choices=[(direction.value, label) for direction, label in DIRECTION_LABELS.items()])
    max_depth = forms.IntegerField(required=False, min_value=1, max_value=30, initial=6)
    max_results = forms.IntegerField(required=False, min_value=1, max_value=500, initial=200)

    def __init__(self, *args, objects: list, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["source"].choices = [("", "---------"), *objects]
        self.fields["target_types"].choices = [(model, group_title(model)) for model in EXPLORABLE_MODELS]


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
