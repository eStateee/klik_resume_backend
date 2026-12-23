from django.contrib import admin
from django.db import transaction
from .models import (
    Branch, Location, TutorProfile, Manager,
    Group, Student, Resume, ParentReview,
    Category, Subcategory, Module, Lesson, TutorModule, News, Employee,
    MarketWave, MarketOrder, MarketOrderItem,
)
from .services import market


@admin.register(Branch)
class BranchAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'branch_crm_id')
    search_fields = ('name',)


@admin.register(Location)
class LocationAdmin(admin.ModelAdmin):
    list_display = ('id', 'location_crm_id', 'name', 'branch', 'is_active')
    list_filter = ('branch', 'is_active')


@admin.register(TutorProfile)
class TutorProfileAdmin(admin.ModelAdmin):
    list_display = ('id', 'tutor_name', 'phone_number', 'branch', 'is_active','is_senior')
    list_filter = ('branch', 'is_senior')
    search_fields = ('tutor_name', 'phone_number')


@admin.register(Manager)
class ManagerAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'phone', 'location', 'is_senior')
    list_filter = ('location', 'is_senior')
    search_fields = ('name', 'phone')


@admin.register(Group)
class GroupAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'crm_group_id', 'branch', 'location', 'tutor')
    list_filter = ('branch', 'location')
    search_fields = ('name', 'crm_group_id')


@admin.register(Student)
class StudentAdmin(admin.ModelAdmin):
    list_display = ('id', 'student_name', 'student_crm_id', 'group', 'branch')
    list_filter = ('branch',)
    search_fields = ('student_name', 'student_crm_id')


@admin.register(Resume)
class ResumeAdmin(admin.ModelAdmin):
    list_display = ('id', 'student', 'is_verified', 'created_at')
    list_filter = ('is_verified',)


@admin.register(ParentReview)
class ParentReviewAdmin(admin.ModelAdmin):
    list_display = ('id', 'student', 'created_at')


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'is_active')


@admin.register(Subcategory)
class SubcategoryAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'category', 'is_active')
    list_filter = ('category',)


@admin.register(Module)
class ModuleAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'subcategory', 'validity_period', 'is_active', 'is_public')
    list_filter = ('is_active', 'is_public', 'subcategory')


@admin.register(Lesson)
class LessonAdmin(admin.ModelAdmin):
    list_display = ('id', 'lesson_number', 'module')
    list_filter = ('module',)


@admin.register(TutorModule)
class TutorModuleAdmin(admin.ModelAdmin):
    list_display = ('id', 'tutor', 'module', 'expires_at')
    list_filter = ('module',)


@admin.register(News)
class NewsAdmin(admin.ModelAdmin):
    list_display = ('id', 'title', 'created_at')


@admin.register(Employee)
class EmployeeAdmin(admin.ModelAdmin):
    list_display = ('id', 'full_name', 'category', 'position', 'branch', 'location')
    list_filter = ('category', 'branch', 'location')
    search_fields = ('full_name', 'position', 'telegram_url')


@admin.register(MarketWave)
class MarketWaveAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'starts_on')


class MarketWaveFilter(admin.SimpleListFilter):
    """Заказы, оформленные в течение выбранной волны (до начала следующей)."""
    title = "волна"
    parameter_name = "wave"

    def lookups(self, request, model_admin):
        return [(str(wave.pk), str(wave)) for wave in MarketWave.objects.all()]

    def queryset(self, request, queryset):
        wave = next((w for w in MarketWave.objects.all() if str(w.pk) == self.value()), None)
        if wave is None:
            return queryset
        queryset = queryset.filter(ordered_at__gte=market.day_start(wave.starts_on))
        following = (
            MarketWave.objects.filter(starts_on__gt=wave.starts_on).order_by('starts_on').first()
        )
        if following:
            queryset = queryset.filter(ordered_at__lt=market.day_start(following.starts_on))
        return queryset


class MarketOrderItemInline(admin.TabularInline):
    """Состав только для чтения: его меняют в админке бота."""
    model = MarketOrderItem
    fields = readonly_fields = ('product_name', 'quantity', 'price', 'total_price')
    extra = 0
    can_delete = False

    @admin.display(description="Сумма")
    def total_price(self, obj):
        return obj.total_price

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(MarketOrder)
class MarketOrderAdmin(admin.ModelAdmin):
    list_display = (
        'id', 'bot_order_id', 'student_name', 'student_crm_id', 'ordered_at',
        'total_sum', 'is_issued', 'issued_at', 'issued_by_name', 'is_cancelled',
    )
    list_filter = (MarketWaveFilter, 'is_issued', 'is_cancelled')
    search_fields = ('student_name', 'student_crm_id', '=bot_order_id')
    date_hierarchy = 'ordered_at'
    inlines = [MarketOrderItemInline]
    # Данными заказа управляет бот, вручную здесь меняется только выдача
    fields = (
        'external_id', 'bot_order_id', 'revision', 'student_crm_id', 'student_name',
        'ordered_at', 'total_sum', 'is_cancelled', 'is_issued', 'issued_at',
        'issued_by_name', 'issued_by_role', 'created_at', 'updated_at',
    )

    def get_readonly_fields(self, request, obj=None):
        if obj is not None and obj.is_cancelled:
            return self.fields
        return [name for name in self.fields if name != 'is_issued']

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        # Удалённый заказ вернулся бы при следующей правке в боте уже невыданным.
        # Заодно Django убирает и массовое действие «Удалить выбранные».
        return False

    def save_model(self, request, obj, form, change):
        # Общая логика с API: дата и автор выдачи заполняются вместе с отметкой,
        # а присланные ботом данные формой не перезаписываются
        if 'is_issued' not in form.changed_data:
            return
        with transaction.atomic():
            order = MarketOrder.objects.select_for_update().get(pk=obj.pk)
            if not order.is_cancelled:
                market.set_order_issued(order, form.cleaned_data['is_issued'], request.user)
