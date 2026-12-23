from django.db import models


def normalize_phone(raw):
    """
    Приводит номер телефона к формату хранения — только цифры.

    Один формат нужен и для синхронизации из CRM (там телефон уже чистится),
    и для ручного ввода в админке, и для логина: без нормализации номер,
    введённый как '+375 (29) 123-45-67', никогда не совпадёт с сохранённым
    '375291234567', и пользователь просто не сможет войти.

    Если цифр в значении нет, возвращает его без изменений — чтобы не затирать
    данные молча.
    """
    if not raw:
        return raw
    digits = "".join(ch for ch in str(raw) if ch.isdigit())
    return digits or raw


class Branch(models.Model):
    name = models.CharField(max_length=255, verbose_name="Название")
    branch_crm_id = models.IntegerField(unique=True, verbose_name="ID филиала в CRM")

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = "Филиал"
        verbose_name_plural = "Филиалы"
        ordering = ["name"]


class Location(models.Model):
    location_crm_id = models.IntegerField(
        unique=True, null=True, blank=True, verbose_name="ID локации в CRM"
    )
    name = models.CharField(max_length=255, verbose_name="Название локации")
    branch = models.ForeignKey(
        Branch, on_delete=models.CASCADE, verbose_name="Филиал", related_name="locations"
    )
    is_active = models.BooleanField(default=True, verbose_name="Активна")

    def __str__(self):
        return f"{self.name} ({self.branch.name})"

    class Meta:
        verbose_name = "Локация"
        verbose_name_plural = "Локации"
        ordering = ["name"]


class AuthenticatedModelMixin:
    """Миксин, имитирующий интерфейс User для нестандартных моделей аутентификации."""

    @property
    def is_authenticated(self):
        return True

    @property
    def is_anonymous(self):
        return False

    @property
    def is_active(self):
        """По умолчанию пользователь активен. TutorProfile переопределяет через поле БД."""
        return True


class TutorProfile(AuthenticatedModelMixin, models.Model):
    tutor_crm_id = models.CharField(
        max_length=100, unique=True, null=True, blank=True, verbose_name="ID преподавателя из CRM"
    )
    tutor_name = models.CharField(max_length=255, verbose_name="ФИО преподавателя")
    branch = models.ForeignKey(
        Branch, on_delete=models.PROTECT, verbose_name="Филиал", related_name="tutors"
    )
    is_senior = models.BooleanField(default=False, verbose_name="Старший тьютор")
    is_active = models.BooleanField(default=True, verbose_name="Активен")
    phone_number = models.CharField(max_length=50, unique=True, verbose_name="Уникальный телефон")
    dob = models.DateField(null=True, blank=True, verbose_name="Дата рождения")
    note = models.TextField(null=True, blank=True, verbose_name="Заметка")
    avatar_url = models.CharField(max_length=500, null=True, blank=True, verbose_name="URL аватара")

    def save(self, *args, **kwargs):
        self.phone_number = normalize_phone(self.phone_number)
        return super().save(*args, **kwargs)

    def __str__(self):
        return self.tutor_name

    class Meta:
        verbose_name = "Тьютор"
        verbose_name_plural = "Тьюторы"
        ordering = ["tutor_name"]
        indexes = [
            models.Index(fields=["branch"], name="tutor_branch_idx"),
        ]


class Manager(AuthenticatedModelMixin, models.Model):
    name = models.CharField(max_length=255, verbose_name="ФИО менеджера")
    telegram = models.CharField(max_length=255, null=True, blank=True, verbose_name="Telegram")
    location = models.ForeignKey(
        Location, on_delete=models.PROTECT, verbose_name="Локация", related_name="managers"
    )
    phone = models.CharField(max_length=50, unique=True, verbose_name="Уникальный телефон")
    is_senior = models.BooleanField(default=False, verbose_name="Старший менеджер")

    def save(self, *args, **kwargs):
        self.phone = normalize_phone(self.phone)
        return super().save(*args, **kwargs)

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = "Менеджер"
        verbose_name_plural = "Менеджеры"
        ordering = ["name"]


