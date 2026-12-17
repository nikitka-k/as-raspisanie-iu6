# -*- coding: utf-8 -*-
"""Тестовые наборы данных Н1–Н5 (таблица 9 ТЗ).

Н1 – минимальный, Н2 – типовой (генератор), Н3 – невыполнимый,
Н4 – конфликтующие пожелания, Н5 – потоковые занятия.
"""
from __future__ import annotations

import random
from typing import List

from .model import (EVEN, EVERY, LAB, LECTURE, ODD, PRACTICE, PREF_AVOID,
                    PREF_FREE_DAY, PREF_MAX_PER_DAY, PREF_NO_GAPS, PREF_PREFERRED,
                    PREF_ROOM, ROOM_COMPUTER, ROOM_LAB, ROOM_LECTURE, ROOM_REGULAR,
                    Discipline, Group, LoadRequest, Preference, Problem, Room,
                    Teacher, TimeGrid)

DAYS5 = ("Пн", "Вт", "Ср", "Чт", "Пт")


class _B:
    """Небольшой помощник для сборки задач."""

    def __init__(self, grid: TimeGrid, max_group_per_day: int = 6):
        self.grid = grid
        self.max_group_per_day = max_group_per_day
        self.groups: List[Group] = []
        self.teachers: List[Teacher] = []
        self.rooms: List[Room] = []
        self.disciplines: List[Discipline] = []
        self.requests: List[LoadRequest] = []
        self.prefs: List[Preference] = []

    def group(self, code, size=25, course=1):
        g = Group(len(self.groups) + 1, code, size, course)
        self.groups.append(g)
        return g.id

    def teacher(self, name):
        t = Teacher(len(self.teachers) + 1, name)
        self.teachers.append(t)
        return t.id

    def room(self, name, building, cap, typ):
        r = Room(len(self.rooms) + 1, name, building, cap, typ)
        self.rooms.append(r)
        return r.id

    def disc(self, name):
        d = Discipline(len(self.disciplines) + 1, name)
        self.disciplines.append(d)
        return d.id

    def req(self, teacher, disc, kind, groups, per_week=1, weeks=EVERY, room_type=None, pinned=()):
        if room_type is None:
            room_type = {LECTURE: ROOM_LECTURE, PRACTICE: ROOM_REGULAR, LAB: ROOM_COMPUTER}[kind]
        r = LoadRequest(len(self.requests) + 1, teacher, disc, kind, tuple(groups),
                        per_week, weeks, room_type, tuple(pinned))
        self.requests.append(r)
        return r.id

    def pref(self, teacher, kind, priority=2, mandatory=False, approved=False, **params):
        p = Preference(len(self.prefs) + 1, teacher, kind, params, priority, mandatory, approved)
        self.prefs.append(p)
        return p.id

    def build(self) -> Problem:
        return Problem(self.grid, self.groups, self.teachers, self.rooms, self.disciplines,
                       self.requests, self.prefs, self.max_group_per_day)


# --------------------------------------------------------------------------
def dataset_n1() -> Problem:
    """Н1: 3 преподавателя, 4 группы, 3 аудитории, ≈20 занятий."""
    b = _B(TimeGrid(days=DAYS5, pairs=5))
    g = [b.group(f"ИУ6-1{i}Б", 25) for i in range(1, 5)]
    t1, t2, t3 = b.teacher("Иванов И.И."), b.teacher("Петров П.П."), b.teacher("Сидорова А.А.")
    b.room("101", "А", 60, ROOM_LECTURE)
    b.room("205", "А", 30, ROOM_REGULAR)
    b.room("К-3", "Б", 30, ROOM_COMPUTER)
    math, prog, phys = b.disc("Математика"), b.disc("Программирование"), b.disc("Физика")
    for t, d in ((t1, math), (t2, prog), (t3, phys)):
        b.req(t, d, LECTURE, g[:2])
        b.req(t, d, LECTURE, g[2:])
    for gi in g:
        b.req(t1, math, PRACTICE, [gi])
        b.req(t2, prog, LAB, [gi])
        b.req(t3, phys, PRACTICE, [gi])
    b.req(t3, phys, PRACTICE, [g[0]], weeks=EVEN)      # занятие только по чётным неделям
    b.pref(t1, PREF_AVOID, 2, slots=[(0, 0), (0, 1)])
    b.pref(t2, PREF_FREE_DAY, 3, day=4)
    b.pref(t3, PREF_MAX_PER_DAY, 2, n=2)
    return b.build()


