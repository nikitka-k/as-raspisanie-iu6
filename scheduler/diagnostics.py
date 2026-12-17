# -*- coding: utf-8 -*-
"""Диагностика (ФТ-7, п. 4.2.2–4.2.3 ТЗ).

precheck()          – проверка выполнимости исходных данных ДО построения;
diagnose_unplaced() – объяснение, почему часть занятий не удалось разместить.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

from .constraints import default_hard
from .constraints.base import HardConstraint
from .domains import eligible_domains as _domains, prune_days_without_companion
from .institution import input_issues, required_buildings
from .model import EVEN, ODD, KIND_RU, ROOM_COMPUTER, ROOM_RU, WEEK_MASK, WEEK_RU
from .state import State
from .validator import validate


@dataclass
class Issue:
    severity: str                 # "error" – построение невозможно, "warning" – рискованно
    code: str
    message: str
    suggestions: List[str] = field(default_factory=list)


def precheck(problem, hard=None) -> List[Issue]:
    hard = hard if hard is not None else default_hard()
    g = problem.grid
    issues: List[Issue] = [Issue("error", "ДАННЫЕ-7", message) for message in input_issues(problem)]
    if not problem.lessons:
        return [Issue("error", "ДАННЫЕ-0", "Нет утверждённой нагрузки.",
                      ["Добавить и утвердить хотя бы одну заявку на нагрузку"])]
    # 1. У занятия нет ни одной пары или ни одной подходящей аудитории
    no_room = defaultdict(list)
    no_slot = defaultdict(list)
    slot_domains = {}
    slots_with_rooms = {}
    for lid, l, slots, rooms in _domains(problem, hard):
        slot_domains[lid] = set(slots)
        slots_with_rooms[lid] = slots if rooms else []
        if not slots:
            no_slot[l.teacher_id].append(lid)
        if not rooms:
            buildings = required_buildings(problem, l) | {problem.lecture_building(l)}
            equipment = problem.requests[l.request_id].equipment
            no_room[(tuple(sorted(problem.room_types_for(l))), l.size, tuple(sorted(buildings - {""})),
                     tuple(sorted(equipment.items())))].append(lid)
    for t, ids in no_slot.items():
        issues.append(Issue("error", "ДАННЫЕ-1",
            f"Преподаватель {problem.teachers[t].name}: для {len(ids)} занятий нет ни одной "
            f"допустимой пары (проверьте доступность, закрепления и дни военной подготовки).",
            ["Сверить сетку и доступность групп и преподавателя", "Изменить закрепление занятия"]))
    for (types, size, buildings, equipment), ids in no_room.items():
        location = f" в корпусах {', '.join(buildings)}" if buildings else ""
        tools = f", оборудование: {', '.join(f'{item} ≥ {count}' for item, count in equipment)}" if equipment else ""
        if problem.academic_semester and ROOM_COMPUTER in types:
            tools += f", компьютеров не менее {size}"
        issues.append(Issue("error", "ДАННЫЕ-2",
            f"Нет аудитории типа «{', '.join(ROOM_RU.get(kind, kind) for kind in types)}»{location} "
            f"вместимостью не менее {size}{tools} "
            f"(затронуто занятий: {len(ids)}, например «{problem.describe(ids[0])}»).",
            ["Добавить подходящую аудиторию", "Разделить потоковое занятие на меньшие потоки",
             "Изменить требуемый тип аудитории в заявке"]))

    # 2. Нагрузка преподавателей и групп не больше числа доступных пар
    for bit, wname in ((0, "чётную"), (1, "нечётную")):
        for t, ids in problem.by_teacher.items():
            demand = sum(1 for i in ids if (problem.lessons[i].mask >> bit) & 1)
            free = set().union(*(slot_domains[i] for i in ids if (problem.lessons[i].mask >> bit) & 1))
            supply = len(free)
            n = problem.teacher_max_day.get(t)
            if problem.academic_semester:
                n = min(n or 4, 4)
            if n is not None:
                per_day = Counter(s // g.pairs for s in free)
                supply = sum(min(c, n) for c in per_day.values())
            if demand > supply:
                issues.append(Issue("error", "ДАННЫЕ-3",
                    f"Преподаватель {problem.teachers[t].name}: {demand} занятий на {wname} неделю "
                    f"при {supply} доступных парах.",
                    ["Подтвердить дополнительные интервалы доступности или согласовать перераспределение нагрузки"]))
        day_cap = min(g.pairs, problem.max_group_per_day, 5 if problem.academic_semester else 8)
        for gid, ids in problem.by_group.items():
            demand = sum(1 for i in ids if (problem.lessons[i].mask >> bit) & 1)
            if problem.academic_semester and not problem.allow_single_group_pair and demand == 1:
                issues.append(Issue("error", "ДАННЫЕ-8",
                    f"Группа {problem.groups[gid].code}: на {wname} неделю в построение включена "
                    "одна пара, а учебный день должен содержать минимум две пары."))
            possible = set().union(*(slot_domains[i] for i in ids if (problem.lessons[i].mask >> bit) & 1))
            supply = sum(min(c, day_cap) for c in Counter(s // g.pairs for s in possible).values())
            if demand > supply:
                issues.append(Issue("error", "ДАННЫЕ-4",
                    f"Группа {problem.groups[gid].code}: {demand} занятий на {wname} неделю при "
                    f"{supply} доступных парах (лимит {problem.max_group_per_day} в день).",
                    ["Уменьшить нагрузку группы", "Увеличить лимит занятий в день"]))

    _, without_companion = prune_days_without_companion(problem, slots_with_rooms)
    if without_companion:
        weekly_counts = Counter((gid, week) for gid, lids in problem.by_group.items() for lid in lids
                                for week in (EVEN, ODD) if problem.lessons[lid].mask & WEEK_MASK[week])
        for lid, causes in without_companion.items():
            # Когда в чётности всего одна пара, причину уже показывает ДАННЫЕ-8.
            examples = [f"{problem.groups[gid].code}, {WEEK_RU[week]}, {g.days[day]}"
                        for gid, week, day in causes if weekly_counts[gid, week] > 1]
            if examples:
                issues.append(Issue("error", "ДАННЫЕ-9",
                    f"Для «{problem.describe(lid)}» не осталось дня со второй допустимой парой группы. "
                    f"Примеры конфликтующих дней — {', '.join(examples[:3])}.",
                    ["Сверить доступность преподавателей в этой чётности и нагрузку группы в тот же день"]))

    # 3. Аудиторный фонд: для каждого (тип, порог вместимости) спрос не больше предложения
    by_type = defaultdict(list)
    for l in problem.lessons.values():
        kinds = problem.room_types_for(l)
        if len(kinds) == 1:
            by_type[next(iter(kinds))].append(l)
    for rtype, ls in by_type.items():
        for size in sorted({l.size for l in ls}):
            for bit in (0, 1):
                relevant = [l.id for l in ls if l.size >= size and (l.mask >> bit) & 1]
                demand = len(relevant)
                n_rooms = sum(1 for r in problem.rooms.values()
                              if rtype in (r.uses or (r.type,)) and r.capacity >= size)
                supply = n_rooms * len(set().union(*(slot_domains[i] for i in relevant)))
                if demand > supply and n_rooms > 0:
                    issues.append(Issue("error", "ДАННЫЕ-5",
                        f"Занятий типа «{ROOM_RU.get(rtype, rtype)}» для {size}+ чел.: {demand}, а "
                        f"пар в подходящих аудиториях только {supply} ({n_rooms} ауд.).",
                        ["Добавить аудитории этого типа", "Сократить число таких занятий"]))
                    break

    # 4. Закреплённые занятия не должны конфликтовать между собой
    pinned = {i: l.pinned for i, l in problem.lessons.items() if l.pinned is not None}
    if pinned:
        for v in validate(problem, pinned, hard):
            # Остальные пары могут заполнить окна и дополнить дневную нагрузку.
            if v.code not in ("ЖО-6", "ЖО-13"):
                issues.append(Issue("error", "ДАННЫЕ-6",
                    f"Закреплённые занятия нарушают {v.code}: {v.message}",
                    ["Изменить или снять закрепление"]))

    # убрать дубли
    seen, out = set(), []
    for i in issues:
        if i.message not in seen:
            seen.add(i.message)
            out.append(i)
    return sorted(out, key=lambda i: i.severity != "error")


_ADVICE = {
    "ЖО-1": "преподаватель слишком загружен в доступные пары — уменьшить нагрузку или ослабить пожелание",
    "ЖО-2": "у группы нет свободных пар — уменьшить нагрузку группы",
    "ЖО-3": "не хватает свободных аудиторий нужного типа — добавить аудиторию",
    "ЖО-7": "подтвердить актуальные обязательные интервалы доступности преподавателя",
    "ЖО-8": "превышен лимит занятий группы в день — увеличить лимит или изменить заявку",
}


def diagnose_unplaced(problem, placement, unplaced, hard=None) -> List[Issue]:
    """Для каждого неразмещённого занятия – какие ограничения чаще всего мешали (п. 4.2.3)."""
    hard = hard if hard is not None else default_hard()
    state = State(problem)
    state.load(placement)
    slot_hard = [c for c in hard if type(c).slot_blockers is not HardConstraint.slot_blockers]
    room_hard = [c for c in hard if type(c).room_blockers is not HardConstraint.room_blockers]
    out: List[Issue] = []
    for lid in unplaced:
        l = problem.lessons[lid]
        slots = [s for s in range(problem.grid.n_slots) if all(c.slot_ok(problem, l, s) for c in hard)]
        rooms = [r for r in problem.rooms.values() if all(c.room_ok(problem, l, r) for c in hard)]
        if not slots or not rooms:
            out.append(Issue("error", "ДИАГНОЗ", f"«{problem.describe(lid)}»: нет допустимых пар или аудиторий.",
                             ["Добавить аудиторию", "Ослабить пожелание или закрепление"]))
            continue
        why = Counter()
        for s in slots:
            for c in slot_hard:
                if c.slot_blockers(state, l, s):
                    why[c.code] += 1
            for r in rooms:
                for c in room_hard:
                    if c.room_blockers(state, l, s, r.id):
                        why[c.code] += 1
        top = [code for code, _ in why.most_common(2)]
        out.append(Issue("error", "ДИАГНОЗ",
            f"Не удалось разместить «{problem.describe(lid)}». Чаще всего мешает: "
            + (", ".join(top) if top else "—"),
            [_ADVICE[c] for c in top if c in _ADVICE]))
    return out
