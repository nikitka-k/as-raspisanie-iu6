from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.forms import AdminUserCreationForm, UserChangeForm

from .models import Account, Classroom, CourseMilitaryDay, GroupUnavailability, Load, StudyGroup, Subject, TimeSlot

admin.site.site_header = "АС Расписание · справочники"
admin.site.index_title = "Управление данными"
admin.site.site_title = "АС Расписание"


class AccountCreateForm(AdminUserCreationForm):
    class Meta(AdminUserCreationForm.Meta):
        model = Account
        fields = ("username", "role", "display_name", "department", "study_group")


class AccountChangeForm(UserChangeForm):
    class Meta(UserChangeForm.Meta):
        model = Account
        fields = "__all__"


@admin.register(Account)
class AccountAdmin(UserAdmin):
    form = AccountChangeForm
    add_form = AccountCreateForm
    fieldsets = UserAdmin.fieldsets + (
        ("Расписание", {"fields": ("role", "display_name", "department", "study_group",
                                  "coordination_pending", "building_changes")}),
    )
    add_fieldsets = UserAdmin.add_fieldsets + (
        ("Расписание", {"fields": ("role", "display_name", "department", "study_group")}),
    )
    list_display = ("username", "display_name", "role", "study_group", "is_active")
    list_filter = ("role", "is_active")
    search_fields = ("username", "display_name")

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    has_add_permission = has_view_permission
    has_change_permission = has_view_permission
    has_delete_permission = has_view_permission


class CatalogAdmin(admin.ModelAdmin):
    def has_module_permission(self, request):
        return request.user.access_role == Account.Role.ADMIN

    def has_view_permission(self, request, obj=None):
        return request.user.access_role == Account.Role.ADMIN

    has_add_permission = has_view_permission
    has_change_permission = has_view_permission
    has_delete_permission = has_view_permission


@admin.register(StudyGroup)
class GroupAdmin(CatalogAdmin):
    list_display = ("code", "course", "size", "period_start", "period_end")
    search_fields = ("code",)


@admin.register(CourseMilitaryDay)
class CourseMilitaryDayAdmin(CatalogAdmin):
    list_display = ("course", "day")


@admin.register(GroupUnavailability)
class GroupUnavailabilityAdmin(CatalogAdmin):
    list_display = ("group", "day", "weeks", "reason")
    list_filter = ("day", "weeks")


@admin.register(Subject)
class SubjectAdmin(CatalogAdmin):
    list_display = ("code", "name", "stream_lecture_building")
    search_fields = ("code", "name")


@admin.register(Classroom)
class ClassroomAdmin(CatalogAdmin):
    list_display = ("number", "building", "capacity", "type", "schedulable", "inventory_use")
    list_filter = ("building", "type", "schedulable")


@admin.register(TimeSlot)
class SlotAdmin(CatalogAdmin):
    list_display = ("day", "pair_number", "start", "end")
    list_filter = ("day",)


@admin.register(Load)
class LoadDataAdmin(CatalogAdmin):
    fields = ("teacher", "subject", "kind", "weeks", "per_week", "academic_hours", "equipment", "equipment_wishes",
              "co_teachers", "period_start", "period_end")
    readonly_fields = ("teacher", "subject", "kind", "weeks", "per_week")
    list_display = ("subject", "kind", "teacher", "weeks", "status")
    list_filter = ("kind", "status")
    search_fields = ("subject__name", "teacher__display_name")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


admin.site.has_permission = lambda request: (
    request.user.is_active and request.user.access_role == Account.Role.ADMIN
)