# --------------------------------------------------------------------------
def dataset_n3() -> Problem:
    """Н3: заведомо невыполнимый набор (для проверки диагностики, п. 4.2.3).

    Ошибки заложены намеренно:
      * преподаватель с 5 занятиями доступен (обязательное утверждённое пожелание) только в 2 парах;
      * 12 лабораторных занятий на единственную лабораторию при 10 парах в неделе;
      * лекция для 2 групп (100 чел.), а самая большая лекционная аудитория вмещает 60.
    """
    b = _B(TimeGrid(days=DAYS5, pairs=2))             # всего 10 пар в неделю
    g = [b.group(f"ИУ6-2{i}Б", 50) for i in range(1, 3)]
    t1, t2 = b.teacher("Занятой З.З."), b.teacher("Лабораторов Л.Л.")
    b.room("Л-1", "А", 60, ROOM_LECTURE)
    b.room("Лаб-1", "А", 60, ROOM_LAB)
    b.room("205", "А", 60, ROOM_REGULAR)
    d1, d2 = b.disc("Теория"), b.disc("Практикум")
    b.req(t1, d1, PRACTICE, [g[0]], per_week=5)
    b.pref(t1, PREF_PREFERRED, 3, mandatory=True, approved=True, slots=[(0, 0), (0, 1)])
    b.req(t2, d2, LAB, [g[0]], per_week=6, room_type=ROOM_LAB)
    b.req(t2, d2, LAB, [g[1]], per_week=6, room_type=ROOM_LAB)
    b.req(t1, d1, LECTURE, g)                         # 100 чел. в аудиторию на 60
    return b.build()


# --------------------------------------------------------------------------
def dataset_n4() -> Problem:
    """Н4: два преподавателя хотят одну и ту же пару у одной группы, приоритеты разные."""
    b = _B(TimeGrid(days=DAYS5, pairs=6))
    g = b.group("ИУ6-31Б", 25)
    t1, t2 = b.teacher("Высокий В.В."), b.teacher("Низкий Н.Н.")
    b.room("101", "А", 30, ROOM_REGULAR)
    b.room("102", "А", 30, ROOM_REGULAR)
    d = b.disc("Алгоритмы")
    b.req(t1, d, PRACTICE, [g])
    b.req(t2, d, PRACTICE, [g])
    b.pref(t1, PREF_PREFERRED, 3, slots=[(0, 0)])     # высокий приоритет
    b.pref(t2, PREF_PREFERRED, 1, slots=[(0, 0)])     # низкий приоритет
    return b.build()


# --------------------------------------------------------------------------
def dataset_n5() -> Problem:
    """Н5: потоковые лекции – несколько групп в одной аудитории."""
    b = _B(TimeGrid(days=DAYS5, pairs=5))
    b.room("Л-1", "А", 100, ROOM_LECTURE)
    b.room("Л-2", "А", 100, ROOM_LECTURE)
    for i in range(1, 5):
        b.room(f"2{i:02d}", "Б", 35, ROOM_REGULAR)
    streams = []
    for s in range(3):
        streams.append([b.group(f"ИУ6-{s + 4}{k}Б", 30) for k in range(1, 4)])   # 3×30 = 90 чел.
    discs = [b.disc(n) for n in ("Дискретная математика", "ОС", "Сети")]
    for s, groups in enumerate(streams):
        for d in discs:
            t = b.teacher(f"Лектор {s + 1}-{d}")
            b.req(t, d, LECTURE, groups, per_week=2)
            for gi in groups:
                tp = b.teacher(f"Практик {gi}-{d}")
                b.req(tp, d, PRACTICE, [gi])
    return b.build()