class Group(models.Model):
    crm_group_id = models.CharField(max_length=100, unique=True, verbose_name="ID группы из CRM")
    branch = models.ForeignKey(
        Branch, on_delete=models.PROTECT, verbose_name="Филиал", related_name="groups"
    )
    tutor = models.ForeignKey(
        TutorProfile,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name="Тьютор",
        related_name="groups",
    )
    name = models.CharField(max_length=255, verbose_name="Название группы")
    location = models.ForeignKey(
        Location,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name="Локация",
        related_name="groups",
    )

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = "Группа"
        verbose_name_plural = "Группы"
        ordering = ["name"]
        indexes = [
            models.Index(fields=["branch"], name="group_branch_idx"),
            models.Index(fields=["tutor"], name="group_tutor_idx"),
            models.Index(fields=["location"], name="group_location_idx"),
        ]


class Student(models.Model):
    student_crm_id = models.CharField(max_length=100, unique=True, verbose_name="ID ученика из CRM")
    group = models.ForeignKey(
        Group,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        verbose_name="Группа",
        related_name="students",
    )
    student_name = models.CharField(max_length=255, verbose_name="ФИО ученика")
    study_start_date = models.DateField(null=True, blank=True, verbose_name="Дата начала обучения")
    is_added = models.BooleanField(default=False, verbose_name="Резюме написано")
    branch = models.ForeignKey(
        Branch, on_delete=models.CASCADE, verbose_name="Филиал", related_name="students"
    )

    def __str__(self):
        return self.student_name

    class Meta:
        verbose_name = "Студент"
        verbose_name_plural = "Студенты"
        ordering = ["student_name"]
        indexes = [
            models.Index(fields=["branch"], name="student_branch_idx"),
            models.Index(fields=["group"], name="student_group_idx"),
        ]


class Resume(models.Model):
    student = models.ForeignKey(
        Student, on_delete=models.CASCADE, verbose_name="Студент", related_name="resumes"
    )
    content = models.TextField(verbose_name="Текст резюме")
    is_verified = models.BooleanField(default=False, verbose_name="Проверено")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Создано")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Обновлено")

    def __str__(self):
        return f"Резюме: {self.student.student_name}"

    class Meta:
        verbose_name = "Резюме"
        verbose_name_plural = "Резюме"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["student"], name="resume_student_idx"),
        ]


class ParentReview(models.Model):
    student = models.ForeignKey(
        Student, on_delete=models.CASCADE, verbose_name="Студент", related_name="parent_reviews"
    )
    content = models.TextField(verbose_name="Текст отзыва")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Создано")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Обновлено")

    def __str__(self):
        return f"Отзыв: {self.student.student_name}"

    class Meta:
        verbose_name = "Отзыв родителей"
        verbose_name_plural = "Отзывы родителей"
        ordering = ["-created_at"]


class Category(models.Model):
    name = models.CharField(max_length=255, verbose_name="Название категории")
    is_active = models.BooleanField(default=True, verbose_name="Активна")

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = "Категория"
        verbose_name_plural = "Категории"
        ordering = ["name"]


class Subcategory(models.Model):
    name = models.CharField(max_length=255, verbose_name="Название подкатегории")
    category = models.ForeignKey(
        Category, on_delete=models.CASCADE, verbose_name="Категория", related_name="subcategories"
    )
    is_active = models.BooleanField(default=True, verbose_name="Активна")

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = "Подкатегория"
        verbose_name_plural = "Подкатегории"
        ordering = ["name"]


