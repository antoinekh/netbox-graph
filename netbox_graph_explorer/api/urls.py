from django.urls import path

from . import views

urlpatterns = [
    path("devices/<int:pk>/impact/", views.DeviceImpactView.as_view(), name="device_impact"),
    path("devices/<int:pk>/failure/", views.DeviceFailureView.as_view(), name="device_failure"),
    path("impact/", views.ObjectImpactView.as_view(), name="impact"),
    path("dependencies/", views.DependenciesView.as_view(), name="dependencies"),
    path("path/", views.PathView.as_view(), name="path"),
    path("failable/", views.FailableObjectsView.as_view(), name="failable"),
]