# --------------------------------------------------------------------------
def dataset_n2(seed: int = 1, streams: int = 10, groups_per_stream: int = 4,
               disciplines_per_stream: int = 11, labs_per_stream: int = 5,
               n_teachers: int = 80) -> Problem:
    """Н2: типовой объём – 40 групп, 80 преподавателей, 50 аудиторий, ≈750 занятий."""
    rng = random.Random(seed)
    grid = TimeGrid(days=("Пн", "Вт", "Ср", "Чт", "Пт", "Сб"), pairs=6)
    b = _B(grid)
    for i in range(10):
        b.room(f"Л-{i + 1}", "АБВ"[i % 3], 120, ROOM_LECTURE)
    for i in range(24):
        b.room(f"{100 + i}", "АБВ"[i % 3], 30, ROOM_REGULAR)
    for i in range(9):
        b.room(f"К-{i + 1}", "АБВ"[i % 3], 30, ROOM_COMPUTER)
    for i in range(7):
        b.room(f"Лаб-{i + 1}", "АБВ"[i % 3], 30, ROOM_LAB)
    teachers = [b.teacher(f"Преподаватель {i + 1:02d}") for i in range(n_teachers)]
    discs = [b.disc(f"Дисциплина {i + 1:02d}") for i in range(40)]
    load = {t: 0 for t in teachers}

    def pick():
        t = min(rng.sample(teachers, 4), key=lambda x: load[x])
        load[t] += 1
        return t

    for s in range(streams):
        groups = [b.group(f"ИУ6-{s + 1}{k + 1}Б", rng.randint(22, 28), course=s % 4 + 1)
                  for k in range(groups_per_stream)]
        chosen = rng.sample(discs, disciplines_per_stream)
        lab_set = set(rng.sample(chosen, labs_per_stream))
        for d in chosen:
            b.req(pick(), d, LECTURE, groups)
            tp = [pick(), pick()]
            for k, gi in enumerate(groups):
                b.req(tp[k % 2], d, PRACTICE, [gi])
            if d in lab_set:
                rt = rng.choice([ROOM_COMPUTER, ROOM_LAB])
                tl = pick()
                for gi in groups:
                    b.req(tl, d, LAB, [gi], room_type=rt)

    for t in teachers:
        r = rng.random()
        if r < 0.65:
            slots = [(rng.randrange(grid.n_days), rng.randrange(grid.pairs)) for _ in range(rng.randint(2, 4))]
            b.pref(t, PREF_AVOID, rng.randint(1, 3), slots=slots)
        if rng.random() < 0.3:
            b.pref(t, PREF_FREE_DAY, rng.randint(2, 3), day=rng.randrange(grid.n_days))
        if rng.random() < 0.3:
            b.pref(t, PREF_MAX_PER_DAY, rng.randint(1, 3), n=rng.choice([3, 4]))
        if rng.random() < 0.25:
            b.pref(t, PREF_NO_GAPS, rng.randint(1, 2))
        if rng.random() < 0.25:
            days = rng.sample(range(grid.n_days), 3)
            b.pref(t, PREF_PREFERRED, rng.randint(1, 2), slots=[(d, p) for d in days for p in range(3)])
        if rng.random() < 0.15:
            b.pref(t, PREF_ROOM, 1, buildings=[rng.choice("АБВ")])
        if rng.random() < 0.10:
            slots = [(rng.randrange(grid.n_days), rng.randrange(grid.pairs)) for _ in range(2)]
            b.pref(t, PREF_AVOID, 3, mandatory=True, approved=True, slots=slots)
    return b.build()
