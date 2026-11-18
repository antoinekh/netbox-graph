from django.urls import path

from . import views

urlpatterns = [
    path("single-points-of-failure/", views.SinglePointsOfFailureView.as_view(), name="spof"),
    path("what-if/", views.WhatIfView.as_view(), name="what_if"),
    path("explorer/", views.ExplorerView.as_view(), name="explorer"),
]
