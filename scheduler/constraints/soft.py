# -*- coding: utf-8 -*-
"""Мягкие ограничения МО-1 … МО-10 (таблица 5 ТЗ).

Штраф ограничения = weight * Σ нарушений. Для пожеланий каждое нарушение
умножается на приоритет (низкий = 1, средний = 2, высокий = 3).
"""
from __future__ import annotations

from typing import Hashable, Iterable, Optional

from ..model import (LECTURE, PREF_AVOID, PREF_FREE_DAY, PREF_MAX_PER_DAY,
                     PREF_NO_GAPS, PREF_PREFERRED, PREF_ROOM, PRIORITY_UNITS)
from .base import SoftConstraint


def _units(problem, pid: int) -> float:
    return PRIORITY_UNITS[problem.pref_by_id[pid].priority]


# ----------------------------------------------------------------------------
# Пожелания преподавателя, привязанные к занятию: ключ = (id пожелания, id занятия)
# ----------------------------------------------------------------------------
class _LessonPref(SoftConstraint):
    def keys(self, problem, lesson, slot, room):
        return [(p.id, lesson.id) for teacher in lesson.teacher_ids for p in problem.soft_prefs(teacher, self.pref_kind)]

    def violated(self, state, pref, slot: int, room: int) -> Optional[str]:
        raise NotImplementedError

    def evaluate(self, state, key, out=None):
        pid, lid = key
        pos = state.placement.get(lid)
        if pos is None:
            return 0.0
        pref = state.p.pref_by_id[pid]
        msg = self.violated(state, pref, pos[0], pos[1])
        if msg is None:
            return 0.0
        u = PRIORITY_UNITS[pref.priority]
        if out is not None:
            out.append((u, f"{state.p.teachers[pref.teacher_id].name}: {msg} — "
                           f"«{state.p.describe(lid)}»"))
        return u


class PreferredSlots(_LessonPref):
    code, name, default_weight, pref_kind = "МО-1", "Желательные дни и пары", 3.0, PREF_PREFERRED

    def violated(self, state, pref, slot, room):
        if slot in state.p.pref_slots[pref.id]:
            return None
        return f"занятие вне желательных пар ({state.p.grid.label(slot)})"


class AvoidSlots(_LessonPref):
    code, name, default_weight, pref_kind = "МО-2", "Нежелательные дни и пары", 5.0, PREF_AVOID

    def violated(self, state, pref, slot, room):
        if slot in state.p.pref_slots[pref.id]:
            return f"занятие в нежелательную пару ({state.p.grid.label(slot)})"
        return None


class FreeDay(_LessonPref):
    code, name, default_weight, pref_kind = "МО-3", "Свободный от занятий день", 8.0, PREF_FREE_DAY

    def violated(self, state, pref, slot, room):
        if slot in state.p.pref_slots[pref.id]:
            return f"занятие в день, который должен быть свободным ({state.p.grid.label(slot)})"
        return None


class RoomPreference(_LessonPref):
    code, name, default_weight, pref_kind = "МО-6", "Предпочтительная аудитория или корпус", 1.0, PREF_ROOM

    def violated(self, state, pref, slot, room):
        rooms = pref.params.get("rooms") or ()
        buildings = pref.params.get("buildings") or ()
        if not rooms and not buildings:
            return None
        r = state.p.rooms[room]
        if room in rooms or r.building in buildings:
            return None
        return f"занятие не в предпочтительной аудитории/корпусе ({r.name}, корпус {r.building})"


