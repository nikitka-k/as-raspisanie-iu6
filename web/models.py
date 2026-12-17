from datetime import time

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q

from scheduler import model as core

DAYS = ("Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье")
DAY_CHOICES = tuple(enumerate(DAYS))
PREF_NAMES = dict(zip(core.PREF_KINDS, (
    "Желательные пары", "Нежелательные пары", "Свободный день",
    "Лимит занятий в день", "Без окон", "Аудитория или корпус",
)))
HARD_KINDS = (core.PREF_PREFERRED, core.PREF_AVOID, core.PREF_FREE_DAY, core.PREF_MAX_PER_DAY)
PRIORITIES = ((1, "Низкий"), (2, "Средний"), (3, "Высокий"))


class StudyGroup(models.Model):
    code = models.CharField("Код", max_length=40, unique=True)
    course = models.PositiveSmallIntegerField("Курс", validators=[MinValueValidator(1), MaxValueValidator(8)])
    size = models.PositiveIntegerField("Численность", validators=[MinValueValidator(1)])
    period_start = models.DateField("Начало периода", null=True, blank=True)
    period_end = models.DateField("Конец периода", null=True, blank=True)

    class Meta:
        ordering = ["code"]
        verbose_name = "учебная группа"
        verbose_name_plural = "учебные группы"
        constraints = [models.CheckConstraint(
            condition=(Q(period_start__isnull=True, period_end__isnull=True)
                       | Q(period_start__isnull=False, period_end__isnull=False,
                           period_end__gte=models.F("period_start"))),
            name="group_period_order",
        )]

    def clean(self):
        if bool(self.period_start) != bool(self.period_end):
            raise ValidationError("Укажите обе даты периода занятий.")
        if self.period_start and self.period_end and self.period_start > self.period_end:
            raise ValidationError("Окончание периода должно быть после начала или совпадать с ним.")

    def __str__(self):
        return self.code


class CourseMilitaryDay(models.Model):
    course = models.PositiveSmallIntegerField(
        "Курс", unique=True, validators=[MinValueValidator(1), MaxValueValidator(8)],
    )
    day = models.PositiveSmallIntegerField("День недели", choices=DAY_CHOICES)

    class Meta:
        ordering = ["course"]
        verbose_name = "день военной подготовки"
        verbose_name_plural = "дни военной подготовки"

    def __str__(self):
        return f"{self.course}-й курс, {self.get_day_display()}"


class GroupUnavailability(models.Model):
    group = models.ForeignKey(StudyGroup, on_delete=models.CASCADE, verbose_name="Группа")
    day = models.PositiveSmallIntegerField("День недели", choices=DAY_CHOICES, null=True, blank=True,
                                          help_text="Пустое поле блокирует всю выбранную неделю.")
    weeks = models.CharField("Недели", choices=core.WEEK_RU.items(), max_length=5, default=core.EVERY)
    reason = models.CharField("Причина", max_length=160)

    class Meta:
        verbose_name = "занятость группы"
        verbose_name_plural = "занятость групп"


def validate_equipment(value):
    if not isinstance(value, dict) or any(
        not isinstance(item, str) or not item.strip() or type(count) is not int or count < 1
        for item, count in value.items()
    ):
        raise ValidationError("Укажите названия оборудования и положительное количество в формате JSON.")


class Account(AbstractUser):
    class Role(models.TextChoices):
        ADMIN = "admin", "Администратор"
        TEACHER = "teacher", "Преподаватель"
        STUDENT = "student", "Студент"

    role = models.CharField("Роль", choices=Role.choices, default=Role.STUDENT, max_length=10)
    display_name = models.CharField("ФИО", max_length=160, blank=True)
    department = models.CharField("Кафедра", max_length=150, blank=True)
    study_group = models.ForeignKey(StudyGroup, on_delete=models.PROTECT, null=True, blank=True, verbose_name="Группа")
    coordination_pending = models.BooleanField("Требуется внешнее согласование", default=False)
    building_changes = models.PositiveSmallIntegerField(
        "Допустимых переходов за день", default=1, validators=[MaxValueValidator(7)],
    )

    class Meta:
        verbose_name = "учётная запись"
        verbose_name_plural = "учётные записи"

    @property
    def access_role(self):
        return self.Role.ADMIN if self.is_superuser else self.role

    def clean(self):
        super().clean()
        if self.role == self.Role.TEACHER and not self.display_name.strip():
            raise ValidationError({"display_name": "Укажите ФИО преподавателя."})
        if self.role == self.Role.STUDENT and not self.study_group and not self.is_superuser:
            raise ValidationError({"study_group": "Укажите учебную группу студента."})

    def __str__(self):
        return self.display_name or self.username


