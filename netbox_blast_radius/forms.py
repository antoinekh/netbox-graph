from circuits.models import Circuit
from dcim.models import Cable, Device, PowerFeed, PowerPanel
from django import forms
from utilities.forms.fields import DynamicModelMultipleChoiceField

# Form field that selects each model, used to link a single point of failure to its simulation.
WHAT_IF_FIELDS = {
    "dcim.device": "devices",
    "dcim.powerpanel": "power_panels",
    "dcim.powerfeed": "power_feeds",
    "circuits.circuit": "circuits",
    "dcim.cable": "cables",
}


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
