from django.urls import path

from . import views

urlpatterns = [
    path("impact/", views.ObjectImpactView.as_view(), name="impact"),
    path("failure/", views.FailureView.as_view(), name="failure"),
    path("dependencies/", views.DependenciesView.as_view(), name="dependencies"),
    path("path/", views.PathView.as_view(), name="path"),
    path("objects/", views.ObjectSearchView.as_view(), name="objects"),
]
