from django.contrib import admin

from core.models import AuditEvent, TenantSchool, User


@admin.register(TenantSchool)
class TenantSchoolAdmin(admin.ModelAdmin):
    exclude = ("db_password_encrypted",)
    list_display = ("slug", "name", "status", "db_name")
    search_fields = ("slug", "name")


@admin.register(User)
class UserAdmin(admin.ModelAdmin):
    exclude = ("password", "username")
    list_display = ("email", "phone", "app_scope", "school", "is_active")
    search_fields = ("email", "phone")
    list_filter = ("app_scope", "is_active")


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    list_display = ("created_at", "app_scope", "module", "action", "entity_type", "actor_name", "role")
    list_filter = ("app_scope", "module", "entity_type", "action")
    search_fields = ("actor_name", "headline", "entity_id")
    readonly_fields = (
        "id",
        "actor",
        "actor_name",
        "role",
        "campus_id",
        "app_scope",
        "module",
        "entity_type",
        "entity_id",
        "action",
        "before_json",
        "after_json",
        "headline",
        "ip_address",
        "created_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
