from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin

from .models import (
    AuditLog,
    Car,
    Customer,
    Deal,
    DealStageChange,
    Document,
    Note,
    Payment,
    SalesTarget,
    StaffProfile,
    Task,
    get_staff_role,
)


def is_crm_administrator(user):
    return user.is_active and (
        user.is_superuser
        or (
            user.is_staff
            and get_staff_role(user) == StaffProfile.Role.ADMINISTRATOR
        )
    )


class AdministratorOnlyAdmin:
    def has_module_permission(self, request):
        return is_crm_administrator(request.user)

    def has_view_permission(self, request, obj=None):
        return is_crm_administrator(request.user)

    def has_add_permission(self, request):
        return is_crm_administrator(request.user)

    def has_change_permission(self, request, obj=None):
        return is_crm_administrator(request.user)

    def has_delete_permission(self, request, obj=None):
        return is_crm_administrator(request.user)


class StaffProfileInline(admin.StackedInline):
    model = StaffProfile
    can_delete = False
    extra = 0
    max_num = 1
    verbose_name = "CRM lavozimi"
    verbose_name_plural = "CRM lavozimi"
    fields = ("role", "telegram_chat_id")


class CRMUserAdmin(AdministratorOnlyAdmin, UserAdmin):
    inlines = (StaffProfileInline,)

User = get_user_model()
admin.site.unregister(User)
admin.site.register(User, CRMUserAdmin)


@admin.register(Car)
class CarAdmin(AdministratorOnlyAdmin, admin.ModelAdmin):
    list_display = ("model_name", "trim", "year", "color", "vin", "price", "status")
    list_filter = ("status", "model_name")
    search_fields = ("model_name", "color", "vin")


@admin.register(Customer)
class CustomerAdmin(AdministratorOnlyAdmin, admin.ModelAdmin):
    list_display = ("name", "phone", "source", "interested_car", "created_at")
    list_filter = ("source", "created_at")
    search_fields = ("name", "phone")
    date_hierarchy = "created_at"


@admin.register(Deal)
class DealAdmin(AdministratorOnlyAdmin, admin.ModelAdmin):
    list_display = ("customer", "manager", "car", "stage", "total_price", "payment_type", "closed_at")
    list_filter = ("stage", "lost_reason", "payment_type", "manager")
    search_fields = ("customer__name", "customer__phone", "manager__username")


@admin.register(Note)
class NoteAdmin(AdministratorOnlyAdmin, admin.ModelAdmin):
    list_display = ("customer", "author", "created_at")
    search_fields = ("customer__name", "text")
    date_hierarchy = "created_at"


@admin.register(Task)
class TaskAdmin(AdministratorOnlyAdmin, admin.ModelAdmin):
    list_display = ("title", "customer", "kind", "assignee", "due_at", "is_done")
    list_filter = ("is_done", "kind", "assignee")
    search_fields = ("title", "customer__name")


@admin.register(Document)
class DocumentAdmin(AdministratorOnlyAdmin, admin.ModelAdmin):
    list_display = ("title", "deal", "kind", "size", "created_by", "created_at")
    list_filter = ("kind",)
    search_fields = ("title", "deal__customer__name")


@admin.register(Payment)
class PaymentAdmin(AdministratorOnlyAdmin, admin.ModelAdmin):
    list_display = ("deal", "amount", "method", "paid_at", "created_by")
    list_filter = ("method", "paid_at")
    search_fields = ("deal__customer__name", "comment")
    date_hierarchy = "paid_at"


@admin.register(SalesTarget)
class SalesTargetAdmin(AdministratorOnlyAdmin, admin.ModelAdmin):
    list_display = ("user", "month", "sales_count", "revenue")
    list_filter = ("month", "user")


@admin.register(DealStageChange)
class DealStageChangeAdmin(AdministratorOnlyAdmin, admin.ModelAdmin):
    list_display = ("deal", "from_stage", "to_stage", "changed_by", "changed_at")
    list_filter = ("to_stage", "changed_by")
    search_fields = ("deal__customer__name",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(AuditLog)
class AuditLogAdmin(AdministratorOnlyAdmin, admin.ModelAdmin):
    """Read-only: the journal is only useful if nobody can rewrite it."""

    list_display = ("created_at", "user", "message", "customer")
    list_filter = ("user",)
    search_fields = ("message", "customer__name")
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
