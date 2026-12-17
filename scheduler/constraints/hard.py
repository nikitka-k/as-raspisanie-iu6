# -*- coding: utf-8 -*-
"""Жёсткие ограничения ЖО-1 … ЖО-10 (таблица 4 ТЗ)."""
from __future__ import annotations

from collections import defaultdict
from typing import Dict, List, Tuple

from .base import HardConstraint, Violation


def _overlap_pairs(problem, ids: List[int]):
    """Пары занятий из списка с пересекающимися неделями."""
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            if problem.lessons[ids[i]].mask & problem.lessons[ids[j]].mask:
                yield ids[i], ids[j]


class TeacherBusy(HardConstraint):
    code, name = "ЖО-1", "Преподаватель ведёт не более одного занятия в пару"

    def slot_blockers(self, state, lesson, slot):
        m = lesson.mask
        return list(dict.fromkeys(l for teacher in lesson.teacher_ids for l in state.occ_t.get((teacher, slot), ())
                                  if l != lesson.id and state.lmask[l] & m))

    def violations(self, problem, placement):
        by = defaultdict(list)
        for lid, (s, _r) in placement.items():
            if lid in problem.lessons:
                for teacher in problem.lessons[lid].teacher_ids:
                    by[(teacher, s)].append(lid)
        out = []
        for (t, s), ids in by.items():
            for a, b in _overlap_pairs(problem, ids):
                out.append(Violation(self.code,
                    f"Преподаватель {problem.teachers[t].name} одновременно ведёт "
                    f"«{problem.describe(a)}» и «{problem.describe(b)}» ({problem.grid.label(s)})",
                    (a, b)))
        return out


class GroupBusy(HardConstraint):
    code, name = "ЖО-2", "Группа посещает не более одного занятия в пару"

    def slot_blockers(self, state, lesson, slot):
        m = lesson.mask
        out = []
        for g in lesson.group_ids:
            for l in state.occ_g.get((g, slot), ()):
                if l != lesson.id and state.lmask[l] & m and l not in out:
                    out.append(l)
        return out

    def violations(self, problem, placement):
        by = defaultdict(list)
        for lid, (s, _r) in placement.items():
            if lid in problem.lessons:
                for g in problem.lessons[lid].group_ids:
                    by[(g, s)].append(lid)
        out = []
        for (g, s), ids in by.items():
            for a, b in _overlap_pairs(problem, ids):
                out.append(Violation(self.code,
                    f"Группа {problem.groups[g].code} одновременно на «{problem.describe(a)}» "
                    f"и «{problem.describe(b)}» ({problem.grid.label(s)})", (a, b)))
        return out


class RoomBusy(HardConstraint):
    code, name = "ЖО-3", "В аудитории в пару проходит не более одного занятия"

    def room_blockers(self, state, lesson, slot, room):
        m = lesson.mask
        return list(dict.fromkeys(
            lid for section in state.room_sections[room] for lid in state.occ_r.get((section, slot), ())
            if lid != lesson.id and state.lmask[lid] & m
        ))

    def violations(self, problem, placement):
        by = defaultdict(list)
        for lid, (slot, room_id) in placement.items():
            room = problem.rooms.get(room_id)
            if lid in problem.lessons and room is not None:
                for section in room.occupied_sections:
                    by[(section, slot)].append(lid)
        conflicts = {}
        for ((building, number), slot), ids in by.items():
            for pair in _overlap_pairs(problem, ids):
                conflicts.setdefault((slot, pair), []).append((building, number))
        return [
            Violation(self.code,
                      f"Аудитории {', '.join(number for _, number in sections)} одновременно нужны для "
                      f"«{problem.describe(a)}» и «{problem.describe(b)}» ({problem.grid.label(slot)})", (a, b))
            for (slot, (a, b)), sections in conflicts.items()
        ]


