from django.urls import path

from . import api

urlpatterns = [
    path("users/", api.UserListView.as_view()),
    path("users/audit/", api.UserAuditView.as_view()),
    path("users/<int:user_id>/", api.UserDetailView.as_view()),
    path("users/<int:user_id>/password/", api.UserPasswordView.as_view()),
]
