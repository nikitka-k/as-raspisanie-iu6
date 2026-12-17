import math

from django import forms
from django.conf import settings

from scheduler import model as core
from scheduler.constraints import default_soft

from .models import HARD_KINDS, Load, Subject, TimeSlot, Wish


class LoadForm(forms.ModelForm):
    class Meta:
        model = Load
        fields = ("subject", "proposed_code", "proposed_name", "kind", "groups",
                  "per_week", "weeks", "room_type", "academic_hours", "equipment", "period_start", "period_end")
        widgets = {"groups": forms.CheckboxSelectMultiple}

    def clean(self):
        data = super().clean()
        subject, code, name = (data.get(k) for k in ("subject", "proposed_code", "proposed_name"))
        if subject and (code or name):
            raise forms.ValidationError("Выберите дисциплину или заполните поля новой дисциплины.")
        if not subject and not (code and name):
            raise forms.ValidationError("Для новой дисциплины укажите код и название.")
        if code and Subject.objects.filter(code=code).exists():
            self.add_error("proposed_code", "Такой код уже есть. Выберите дисциплину из списка.")
        return data


class WishForm(forms.ModelForm):
    slots = forms.ModelMultipleChoiceField(queryset=TimeSlot.objects.none(), required=False, label="Пары")

    class Meta:
        model = Wish
        fields = ("kind", "slots", "day", "max_per_day", "room", "building", "priority", "mandatory", "comment")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["slots"].queryset = TimeSlot.teaching_slots()

    def clean(self):
        data = super().clean()
        kind = data.get("kind")
        if kind in (core.PREF_PREFERRED, core.PREF_AVOID) and not data.get("slots"):
            self.add_error("slots", "Выберите хотя бы одну пару в сетке.")
        if kind == core.PREF_FREE_DAY and not TimeSlot.teaching_slots().filter(day=data.get("day")).exists():
            self.add_error("day", "Выберите учебный день.")
        if kind == core.PREF_MAX_PER_DAY:
            maximum = TimeSlot.teaching_slots().order_by("-pair_number").values_list("pair_number", flat=True).first() or 0
            if not 1 <= (data.get("max_per_day") or 0) <= maximum:
                self.add_error("max_per_day", "Укажите лимит в пределах действующей сетки.")
        if kind == core.PREF_ROOM and not (data.get("room") or data.get("building")):
            self.add_error("room", "Выберите аудиторию или укажите корпус.")
        if data.get("mandatory") and (data.get("priority") != 3 or kind not in HARD_KINDS):
            self.add_error("mandatory", "Для обязательного пожелания выберите высокий приоритет и ограничение времени.")
        return data


class ReviewForm(forms.Form):
    decision = forms.ChoiceField(label="Решение", choices=[
        ("approve", "Утвердить"), ("reject", "Отклонить"), ("hard", "Сделать обязательным"),
    ])
    comment = forms.CharField(required=False, max_length=1000, label="Комментарий", widget=forms.Textarea(attrs={"rows": 3}))

    def clean(self):
        data = super().clean()
        if data.get("decision") == "reject" and not data.get("comment"):
            self.add_error("comment", "Укажите причину отклонения.")
        return data


class BuildForm(forms.Form):
    time_limit = forms.IntegerField(label="Лимит, с", min_value=1, max_value=600, initial=20)
    iterations = forms.IntegerField(label="Лимит итераций", min_value=0, max_value=2_000_000, required=False)
    seed = forms.IntegerField(label="Начальное значение генератора", min_value=0, max_value=2**31 - 1, initial=1)
    max_group_per_day = forms.IntegerField(label="Пар группы в день", min_value=1, max_value=8, initial=6)
    exclude_labs = forms.BooleanField(label="Лабораторные работы проводят отдельно", required=False,
                                      help_text="В расписание войдут лекции и практические занятия.")
    ignore_teacher_wishes = forms.BooleanField(label="Не учитывать пожелания преподавателей", required=False)
    allow_preferred_slot_exceptions = forms.BooleanField(
        label="Допускать отклонение от предпочтительных часов", required=False,
        help_text="Приоритет — разместить утверждённую нагрузку. Отклонения будут перечислены в результате.",
    )
    allow_single_group_pair = forms.BooleanField(label="Разрешить одиночную пару у группы", required=False,
                                                 help_text="Программа старается собрать по две и более пары в день.")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial = {**getattr(settings, "SCHEDULE_BUILD_INITIAL", {}), **self.initial}
        if not settings.SCHEDULE_ACADEMIC_SEMESTER:
            self.fields.pop("allow_single_group_pair")
            self.fields.pop("allow_preferred_slot_exceptions")
        for rule in default_soft():
            self.fields[rule.code] = forms.FloatField(
                label=f"{rule.code} · {rule.name}", min_value=0, max_value=10000, initial=rule.weight,
                required=rule.code not in ("МО-11", "МО-12", "МО-13"),
            )

    def clean(self):
        data = super().clean()
        for rule in default_soft():
            if rule.code in data and data[rule.code] is None:
                data[rule.code] = rule.weight
            if rule.code in data and not math.isfinite(data[rule.code]):
                self.add_error(rule.code, "Введите конечное число.")
        return data


class CalendarForm(forms.Form):
    start = forms.DateField(label="Первый день", input_formats=["%Y-%m-%d"], widget=forms.DateInput(attrs={"type": "date"}))
    end = forms.DateField(label="Последний день", input_formats=["%Y-%m-%d"], widget=forms.DateInput(attrs={"type": "date"}))
    anchor = forms.DateField(label="Понедельник любой чётной недели", input_formats=["%Y-%m-%d"],
                             widget=forms.DateInput(attrs={"type": "date"}))

    def clean(self):
        data = super().clean()
        start, end, anchor = (data.get(key) for key in ("start", "end", "anchor"))
        if start and end and (not 0 <= (end - start).days <= 365 or end.year > 2200 or start.year < 1900):
            self.add_error("end", "Укажите период до 366 дней в пределах 1900–2200 годов.")
        if anchor and anchor.weekday() != 0:
            self.add_error("anchor", "Выберите понедельник.")
        return data
