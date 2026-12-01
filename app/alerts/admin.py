from django.contrib import admin

from .models import Alert, AlertEvent, AlertRule, AlertWorkerStatus


@admin.register(AlertRule)
class AlertRuleAdmin(admin.ModelAdmin):
    list_display = (
        "name", "kind", "severity", "threshold_label", "service_name",
        "environment", "window_minutes", "min_events", "enabled",
    )
    list_filter = ("kind", "severity", "enabled")
    list_editable = ("enabled",)
    search_fields = ("name", "service_name", "environment")
    readonly_fields = ("created_by", "created_at", "updated_at")

    @admin.display(description="Threshold")
    def threshold_label(self, rule):
        return rule.threshold_label

    def save_model(self, request, obj, form, change):
        if not change and obj.created_by is None:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)


class AlertEventInline(admin.TabularInline):
    model = AlertEvent
    extra = 0
    can_delete = False
    readonly_fields = ("at", "kind", "actor_username", "detail")
    fields = readonly_fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Alert)
class AlertAdmin(admin.ModelAdmin):
    list_display = (
        "title", "scope_key", "severity", "status", "observed_value",
        "threshold", "started_at", "resolved_at",
    )
    list_filter = ("status", "severity", "rule")
    search_fields = ("title", "scope_key", "summary")
    inlines = [AlertEventInline]

    # Alerts are opened and closed by the engine and the Resolve page, so the
    # admin is a read-only view of them.
    readonly_fields = [f.name for f in Alert._meta.fields]

    def has_add_permission(self, request):
        return False


@admin.register(AlertWorkerStatus)
class AlertWorkerStatusAdmin(admin.ModelAdmin):
    list_display = ("last_success_at", "last_duration_ms", "interval_seconds", "last_error_at")
    readonly_fields = [f.name for f in AlertWorkerStatus._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
