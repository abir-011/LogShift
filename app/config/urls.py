"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path, include
from django.contrib.auth import views as auth_views
from accounts.views import users_home
from alerts.views import resolve_home
from dashboard.views import (
    health_check,
    dashboard_home,
    infrastructure_home,
    InfrastructureMetricIngestView,
    log_management_home,
    appearance_preference,
)

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/v1/", include("logs.urls")),
    path("api/v1/", include("alerts.urls")),
    path("api/v1/", include("accounts.urls")),
    path("health/", health_check, name="health-check"),
    path(
        "login/",
        auth_views.LoginView.as_view(template_name="registration/login.html"),
        name="login",
    ),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("", dashboard_home, name="dashboard-home"),
    path(
        "api/v1/infrastructure/metrics/",
        InfrastructureMetricIngestView.as_view(),
        name="infrastructure-metric-ingest",
    ),
    path(
    "infrastructure/",
    infrastructure_home,
    name="infrastructure-home",
    ),
    path(
        "administration/logs/",
        log_management_home,
        name="log-management-home",
    ),
    path("administration/users/", users_home, name="users-home"),
    path("resolve/", resolve_home, name="resolve-home"),
    path(
        "account/appearance/",
        appearance_preference,
        name="appearance-preference",
    ),
]