# ----------------------------------------------------------------------------
# Пожелания по нагрузке в день: ключ = (id пожелания, день)
# ----------------------------------------------------------------------------
class MaxPerDay(SoftConstraint):
    code, name, default_weight, pref_kind = "МО-4", "Не более N занятий в день", 4.0, PREF_MAX_PER_DAY

    def keys(self, problem, lesson, slot, room):
        day = slot // problem.grid.pairs
        return [(p.id, day) for teacher in lesson.teacher_ids for p in problem.soft_prefs(teacher, self.pref_kind)]

    def evaluate(self, state, key, out=None):
        pid, day = key
        pref = state.p.pref_by_id[pid]
        n = pref.params.get("n", state.P)
        worst = 0
        for parity in (0, 1):
            worst = max(worst, len(state.day_lessons(state.occ_t, pref.teacher_id, day, parity)))
        excess = worst - n
        if excess <= 0:
            return 0.0
        u = excess * PRIORITY_UNITS[pref.priority]
        if out is not None:
            out.append((u, f"{state.p.teachers[pref.teacher_id].name}: {worst} занятий в "
                           f"{state.p.grid.days[day]} при желаемом максимуме {n}"))
        return u


class TeacherNoGaps(SoftConstraint):
    code, name, default_weight, pref_kind = "МО-5", "Без «окон» у преподавателя", 3.0, PREF_NO_GAPS

    def keys(self, problem, lesson, slot, room):
        day = slot // problem.grid.pairs
        return [(p.id, day) for teacher in lesson.teacher_ids for p in problem.soft_prefs(teacher, self.pref_kind)]

    def evaluate(self, state, key, out=None):
        pid, day = key
        pref = state.p.pref_by_id[pid]
        g = state.gaps(state.occ_t, pref.teacher_id, day)
        if not g:
            return 0.0
        u = g * PRIORITY_UNITS[pref.priority]
        if out is not None:
            out.append((u, f"{state.p.teachers[pref.teacher_id].name}: «окон» {g} в {state.p.grid.days[day]}"))
        return u


# ----------------------------------------------------------------------------
# Общие правила
# ----------------------------------------------------------------------------
class GroupGaps(SoftConstraint):
    code, name, default_weight = "МО-7", "Минимизация «окон» у групп", 4.0

    def keys(self, problem, lesson, slot, room):
        day = slot // problem.grid.pairs
        return [(g, day) for g in lesson.group_ids]

    def evaluate(self, state, key, out=None):
        g, day = key
        n = state.gaps(state.occ_g, g, day)
        if n and out is not None:
            out.append((float(n), f"Группа {state.p.groups[g].code}: «окон» {n} в {state.p.grid.days[day]}"))
        return float(n)


class GroupEvenness(SoftConstraint):
    code, name, default_weight = "МО-8", "Равномерная нагрузка группы по дням", 1.0

    def keys(self, problem, lesson, slot, room):
        return list(lesson.group_ids)

    def evaluate(self, state, key, out=None):
        g = key
        days = state.p.grid.n_days
        worst, description = 0.0, ""
        for parity, week in enumerate(("чётная", "нечётная")):
            counts = [state.group_day_counts.get((g, day, parity), 0) for day in range(days)]
            average = sum(counts) / days
            deviation = sum((count - average) ** 2 for count in counts) / 2.0
            if deviation > worst:
                worst = deviation
                description = f"{week} неделя, занятий по дням {counts}"
        if worst > 1e-9 and out is not None:
            out.append((worst, f"Группа {state.p.groups[g].code}: неравномерная нагрузка ({description})"))
        return worst


class LectureBeforePractice(SoftConstraint):
    code, name, default_weight = "МО-9", "Лекция раньше практики по той же дисциплине", 2.0

    def keys(self, problem, lesson, slot, room):
        return [(lesson.discipline_id, g) for g in lesson.group_ids
                if (lesson.discipline_id, g) in problem.dg_with_lecture]

    def evaluate(self, state, key, out=None):
        disc, g = key
        ids = [i for i in state.p.by_dg[(disc, g)] if i in state.placement]
        bad = set()
        for bit in (1, 2):
            in_week = [i for i in ids if state.lmask[i] & bit]
            first = min((state.placement[i][0] for i in in_week if state.lessons[i].kind == LECTURE),
                        default=None)
            if first is not None:
                bad.update(i for i in in_week if state.lessons[i].kind != LECTURE
                           and state.placement[i][0] < first)
        if bad and out is not None:
            out.append((float(len(bad)),
                        f"Группа {state.p.groups[g].code}: практика/лаб. по дисциплине "
                        f"«{state.p.disciplines[disc].name}» раньше лекции"))
        return float(len(bad))