class RoomCapacity(HardConstraint):
    code, name = "ЖО-4", "Вместимость аудитории не меньше численности групп"

    def room_ok(self, problem, lesson, room):
        return room.capacity >= lesson.size

    def violations(self, problem, placement):
        out = []
        for lid, (_s, r) in placement.items():
            l = problem.lessons.get(lid)
            room = problem.rooms.get(r)
            if l and room and room.capacity < l.size:
                out.append(Violation(self.code,
                    f"Аудитория {room.name} вмещает {room.capacity}, а на занятии "
                    f"«{problem.describe(lid)}» {l.size} чел.", (lid,)))
        return out


class RoomType(HardConstraint):
    code, name = "ЖО-5", "Тип аудитории соответствует типу занятия"

    def room_ok(self, problem, lesson, room):
        return bool(problem.room_types_for(lesson).intersection(room.uses or (room.type,)))

    def violations(self, problem, placement):
        out = []
        for lid, (_s, r) in placement.items():
            l = problem.lessons.get(lid)
            room = problem.rooms.get(r)
            if l and room and not self.room_ok(problem, l, room):
                out.append(Violation(self.code,
                    f"Для занятия «{problem.describe(lid)}» нужна аудитория типа "
                    f"«{', '.join(sorted(problem.room_types_for(l)))}», назначена {room.name} ({room.type})", (lid,)))
        return out


class AllPlaced(HardConstraint):
    code, name = "ЖО-6", "Каждое занятие из нагрузки размещено"

    def violations(self, problem, placement):
        out = []
        for lid in problem.lessons:
            if lid not in placement:
                out.append(Violation(self.code,
                    f"Занятие «{problem.describe(lid)}» не размещено", (lid,)))
        for lid in placement:
            if lid not in problem.lessons:
                out.append(Violation(self.code, f"В расписании неизвестное занятие {lid}", ()))
        return out


class TeacherUnavailable(HardConstraint):
    code, name = "ЖО-7", "Обязательные (утверждённые) пожелания преподавателя"

    def slot_ok(self, problem, lesson, slot):
        return all(slot not in problem.blocked.get(t, ()) for t in lesson.teacher_ids)

    def slot_blockers(self, state, lesson, slot):
        day = slot // state.P
        out = []
        for teacher in lesson.teacher_ids:
            n = state.p.teacher_max_day.get(teacher)
            if n is None:
                continue
            for parity in (0, 1):
                if not (lesson.mask >> parity) & 1:
                    continue
                on_day = state.day_lessons(state.occ_t, teacher, day, parity, lesson.id)
                excess = len(on_day) + 1 - n
                if excess > 0:
                    on_day.sort(key=lambda l: state.lessons[l].pinned is not None)
                    out.extend(on_day[:excess])
        return list(dict.fromkeys(out))

    def violations(self, problem, placement):
        out = []
        day_cnt = defaultdict(int)
        for lid, (s, _r) in placement.items():
            l = problem.lessons.get(lid)
            if not l:
                continue
            day = s // problem.grid.pairs
            for teacher in l.teacher_ids:
                if s in problem.blocked.get(teacher, ()):
                    out.append(Violation(self.code,
                        f"Занятие «{problem.describe(lid)}» стоит в {problem.grid.label(s)}, "
                        f"когда {problem.teachers[teacher].name} недоступен (обязательное пожелание)", (lid,)))
                for parity in (0, 1):
                    if (l.mask >> parity) & 1:
                        day_cnt[(teacher, day, parity)] += 1
        for (t, day, parity), c in day_cnt.items():
            n = problem.teacher_max_day.get(t)
            if n is not None and c > n:
                out.append(Violation(self.code,
                    f"У преподавателя {problem.teachers[t].name} в {problem.grid.days[day]} "
                    f"{c} занятий при обязательном лимите {n}", ()))
        return out