class Subject(models.Model):
    code = models.CharField("Код", max_length=40, unique=True)
    name = models.CharField("Название", max_length=180)
    stream_lecture_building = models.CharField(
        "Корпус для поточных лекций", max_length=80, blank=True,
        help_text="Обязателен для лекций с двумя и более группами. Укажите название из справочника аудиторий.",
    )
    department = models.CharField("Код кафедры", max_length=30, blank=True)
    university_wide = models.BooleanField("Общеуниверситетская дисциплина", default=False)
    physical_education = models.BooleanField("Физическое воспитание", default=False)

    class Meta:
        ordering = ["code"]
        verbose_name = "дисциплина"
        verbose_name_plural = "дисциплины"

    def __str__(self):
        return f"{self.code} · {self.name}"


class Classroom(models.Model):
    number = models.CharField("Номер", max_length=40)
    building = models.CharField("Корпус", max_length=80)
    capacity = models.PositiveIntegerField("Вместимость")
    schedulable = models.BooleanField("Использовать в расписании", default=True)
    department = models.CharField("Подразделение", max_length=200, blank=True)
    inventory_use = models.CharField("Назначение по реестру", max_length=120, blank=True)
    uses = models.JSONField("Допустимые типы занятий", default=list, blank=True,
                           help_text="Пустой список использует основной тип аудитории.")
    equipment = models.JSONField("Оборудование и количество", default=dict, blank=True,
                                validators=[validate_equipment])
    type = models.CharField("Тип", max_length=12, choices=core.ROOM_RU.items())
    sections = models.JSONField(
        "Секции объединённой аудитории", default=list, blank=True,
        help_text="Укажите номера секций этого корпуса списком JSON. Для отдельной аудитории оставьте список пустым.",
    )

    class Meta:
        ordering = ["building", "number"]
        verbose_name = "аудитория"
        verbose_name_plural = "аудитории"
        constraints = [models.UniqueConstraint(fields=["number", "building"], name="unique_room_location")]

    def __str__(self):
        return f"{self.number} · {self.building}"


    def clean(self):
        if self.schedulable and self.capacity == 0:
            raise ValidationError({"capacity": "Для построения нужна положительная вместимость."})
        if not isinstance(self.uses, list) or any(
            not isinstance(kind, str) or kind not in core.ROOM_RU for kind in self.uses
        ):
            raise ValidationError({"uses": "Выберите допустимые коды типов аудиторий."})
        if not isinstance(self.sections, list) or any(
            not isinstance(number, str) or not number or number != number.strip() or len(number) > 40
            for number in self.sections
        ) or len(self.sections) != len(set(self.sections)):
            raise ValidationError({"sections": "Укажите номера секций без повторов и лишних пробелов."})


class TimeSlot(models.Model):
    day = models.PositiveSmallIntegerField("День", choices=DAY_CHOICES)
    pair_number = models.PositiveSmallIntegerField("Пара", validators=[MinValueValidator(1), MaxValueValidator(8)])
    start = models.TimeField("Начало")
    end = models.TimeField("Конец")

    class Meta:
        ordering = ["day", "pair_number"]
        verbose_name = "пара сетки времени"
        verbose_name_plural = "сетка времени"
        constraints = [
            models.UniqueConstraint(fields=["day", "pair_number"], name="unique_day_and_pair"),
            models.CheckConstraint(condition=Q(start__lt=models.F("end")), name="slot_start_before_end"),
        ]

    def clean(self):
        # При full_clean() сюда могут попасть значения полей, которые уже не прошли преобразование.
        if not (isinstance(self.start, time) and isinstance(self.end, time)
                and isinstance(self.day, int) and isinstance(self.pair_number, int)):
            return
        if self.start >= self.end:
            raise ValidationError("Время окончания должно быть позже времени начала.")
        if settings.SCHEDULE_CLASS_END and self.end > settings.SCHEDULE_CLASS_END:
            raise ValidationError(f"Учебная пара должна заканчиваться до {settings.SCHEDULE_CLASS_END:%H:%M} включительно.")
        rows = TimeSlot.objects.filter(day=self.day).exclude(pk=self.pk)
        if (rows.filter(pair_number__lt=self.pair_number, end__gt=self.start).exists()
                or rows.filter(pair_number__gt=self.pair_number, start__lt=self.end).exists()):
            raise ValidationError("Пары одного дня должны идти по номеру и без пересечений.")
        if self.pk and TimeSlot.objects.filter(pk=self.pk, preferences__isnull=False).exclude(
            day=self.day, pair_number=self.pair_number,
        ).exists():
            raise ValidationError("На эту пару есть пожелания. Создайте отдельную пару.")

    def __str__(self):
        return f"{self.get_day_display()}, {self.pair_number}-я пара ({self.start:%H:%M}–{self.end:%H:%M})"

    @classmethod
    def teaching_slots(cls):
        slots = cls.objects.all()
        if settings.SCHEDULE_CLASS_END:
            slots = slots.filter(end__lte=settings.SCHEDULE_CLASS_END)
        return slots