class BuildingChanges(SoftConstraint):
    code, name, default_weight = "МО-10", "Переходы между корпусами в соседние пары", 1.0

    def keys(self, problem, lesson, slot, room):
        day = slot // problem.grid.pairs
        return [(0, t, day) for t in lesson.teacher_ids] + [(1, g, day) for g in lesson.group_ids]

    def evaluate(self, state, key, out=None):
        kind, ent, day = key
        occ = state.occ_t if kind == 0 else state.occ_g
        base = day * state.P
        worst = 0
        for parity in (0, 1):
            prev = None
            n = 0
            for pair in range(state.P):
                cur = None
                for l in occ.get((ent, base + pair), ()):
                    if (state.lmask[l] >> parity) & 1:
                        cur = state.p.rooms[state.placement[l][1]].building
                        break
                if prev is not None and cur is not None and cur != prev:
                    n += 1
                prev = cur
            worst = max(worst, n)
        if worst and out is not None:
            who = (state.p.teachers[ent].name if kind == 0 else "Группа " + state.p.groups[ent].code)
            out.append((float(worst), f"{who}: смена корпуса в соседние пары ({state.p.grid.days[day]})"))
        return float(worst)


class EquipmentWish(SoftConstraint):
    code, name, default_weight = "МО-11", "Пожелания по оборудованию", 1.0

    @staticmethod
    def missing(problem, lesson, room):
        return [name for name, count in problem.requests[lesson.request_id].equipment_wishes.items()
                if room.equipment.get(name, 0) < count]

    def keys(self, problem, lesson, slot, room):
        return (lesson.id,) if problem.requests[lesson.request_id].equipment_wishes else ()

    def evaluate(self, state, lid, out=None):
        if lid not in state.placement:
            return 0.0
        room = state.p.rooms[state.placement[lid][1]]
        missing = self.missing(state.p, state.lessons[lid], room)
        if missing and out is not None:
            out.append((float(len(missing)), f"{room.name}, нет: {', '.join(missing)} — «{state.p.describe(lid)}»"))
        return float(len(missing))


class MastersEvening(SoftConstraint):
    code, name, default_weight = "МО-12", "Вечерние пары магистратуры по будням", 0.0

    @staticmethod
    def earlier_than_evening(grid, slot):
        day, _ = grid.split(slot)
        return grid.weekday(day) < 5 and grid.time_at(slot)[0] < "17:35"

    def keys(self, problem, lesson, slot, room):
        return [(gid, lesson.id) for gid in lesson.group_ids if problem.groups[gid].is_masters]

    def evaluate(self, state, key, out=None):
        gid, lid = key
        pos = state.placement.get(lid)
        if pos is None or not self.earlier_than_evening(state.p.grid, pos[0]):
            return 0.0
        if out is not None:
            out.append((1.0, f"{state.p.groups[gid].code}: {state.p.grid.label(pos[0])} до 17:35"))
        return 1.0


class MastersStudyDays(SoftConstraint):
    code, name, default_weight = "МО-13", "До двух будних дней и суббота для магистрантов", 0.0
    weekday_target = 2
    excess_day_cost = 3

    def keys(self, problem, lesson, slot, room):
        return [gid for gid in lesson.group_ids if problem.groups[gid].is_masters]

    def evaluate(self, state, gid, out=None):
        grid = state.p.grid
        days = {grid.weekday(day) for day in range(grid.n_days)
                if any(state.pair_masks(state.occ_g, gid, day))}
        weekdays = sum(day < 5 for day in days)
        missing_saturday = bool(days) and 5 not in days and any(grid.weekday(d) == 5 for d in range(grid.n_days))
        units = float(weekdays + self.excess_day_cost * max(0, weekdays - self.weekday_target) + missing_saturday)
        if units and out is not None:
            saturday = "с субботой" if 5 in days else "без субботы"
            out.append((units, f"{state.p.groups[gid].code}: будних дней {weekdays}, {saturday}"))
        return units
