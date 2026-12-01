from django.urls import path

from . import api

urlpatterns = [
    path("alerts/", api.AlertListView.as_view(), name="alert-list"),
    path("alerts/summary/", api.AlertSummaryView.as_view(), name="alert-summary"),
    path("alerts/<int:alert_id>/", api.AlertDetailView.as_view(), name="alert-detail"),
    path(
        "alerts/<int:alert_id>/<str:action>/",
        api.AlertActionView.as_view(),
        name="alert-action",
    ),
    path("alert-rules/", api.AlertRuleListView.as_view(), name="alert-rule-list"),
    path("alert-rules/<int:rule_id>/", api.AlertRuleDetailView.as_view(), name="alert-rule-detail"),
]
