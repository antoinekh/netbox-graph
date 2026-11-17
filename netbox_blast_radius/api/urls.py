from django.urls import path

from . import views

urlpatterns = [
    path("devices/<int:pk>/impact/", views.DeviceImpactView.as_view(), name="device_impact"),
]