class Module(models.Model):
    subject_crm_id = models.IntegerField(
        unique=True, null=True, blank=True, verbose_name="ID предмета в CRM"
    )
    name = models.CharField(max_length=255, verbose_name="Название модуля")
    subcategory = models.ForeignKey(
        Subcategory, on_delete=models.CASCADE, verbose_name="Подкатегория", related_name="modules"
    )
    validity_period = models.IntegerField(default=7, verbose_name="Период действия (дни)")
    is_active = models.BooleanField(default=True, verbose_name="Активен")
    is_public = models.BooleanField(
        default=False,
        verbose_name="Доступен всем",
        help_text="Если включено, модуль доступен всем тьюторам и менеджерам без выдачи доступа",
    )

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = "Модуль"
        verbose_name_plural = "Модули"
        ordering = ["name"]


class Lesson(models.Model):
    module = models.ForeignKey(
        Module, on_delete=models.CASCADE, verbose_name="Модуль", related_name="lessons"
    )
    lesson_number = models.PositiveIntegerField(default=1, verbose_name="Номер урока")
    file = models.FileField(upload_to="lessons/files/", verbose_name="Файл для просмотра (PDF)")
    archive = models.FileField(
        upload_to="lessons/archives/",
        blank=True,
        verbose_name="Архив для скачивания",
    )

    def __str__(self):
        return f"Урок №{self.lesson_number} для модуля {self.module.name}"

    class Meta:
        verbose_name = "Урок"
        verbose_name_plural = "Уроки"
        ordering = ["lesson_number"]


class TutorModule(models.Model):
    tutor = models.ForeignKey(
        TutorProfile, on_delete=models.CASCADE, verbose_name="Тьютор", related_name="tutor_modules"
    )
    module = models.ForeignKey(
        Module, on_delete=models.CASCADE, verbose_name="Модуль", related_name="tutor_modules"
    )
    expires_at = models.DateTimeField(verbose_name="Истекает")

    def __str__(self):
        return f"Доступ: {self.tutor.tutor_name} -> {self.module.name}"

    class Meta:
        verbose_name = "Доступ тьютора к модулю"
        verbose_name_plural = "Доступы тьюторов к модулям"
        # Гарантируем уникальность пары (тьютор, модуль) — нет дублей
        unique_together = [("tutor", "module")]
        indexes = [
            models.Index(fields=["tutor", "expires_at"], name="tutormodule_tutor_expires_idx"),
        ]


class News(models.Model):
    title = models.CharField(max_length=255, verbose_name="Заголовок")
    content = models.TextField(verbose_name="Контент")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Создано")

    def __str__(self):
        return self.title

    class Meta:
        verbose_name = "Новость"
        verbose_name_plural = "Новости"
        ordering = ["-created_at"]


class Employee(models.Model):
    class Category(models.TextChoices):
        MANAGEMENT = "management", "Руководство"
        MANAGERS = "managers", "Менеджеры"
        METHODOLOGY = "methodological", "Метод. и образовательный отдел"
        MARKETING = "marketing", "Отдел маркетинга"
        TECHNICAL = "technical", "Технический отдел"

    full_name = models.CharField(max_length=255, verbose_name="ФИО")
    category = models.CharField(
        max_length=50,
        choices=Category.choices,
        verbose_name="Категория",
    )
    position = models.CharField(max_length=255, verbose_name="Должность")
    branch = models.ForeignKey(
        Branch,
        on_delete=models.PROTECT,
        verbose_name="Филиал (Город)",
        related_name="employees",
    )
    location = models.ForeignKey(
        Location,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name="Локация",
        related_name="employees",
    )
    telegram_url = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        verbose_name="Ссылка на Telegram",
    )
    photo = models.FileField(
        upload_to="employees/photos/",
        blank=True,
        null=True,
        verbose_name="Фотография",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Создано")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Обновлено")

    def __str__(self):
        return f"{self.full_name} ({self.get_category_display()})"

    class Meta:
        verbose_name = "Сотрудник"
        verbose_name_plural = "Сотрудники"
        ordering = ["full_name"]