class GroupDayLimit(HardConstraint):
    code, name = "ЖО-8", "Число занятий группы в день не превышает лимита"

    def slot_blockers(self, state, lesson, slot):
        limit = state.p.max_group_per_day
        day = slot // state.P
        out = []
        for g in lesson.group_ids:
            for parity in (0, 1):
                if not (lesson.mask >> parity) & 1:
                    continue
                on_day = state.day_lessons(state.occ_g, g, day, parity, lesson.id)
                excess = len(on_day) + 1 - limit
                if excess > 0:
                    # сначала выталкиваем незакреплённые
                    on_day.sort(key=lambda l: state.lessons[l].pinned is not None)
                    out.extend(on_day[:excess])
        return list(dict.fromkeys(out))

    def violations(self, problem, placement):
        cnt = defaultdict(int)
        for lid, (s, _r) in placement.items():
            l = problem.lessons.get(lid)
            if not l:
                continue
            day = s // problem.grid.pairs
            for g in l.group_ids:
                for parity in (0, 1):
                    if (l.mask >> parity) & 1:
                        cnt[(g, day, parity)] += 1
        out = []
        for (g, day, _p), c in cnt.items():
            if c > problem.max_group_per_day:
                out.append(Violation(self.code,
                    f"У группы {problem.groups[g].code} в {problem.grid.days[day]} {c} занятий "
                    f"(лимит {problem.max_group_per_day})", ()))
        return list(({v.message: v for v in out}).values())


class GridBounds(HardConstraint):
    code, name = "ЖО-9", "Занятия только в учебные дни и пары сетки времени"

    def slot_ok(self, problem, lesson, slot):
        return problem.grid.contains(slot)

    def violations(self, problem, placement):
        out = []
        for lid, (s, r) in placement.items():
            if not problem.grid.contains(s):
                out.append(Violation(self.code, f"Занятие {lid}: слот {s} вне сетки времени", (lid,)))
            if r not in problem.rooms:
                out.append(Violation(self.code, f"Занятие {lid}: неизвестная аудитория {r}", (lid,)))
        return out


class PinnedFixed(HardConstraint):
    code, name = "ЖО-10", "Закреплённое занятие не меняет день, пару и аудиторию"

    def slot_ok(self, problem, lesson, slot):
        return lesson.pinned is None or lesson.pinned[0] == slot

    def room_ok(self, problem, lesson, room):
        return lesson.pinned is None or lesson.pinned[1] == room.id

    def violations(self, problem, placement):
        out = []
        for lid, l in problem.lessons.items():
            if l.pinned is not None and lid in placement and placement[lid] != l.pinned:
                out.append(Violation(self.code,
                    f"Закреплённое занятие «{problem.describe(lid)}» сдвинуто", (lid,)))
        return out


class GroupMilitaryDay(HardConstraint):
    code, name = "ЖО-11", "В день военной подготовки у группы нет учебных занятий"

    def slot_ok(self, problem, lesson, slot):
        day, _ = problem.grid.split(slot)
        return all(problem.groups[g].military_day != day for g in lesson.group_ids)

    def violations(self, problem, placement):
        out = []
        for lid, (s, _r) in placement.items():
            lesson = problem.lessons.get(lid)
            if lesson and problem.grid.contains(s) and not self.slot_ok(problem, lesson, s):
                day, _ = problem.grid.split(s)
                groups = ", ".join(problem.groups[g].code for g in lesson.group_ids
                                   if problem.groups[g].military_day == day)
                out.append(Violation(self.code,
                    f"День военной подготовки группы {groups}: «{problem.describe(lid)}» "
                    f"({problem.grid.label(s)})", (lid,)))
        return out


class StreamLectureBuilding(HardConstraint):
    code, name = "ЖО-12", "Поточная лекция проходит в указанном корпусе"

    def room_ok(self, problem, lesson, room):
        from ..institution import building_matches

        building = problem.lecture_building(lesson)
        return not building or building_matches(room.building, building)

    def violations(self, problem, placement):
        out = []
        for lid, (_s, rid) in placement.items():
            lesson = problem.lessons.get(lid)
            room = problem.rooms.get(rid)
            if lesson and room and not self.room_ok(problem, lesson, room):
                out.append(Violation(self.code,
                    f"Для «{problem.describe(lid)}» требуется корпус "
                    f"«{problem.lecture_building(lesson)}», выбран «{room.building}».", (lid,)))
        return out
