# -*- coding: utf-8 -*-
"""Модель предметной области «АС Расписание».

Модуль не зависит от Django: ядро построения расписания можно запускать и
тестировать отдельно, а веб-часть только поставляет ему данные.

Соглашения
----------
* Слот – сквозной номер пары в неделе: slot = day * pairs + pair
  (день и пара нумеруются с нуля).
* Недели: каждое занятие имеет маску недель (бит 0 – чётная, бит 1 – нечётная).
  Два занятия конфликтуют, только если их маски пересекаются, поэтому
  занятие «по чётным» и занятие «по нечётным» могут стоять в один слот.
* Расписание (placement) – словарь {lesson_id: (slot, room_id)}.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

# --------------------------------------------------------------------------
# Справочные константы
# --------------------------------------------------------------------------
EVERY, EVEN, ODD = "every", "even", "odd"
WEEK_MASK = {EVEN: 0b01, ODD: 0b10, EVERY: 0b11}
WEEK_RU = {EVERY: "каждая неделя", EVEN: "чётная неделя", ODD: "нечётная неделя"}

LECTURE, PRACTICE, LAB = "lecture", "practice", "lab"
KIND_RU = {LECTURE: "лекция", PRACTICE: "практика", LAB: "лаб. работа"}

ROOM_LECTURE, ROOM_REGULAR, ROOM_COMPUTER, ROOM_LAB = (
    "lecture", "regular", "computer", "lab")
ROOM_RU = {ROOM_LECTURE: "лекционная", ROOM_REGULAR: "обычная",
           ROOM_COMPUTER: "компьютерный класс", ROOM_LAB: "лаборатория"}

# Виды пожеланий (таблица 5 ТЗ)
PREF_PREFERRED = "preferred"      # МО-1 желательные пары
PREF_AVOID = "avoid"              # МО-2 нежелательные пары
PREF_FREE_DAY = "free_day"        # МО-3 свободный день
PREF_MAX_PER_DAY = "max_per_day"  # МО-4 не более N занятий в день
PREF_NO_GAPS = "no_gaps"          # МО-5 без «окон»
PREF_ROOM = "room"                # МО-6 аудитория / корпус
PREF_KINDS = (PREF_PREFERRED, PREF_AVOID, PREF_FREE_DAY, PREF_MAX_PER_DAY,
              PREF_NO_GAPS, PREF_ROOM)

# Приоритет пожелания (1 – низкий, 2 – средний, 3 – высокий) -> штрафные единицы
PRIORITY_UNITS = {1: 1.0, 2: 2.0, 3: 3.0}


# --------------------------------------------------------------------------
# Справочники
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Group:
    id: int
    code: str
    size: int
    course: int = 1
    period_start: str = ""
    period_end: str = ""
    military_day: Optional[int] = None
    unavailable: Tuple[Tuple[Optional[int], str], ...] = ()

    @property
    def is_masters(self) -> bool:
        code = self.code.strip().upper()
        return len(code) > 1 and code[-1] in ("М", "M") and code[-2].isdigit()


@dataclass(frozen=True)
class Teacher:
    id: int
    name: str
    department: str = ""
    coordination_pending: bool = False
    building_changes: int = 1


@dataclass(frozen=True)
class Discipline:
    id: int
    name: str
    code: str = ""
    stream_lecture_building: str = ""
    department: str = ""
    university_wide: bool = False
    physical_education: bool = False


@dataclass(frozen=True)
class Room:
    id: int
    name: str
    building: str
    capacity: int
    type: str = ROOM_REGULAR
    uses: Tuple[str, ...] = ()
    equipment: Dict[str, int] = field(default_factory=dict)
    department: str = ""
    sections: Tuple[str, ...] = ()

    @property
    def occupied_sections(self) -> Tuple[Tuple[str, str], ...]:
        return tuple((self.building, number) for number in self.sections or (self.name,))


@dataclass(frozen=True)
class TimeGrid:
    """Сетка учебного времени: дни недели и число пар в день."""
    days: Tuple[str, ...] = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб")
    pairs: int = 6
    times: Tuple[Tuple[str, str], ...] = (
        ("08:30", "10:05"), ("10:15", "11:50"), ("12:00", "13:35"),
        ("13:50", "15:25"), ("15:40", "17:15"), ("17:25", "19:00"),
        ("19:10", "20:45"), ("20:55", "22:30"))

    slot_times: Optional[Dict[int, Tuple[str, str]]] = None
    weekdays: Tuple[int, ...] = ()

    def weekday(self, day: int) -> int:
        return self.weekdays[day] if self.weekdays else day

    def contains(self, slot: int) -> bool:
        return 0 <= slot < self.n_slots and (self.slot_times is None or slot in self.slot_times)

    def time_at(self, slot: int) -> Tuple[str, str]:
        if self.slot_times is not None:
            return self.slot_times[slot]
        return self.times[self.split(slot)[1]]

    @property
    def n_days(self) -> int:
        return len(self.days)

    @property
    def n_slots(self) -> int:
        return len(self.days) * self.pairs

    def slot(self, day: int, pair: int) -> int:
        return day * self.pairs + pair

    def split(self, slot: int) -> Tuple[int, int]:
        return divmod(slot, self.pairs)

    def label(self, slot: int) -> str:
        d, p = self.split(slot)
        return f"{self.days[d]}, {p + 1}-я пара"


# --------------------------------------------------------------------------
# Нагрузка, пожелания
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class LoadRequest:
    """Заявка на нагрузку (ФТ-4). Раскрывается в per_week занятий."""
    id: int
    teacher_id: int
    discipline_id: int
    kind: str
    group_ids: Tuple[int, ...]
    per_week: int = 1
    weeks: str = EVERY
    room_type: str = ROOM_REGULAR
    # закреплённые занятия (ЖО-10): пары (slot, room_id) для первых занятий заявки
    pinned: Tuple[Tuple[int, int], ...] = ()
    academic_hours: Optional[int] = None
    equipment: Dict[str, int] = field(default_factory=dict)
    co_teacher_ids: Tuple[int, ...] = ()
    period_start: str = ""
    period_end: str = ""
    equipment_wishes: Dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Lesson:
    """Одно занятие в неделю (единица размещения)."""
    id: int
    request_id: int
    discipline_id: int
    kind: str
    teacher_id: int
    group_ids: Tuple[int, ...]
    weeks: str
    room_type: str
    size: int                       # суммарная численность присутствующих групп
    pinned: Optional[Tuple[int, int]] = None
    co_teacher_ids: Tuple[int, ...] = ()

    @property
    def teacher_ids(self) -> Tuple[int, ...]:
        return (self.teacher_id, *self.co_teacher_ids)

    @property
    def mask(self) -> int:
        return WEEK_MASK[self.weeks]


@dataclass
class Preference:
    """Пожелание преподавателя (ФТ-5, ФТ-6).

    params по видам:
      preferred / avoid : {"slots": [(day, pair), ...]}
      free_day          : {"day": day}
      max_per_day       : {"n": N}
      no_gaps           : {}
      room              : {"rooms": [room_id, ...], "buildings": ["Б", ...]}
    """
    id: int
    teacher_id: int
    kind: str
    params: dict = field(default_factory=dict)
    priority: int = 2
    mandatory: bool = False   # преподаватель просит считать обязательным
    approved: bool = False    # администратор утвердил обязательность (ФТ-6)
    comment: str = ""
    flexible_time: bool = False  # допустимое отклонение от предпочтительных часов в этом построении

    @property
    def is_hard(self) -> bool:
        """Действует как жёсткое ограничение ЖО-7 (п. 4.1.5 ТЗ)."""
        return (self.mandatory and self.approved and not (self.kind == PREF_PREFERRED and self.flexible_time) and
                self.kind in (PREF_PREFERRED, PREF_AVOID, PREF_FREE_DAY,
                              PREF_MAX_PER_DAY))


# --------------------------------------------------------------------------
# Задача
# --------------------------------------------------------------------------
class Problem:
    """Полная постановка задачи: справочники + утверждённая нагрузка."""

    def __init__(self, grid: TimeGrid, groups: Iterable[Group],
                 teachers: Iterable[Teacher], rooms: Iterable[Room],
                 disciplines: Iterable[Discipline],
                 requests: Iterable[LoadRequest],
                 preferences: Iterable[Preference] = (),
                 max_group_per_day: int = 6, academic_semester: Optional[int] = None,
                 term_start: str = "", *, exclude_labs: bool = False, ignore_teacher_wishes: bool = False,
                 allow_single_group_pair: bool = False):
        self.grid = grid
        self.academic_semester = academic_semester
        self.term_start = term_start
        self.exclude_labs = exclude_labs
        self.ignore_teacher_wishes = ignore_teacher_wishes
        self.allow_single_group_pair = allow_single_group_pair
        def unique(items):
            index = {}
            for item in items:
                if type(item.id) is not int or item.id < 1 or item.id in index:
                    raise ValueError(f"Недопустимый или повторный идентификатор: {item.id}")
                index[item.id] = item
            return index

        self.groups = unique(groups)
        self.teachers = unique(teachers)
        self.rooms = unique(rooms)
        self.disciplines = unique(disciplines)
        self.requests = unique(requests)
        self.preferences: List[Preference] = [] if ignore_teacher_wishes else list(preferences)
        unique(self.preferences)
        self.max_group_per_day = max_group_per_day

        self._check_integrity()
        self._expand_lessons()
        self._index_preferences()

    # -- проверка исходных данных (п. 4.2.1: ссылочная целостность) --------
    def _check_integrity(self) -> None:
        errors: List[str] = []
        if (type(self.grid.pairs) is not int or not 1 <= self.grid.pairs <= 8
                or not 1 <= self.grid.n_days <= 7 or len(set(self.grid.days)) != self.grid.n_days
                or (self.grid.slot_times is None and self.grid.pairs > len(self.grid.times))):
            raise ValueError("Сетка должна содержать 1–7 различных дней и 1–8 пар.")
        if type(self.max_group_per_day) is not int or not 1 <= self.max_group_per_day <= 8:
            errors.append("лимит занятий группы должен быть от 1 до 8")
        if len({g.code for g in self.groups.values()}) != len(self.groups):
            errors.append("коды групп должны быть уникальными")
        if any(not g.code.strip() or type(g.size) is not int or g.size < 1
               for g in self.groups.values()):
            errors.append("укажите код и положительную численность каждой группы")
        for g in self.groups.values():
            if g.military_day is not None and (
                type(g.military_day) is not int or not 0 <= g.military_day < self.grid.n_days
            ):
                errors.append(f"группа {g.code}: день военной подготовки вне сетки")
        if any(type(r.capacity) is not int or r.capacity < 1 or r.type not in ROOM_RU
               for r in self.rooms.values()):
            errors.append("укажите допустимый тип и положительную вместимость аудитории")
        for r in self.requests.values():
            if r.teacher_id not in self.teachers:
                errors.append(f"заявка {r.id}: неизвестный преподаватель {r.teacher_id}")
            if (r.teacher_id in r.co_teacher_ids or len(set(r.co_teacher_ids)) != len(r.co_teacher_ids)
                    or any(t not in self.teachers for t in r.co_teacher_ids)):
                errors.append(f"заявка {r.id}: проверьте список совместно ведущих преподавателей")
            if r.discipline_id not in self.disciplines:
                errors.append(f"заявка {r.id}: неизвестная дисциплина {r.discipline_id}")
            if not r.group_ids:
                errors.append(f"заявка {r.id}: не указаны группы")
            for g in r.group_ids:
                if g not in self.groups:
                    errors.append(f"заявка {r.id}: неизвестная группа {g}")
            if len(set(r.group_ids)) != len(r.group_ids):
                errors.append(f"заявка {r.id}: группы не должны повторяться")
            if type(r.per_week) is not int or not 1 <= r.per_week <= 56:
                errors.append(f"заявка {r.id}: число занятий в неделю должно быть от 1 до 56")
            if r.room_type not in ROOM_RU:
                errors.append(f"заявка {r.id}: неизвестный тип аудитории")
            if r.weeks not in WEEK_MASK:
                errors.append(f"заявка {r.id}: неизвестный тип недели «{r.weeks}»")
            if r.kind not in KIND_RU:
                errors.append(f"заявка {r.id}: неизвестный вид занятия «{r.kind}»")
            if type(r.per_week) is int and len(r.pinned) > r.per_week:
                errors.append(f"заявка {r.id}: закреплённых занятий больше, чем занятий в неделю")
            for pin in r.pinned:
                if pin is not None and (not isinstance(pin, (list, tuple)) or len(pin) != 2
                        or type(pin[0]) is not int or not self.grid.contains(pin[0])
                        or pin[1] not in self.rooms):
                    errors.append(f"заявка {r.id}: закреплённая пара или аудитория отсутствует")
        for p in self.preferences:
            if p.teacher_id not in self.teachers:
                errors.append(f"пожелание {p.id}: неизвестный преподаватель {p.teacher_id}")
            if p.kind not in PREF_KINDS:
                errors.append(f"пожелание {p.id}: неизвестный вид «{p.kind}»")
            if type(p.priority) is not int or p.priority not in PRIORITY_UNITS:
                errors.append(f"пожелание {p.id}: приоритет должен быть 1, 2 или 3")
            if not isinstance(p.params, dict):
                errors.append(f"пожелание {p.id}: неверный формат параметров")
                continue
            if p.kind in (PREF_PREFERRED, PREF_AVOID):
                slots = p.params.get("slots")
                allow_empty = p.kind == PREF_PREFERRED and p.flexible_time
                if not isinstance(slots, (list, tuple)) or (not slots and not allow_empty) or any(
                    not isinstance(x, (list, tuple)) or len(x) != 2
                    or any(type(v) is not int for v in x)
                    or not (0 <= x[0] < self.grid.n_days and 0 <= x[1] < self.grid.pairs)
                    or not self.grid.contains(self.grid.slot(*x)) for x in slots
                ):
                    errors.append(f"пожелание {p.id}: выберите пары из сетки")
            if p.kind == PREF_FREE_DAY:
                day = p.params.get("day")
                if type(day) is not int or not 0 <= day < self.grid.n_days:
                    errors.append(f"пожелание {p.id}: выберите день из сетки")
            if p.kind == PREF_MAX_PER_DAY:
                n = p.params.get("n")
                if type(n) is not int or not 1 <= n <= self.grid.pairs:
                    errors.append(f"пожелание {p.id}: укажите положительный лимит в пределах сетки")
            if p.kind == PREF_ROOM:
                rooms, buildings = p.params.get("rooms", []), p.params.get("buildings", [])
                if (not isinstance(rooms, (list, tuple)) or not isinstance(buildings, (list, tuple))
                        or not (rooms or buildings)
                        or any(type(r) is not int or r not in self.rooms for r in rooms)
                        or any(not isinstance(b, str) or not b.strip() for b in buildings)):
                    errors.append(f"пожелание {p.id}: выберите аудиторию или корпус")
        if errors:
            raise ValueError("Ошибки в исходных данных:\n  " + "\n  ".join(errors))

    # -- раскрытие заявок в занятия ----------------------------------------
    def _expand_lessons(self) -> None:
        self.lessons: Dict[int, Lesson] = {}
        self.by_teacher: Dict[int, List[int]] = defaultdict(list)
        self.by_group: Dict[int, List[int]] = defaultdict(list)
        self.by_dg: Dict[Tuple[int, int], List[int]] = defaultdict(list)
        lid = 0
        for r in self.requests.values():
            size = sum(self.groups[g].size for g in r.group_ids)
            for i in range(r.per_week):
                lid += 1
                pinned = r.pinned[i] if i < len(r.pinned) else None
                les = Lesson(lid, r.id, r.discipline_id, r.kind, r.teacher_id,
                             tuple(r.group_ids), r.weeks, r.room_type, size, pinned, r.co_teacher_ids)
                self.lessons[lid] = les
                for teacher in les.teacher_ids:
                    self.by_teacher[teacher].append(lid)
                for g in r.group_ids:
                    self.by_group[g].append(lid)
                    self.by_dg[(r.discipline_id, g)].append(lid)
        # (дисциплина, группа), где есть и лекция, и не-лекция (для МО-9)
        self.dg_with_lecture = {
            key for key, ids in self.by_dg.items()
            if any(self.lessons[i].kind == LECTURE for i in ids)
            and any(self.lessons[i].kind != LECTURE for i in ids)}

    # -- индексы пожеланий ---------------------------------------------------
    def _index_preferences(self) -> None:
        g = self.grid
        self.pref_by_id: Dict[int, Preference] = {p.id: p for p in self.preferences}
        self.pref_slots: Dict[int, frozenset] = {}
        self._soft: Dict[Tuple[int, str], List[Preference]] = defaultdict(list)
        self.blocked: Dict[int, set] = defaultdict(set)     # ЖО-7: недоступные слоты
        self.teacher_max_day: Dict[int, int] = {}            # ЖО-7: лимит в день
        for p in self.preferences:
            if p.kind in (PREF_PREFERRED, PREF_AVOID):
                self.pref_slots[p.id] = frozenset(
                    g.slot(d, q) for d, q in p.params.get("slots", ()))
            elif p.kind == PREF_FREE_DAY:
                d = p.params.get("day", 0)
                self.pref_slots[p.id] = frozenset(g.slot(d, q) for q in range(g.pairs))
            if p.is_hard:
                t = p.teacher_id
                if p.kind in (PREF_AVOID, PREF_FREE_DAY):
                    self.blocked[t] |= set(self.pref_slots[p.id])
                elif p.kind == PREF_PREFERRED:
                    self.blocked[t] |= set(range(g.n_slots)) - set(self.pref_slots[p.id])
                elif p.kind == PREF_MAX_PER_DAY:
                    n = p.params.get("n", g.pairs)
                    self.teacher_max_day[t] = min(n, self.teacher_max_day.get(t, n))
            else:
                self._soft[(p.teacher_id, p.kind)].append(p)

    def soft_prefs(self, teacher_id: int, kind: str) -> List[Preference]:
        """Пожелания, участвующие в целевой функции (не ставшие жёсткими)."""
        return self._soft.get((teacher_id, kind), [])

    def preferred_time_exceptions(self, lesson, slot):
        return [tid for tid in lesson.teacher_ids if any(
            pref.flexible_time and slot not in self.pref_slots[pref.id]
            for pref in self.soft_prefs(tid, PREF_PREFERRED)
        )]

    def lecture_building(self, lesson: Lesson) -> str:
        if lesson.kind == LECTURE and len(lesson.group_ids) > 1:
            return self.disciplines[lesson.discipline_id].stream_lecture_building
        return ""

    def room_types_for(self, lesson: Lesson):
        if self.academic_semester:
            from .institution import required_room_types
            return required_room_types(self, lesson)
        return {lesson.room_type}

    # -- подписи -------------------------------------------------------------
    def describe(self, lid: int) -> str:
        l = self.lessons[lid]
        groups = ", ".join(self.groups[g].code for g in l.group_ids)
        weeks = "" if l.weeks == EVERY else f", {WEEK_RU[l.weeks]}"
        return (f"{self.disciplines[l.discipline_id].name} ({KIND_RU[l.kind]}), "
                f"{self.teachers[l.teacher_id].name}, гр. {groups}{weeks}")