class PendingItem(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "На рассмотрении"
        APPROVED = "approved", "Утверждено"
        REJECTED = "rejected", "Отклонено"

    teacher = models.ForeignKey(Account, on_delete=models.PROTECT)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    review_comment = models.TextField("Комментарий администратора", blank=True, max_length=1000)

    class Meta:
        abstract = True
        ordering = ["-pk"]


class Load(PendingItem):
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT, verbose_name="Дисциплина", null=True, blank=True)
    proposed_code = models.CharField("Код новой дисциплины", max_length=40, blank=True)
    proposed_name = models.CharField("Название новой дисциплины", max_length=180, blank=True)
    groups = models.ManyToManyField(StudyGroup, through="LoadGroup", verbose_name="Учебные группы")
    kind = models.CharField("Вид занятия", choices=core.KIND_RU.items(), max_length=10)
    weeks = models.CharField("Недели", choices=core.WEEK_RU.items(), max_length=5, default=core.EVERY)
    room_type = models.CharField("Тип аудитории", choices=core.ROOM_RU.items(), max_length=12)
    per_week = models.PositiveSmallIntegerField("Занятий в неделю", validators=[MinValueValidator(1), MaxValueValidator(56)])
    signature = models.CharField(max_length=64, unique=True)
    academic_hours = models.PositiveSmallIntegerField(
        "Академических часов", null=True, blank=True, validators=[MinValueValidator(1)],
    )
    equipment = models.JSONField("Требуемое оборудование", default=dict, blank=True,
                                validators=[validate_equipment])
    equipment_wishes = models.JSONField("Пожелания по оборудованию", default=dict, blank=True,
                                       validators=[validate_equipment])
    co_teachers = models.ManyToManyField(Account, related_name="joint_loads", verbose_name="Совместно ведут",
                                         blank=True, limit_choices_to={"role": Account.Role.TEACHER})
    period_start = models.DateField("Начало занятий по заявке", null=True, blank=True)
    period_end = models.DateField("Окончание занятий по заявке", null=True, blank=True)

    def clean(self):
        if self.period_start and self.period_end and self.period_start > self.period_end:
            raise ValidationError({"period_end": "Окончание должно быть не раньше начала."})

    def __str__(self):
        return f"{self.subject or self.proposed_name} · {self.get_kind_display()} · {self.per_week}"


class LoadGroup(models.Model):
    load = models.ForeignKey(Load, on_delete=models.CASCADE)
    group = models.ForeignKey(StudyGroup, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["load", "group"], name="unique_load_group")]


class Wish(PendingItem):
    kind = models.CharField("Вид пожелания", max_length=15, choices=PREF_NAMES.items())
    priority = models.PositiveSmallIntegerField("Приоритет", choices=PRIORITIES, default=2)
    comment = models.TextField("Комментарий", blank=True, max_length=1000)
    mandatory = models.BooleanField("Запросить обязательность", default=False)
    hard = models.BooleanField(default=False)
    slots = models.ManyToManyField(TimeSlot, through="WishSlot", blank=True, related_name="preferences", verbose_name="Пары")
    day = models.PositiveSmallIntegerField("Свободный день", choices=DAY_CHOICES, null=True, blank=True)
    max_per_day = models.PositiveSmallIntegerField("Занятий в день", validators=[MinValueValidator(1), MaxValueValidator(8)], null=True, blank=True)
    room = models.ForeignKey(Classroom, on_delete=models.PROTECT, null=True, blank=True, verbose_name="Аудитория")
    building = models.CharField("Корпус", max_length=80, blank=True)

    def __str__(self):
        return f"{self.get_kind_display()} · {self.get_priority_display()}"


class WishSlot(models.Model):
    wish = models.ForeignKey(Wish, on_delete=models.CASCADE)
    slot = models.ForeignKey(TimeSlot, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["wish", "slot"], name="unique_wish_slot")]


class Version(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    author = models.ForeignKey(Account, on_delete=models.PROTECT)
    source = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT)
    snapshot = models.JSONField()
    placement = models.JSONField()
    weights = models.JSONField(default=dict)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-pk"]


class Publication(models.Model):
    version = models.ForeignKey(Version, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(pk=1), name="one_publication_pointer")]


class Job(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued", "В очереди"
        RUNNING = "running", "Выполняется"
        DONE = "done", "Завершено"
        FAILED = "failed", "Допустимое расписание не получено"
        STOPPED = "stopped", "Остановлено"

    created_at = models.DateTimeField(auto_now_add=True)
    author = models.ForeignKey(Account, on_delete=models.PROTECT)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    snapshot = models.JSONField()
    options = models.JSONField()
    source = models.ForeignKey(Version, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    version = models.ForeignKey(Version, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    stop_requested = models.BooleanField(default=False)
    result = models.JSONField(default=dict)

    class Meta:
        ordering = ["-pk"]


class Audit(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    actor = models.ForeignKey(Account, on_delete=models.PROTECT)
    action = models.CharField(max_length=120)
    details = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-pk"]