class MarketWave(models.Model):
    """
    Волна KLiKмаркета. Текущая волна — последняя, чья дата начала уже наступила;
    от неё зависит, какие выданные заказы ещё показываются (см. core/services/market.py).
    """

    name = models.CharField(max_length=255, verbose_name="Название")
    starts_on = models.DateField(verbose_name="Дата начала")

    def __str__(self):
        return f"{self.name} (с {self.starts_on})"

    class Meta:
        verbose_name = "Волна маркета"
        verbose_name_plural = "Волны маркета"
        ordering = ["-starts_on", "-id"]


class MarketOrder(models.Model):
    """
    Заказ KLiKмаркета, присланный ботом.

    С учеником связан по student_crm_id, а не внешним ключом: sync_students_remove
    и sync_groups_remove удаляют учеников, а оплаченный заказ должен остаться.
    По той же причине заказ может прийти раньше самого ученика.
    """

    external_id = models.UUIDField(unique=True, verbose_name="Постоянный ID заказа")
    bot_order_id = models.PositiveBigIntegerField(verbose_name="Номер заказа в боте")
    revision = models.PositiveBigIntegerField(verbose_name="Ревизия")
    student_crm_id = models.CharField(max_length=100, verbose_name="ID ученика из CRM")
    student_name = models.CharField(
        max_length=255, blank=True, verbose_name="ФИО ученика на момент заказа"
    )
    ordered_at = models.DateTimeField(verbose_name="Дата заказа")
    total_sum = models.PositiveBigIntegerField(default=0, verbose_name="Сумма")
    is_cancelled = models.BooleanField(default=False, verbose_name="Отменён")
    is_issued = models.BooleanField(default=False, verbose_name="Выдан")
    issued_at = models.DateTimeField(null=True, blank=True, verbose_name="Дата выдачи")
    # Имя и роль текстом, а не ссылкой: запись о выдаче должна пережить
    # удаление сотрудника.
    issued_by_name = models.CharField(max_length=255, blank=True, verbose_name="Кто выдал")
    issued_by_role = models.CharField(max_length=50, blank=True, verbose_name="Роль выдавшего")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Получен платформой")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Обновлён")

    def __str__(self):
        return f"Заказ №{self.bot_order_id}: {self.student_name or self.student_crm_id}"

    class Meta:
        verbose_name = "Заказ маркета"
        verbose_name_plural = "Заказы маркета"
        ordering = ["-ordered_at", "-id"]
        indexes = [
            models.Index(fields=["student_crm_id"], name="marketorder_student_idx"),
        ]


class MarketOrderItem(models.Model):
    order = models.ForeignKey(
        MarketOrder, on_delete=models.CASCADE, verbose_name="Заказ", related_name="items"
    )
    product_name = models.CharField(max_length=255, verbose_name="Товар")
    quantity = models.PositiveIntegerField(verbose_name="Количество")
    price = models.PositiveIntegerField(verbose_name="Цена на момент заказа")

    @property
    def total_price(self):
        return self.quantity * self.price

    def __str__(self):
        return f"{self.product_name} × {self.quantity}"

    class Meta:
        verbose_name = "Товар в заказе"
        verbose_name_plural = "Товары в заказе"
        ordering = ["id"]


class MarketComment(models.Model):
    """
    Комментарий сотрудника к заказам ученика — один на ребёнка.
    Связь по student_crm_id — по той же причине, что и у MarketOrder.
    """

    student_crm_id = models.CharField(
        max_length=100, unique=True, verbose_name="ID ученика из CRM"
    )
    text = models.TextField(blank=True, verbose_name="Текст комментария")
    author_name = models.CharField(max_length=255, blank=True, verbose_name="Автор")
    author_role = models.CharField(max_length=50, blank=True, verbose_name="Роль автора")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Обновлено")

    def __str__(self):
        return f"Комментарий к заказам: {self.student_crm_id}"

    class Meta:
        verbose_name = "Комментарий к заказам"
        verbose_name_plural = "Комментарии к заказам"
        ordering = ["-updated_at"]
