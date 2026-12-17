"""Критерии учебного расписания и их проверка."""
from collections import defaultdict
from datetime import date
from functools import lru_cache
from itertools import product
import re

from .constraints.base import HardConstraint, Violation
from .model import EVEN, LAB, LECTURE, ODD, ROOM_COMPUTER, ROOM_LAB, WEEK_MASK

COMMON_LAB_DEPARTMENTS = {"РК5", "ФН7", "РК2", "МТ8", "МТ4"}


def department(discipline):
    value = discipline.department.upper().strip()
    match = re.match(r"^(?:КАФЕДРА\s+)?([А-ЯЁ]+)\s*[-–—]?\s*(\d+)(?![А-ЯЁ\d])", value)
    return "".join(match.groups()) if match else value


def building_matches(building, requirement):
    aliases = {"A1 ГУК": "ГЗ", "E1 УЛК": "УЛК", "D1 ЭК": "Энергомашиностроение"}
    return aliases.get(building, building) == aliases.get(requirement, requirement)


def required_buildings(problem, lesson):
    """Каждое требование корпуса должно выполняться одновременно."""
    if not problem.academic_semester:
        return set()
    subject = problem.disciplines[lesson.discipline_id]
    groups = [problem.groups[gid] for gid in lesson.group_ids]
    courses = {g.course for g in groups}
    chair = department(subject)
    if chair == "ФН5":
        return {"Энергомашиностроение" if lesson.kind == LAB and re.match(r"^Э9(?:[-–]|$)", g.code)
                and g.course <= 3 else "ГЗ" for g in groups}
    if chair == "ФН4":
        if problem.academic_semester == 1 and lesson.kind == LAB:
            return {"ГЗ"}
        if problem.academic_semester == 2 and (
            lesson.kind == LECTURE and 1 in courses or lesson.kind == LAB and courses & {1, 2}
        ):
            return {"ГЗ"}
    if chair == "РК1" and lesson.kind == LAB:
        return {"УЛК"}
    return set()


def required_room_types(problem, lesson):
    chair = department(problem.disciplines[lesson.discipline_id])
    if chair == "ФН5":
        return {ROOM_LAB}
    if chair == "РК1" and lesson.kind == LAB:
        return {ROOM_COMPUTER}
    return {lesson.room_type}


def common_lab(problem, lesson):
    subject = problem.disciplines[lesson.discipline_id]
    return lesson.kind == LAB and (subject.university_wide or department(subject) in COMMON_LAB_DEPARTMENTS)


def academic_hours(problem, lesson):
    return problem.requests[lesson.request_id].academic_hours


def geometry_block(problem, lesson):
    subject = problem.disciplines[lesson.discipline_id]
    return (problem.academic_semester == 1 and department(subject) == "РК1"
            and "начертательн" in subject.name.casefold() and lesson.kind == LECTURE
            and academic_hours(problem, lesson) == 17
            and any(problem.groups[gid].course == 1 for gid in lesson.group_ids))


def joint_lab(problem, lesson):
    return common_lab(problem, lesson) and academic_hours(problem, lesson) == 34


def edge_lesson(problem, lesson):
    return geometry_block(problem, lesson) or (common_lab(problem, lesson) and academic_hours(problem, lesson) == 17)


def resource_keys(lesson, room=None):
    if room is not None:
        for section in room.occupied_sections:
            yield ("room", section)
    for teacher in lesson.teacher_ids:
        yield ("teacher", teacher)
    for gid in lesson.group_ids:
        yield ("group", gid)


def group_day_errors(day, *, allow_single_pair=False):
    attended = [i for i, value in enumerate(day) if value]
    if not attended:
        return ()
    errors = []
    count = len(attended)
    if count < 2 and not allow_single_pair:
        errors.append("в учебный день нужна минимум 2 пары")
    if count > 5 or count == 5 and day[attended[-1]] != 2:
        errors.append("разрешены 4 пары, пятая только по физвоспитанию")
    gaps = [pos for pos in range(attended[0] + 1, attended[-1]) if not day[pos]]
    if len(gaps) > 1 or any(2 not in (day[pos - 1], day[pos + 1])
                            or attended[-1] - attended[0] + 1 > 5 for pos in gaps):
        errors.append("окно внутри учебного дня")
    return tuple(errors)


def teacher_day_errors(day):
    attended = [i for i, value in enumerate(day) if value]
    if not attended:
        return ()
    errors = []
    if len(attended) > 4:
        errors.append("более 4 пар в день")
    if attended[-1] - attended[0] + 1 - len(attended) > 1:
        errors.append("более одного окна")
    return tuple(errors)


@lru_cache(maxsize=16)
def patterns(pairs, group, has_pe=False, *, allow_single_pair=False):
    values = range(3) if has_pe else range(2)
    days = product(values, repeat=pairs)
    if group:
        return tuple(day for day in days if not group_day_errors(day, allow_single_pair=allow_single_pair))
    return tuple(day for day in days if not teacher_day_errors(day))


def next_early_slots(grid):
    by_weekday = {grid.weekday(i): i for i in range(grid.n_days)}
    for late in range(grid.n_slots):
        if not grid.contains(late) or grid.time_at(late)[1] != "20:45":
            continue
        day, _ = grid.split(late)
        weekday = grid.weekday(day)
        next_day = by_weekday.get((weekday + 1) % 7)
        if next_day is None:
            continue
        for pair in range(grid.pairs):
            early = grid.slot(next_day, pair)
            if grid.contains(early) and grid.time_at(early)[0] == "08:30":
                yield late, early, weekday == 6


def ordered_request_lessons(problem):
    requests = defaultdict(list)
    for lesson in problem.lessons.values():
        requests[lesson.request_id].append(lesson.id)
    return requests


def input_issues(problem):
    if not problem.academic_semester:
        return []
    found = []
    for teacher in problem.teachers.values():
        if teacher.coordination_pending and problem.by_teacher.get(teacher.id):
            found.append(f"{teacher.name}: требуется согласование с другим подразделением")
    for request_ids in ordered_request_lessons(problem).values():
        lesson = problem.lessons[request_ids[0]]
        if joint_lab(problem, lesson) and (len(request_ids) != 2 or lesson.weeks not in (EVEN, ODD)):
            found.append(f"Для «{problem.describe(lesson.id)}» задайте две пары и одну чётность недели")
        if geometry_block(problem, lesson):
            if not problem.term_start:
                found.append(f"Для «{problem.describe(lesson.id)}» укажите начало семестра")
            if lesson.weeks in (EVEN, ODD) or len(request_ids) != 1:
                found.append(f"Для «{problem.describe(lesson.id)}» задайте одну пару каждую неделю")
    return found


class InstitutionalRules(HardConstraint):
    code, name = "ЖО-13", "Критерии учебного расписания"

    def slot_ok(self, problem, lesson, slot):
        if not problem.grid.contains(slot):
            return False
        day, _ = problem.grid.split(slot)
        groups = [problem.groups[gid] for gid in lesson.group_ids]
        if any((blocked_day is None or blocked_day == day) and WEEK_MASK[weeks] & lesson.mask
               for g in groups for blocked_day, weeks in g.unavailable):
            return False
        if problem.academic_semester and (
            problem.grid.weekday(day) == 5 or any(g.course == 1 for g in groups)
        ):
            return problem.grid.time_at(slot)[0] <= "17:35"
        return True

    def room_ok(self, problem, lesson, room):
        if any(not building_matches(room.building, target) for target in required_buildings(problem, lesson)):
            return False
        if problem.academic_semester and common_lab(problem, lesson):
            chair = department(problem.disciplines[lesson.discipline_id])
            if chair and department(room) != chair:
                return False
        minimums = problem.requests[lesson.request_id].equipment
        if any(room.equipment.get(item, 0) < count for item, count in minimums.items()):
            return False
        return (ROOM_COMPUTER not in problem.room_types_for(lesson)
                or not problem.academic_semester and not room.uses
                or room.equipment.get("Компьютер", 0) + room.equipment.get("Ноутбук", 0) >= lesson.size)

    def violations(self, problem, placement):
        errors = []
        days = defaultdict(list)
        occupancy = defaultdict(set)
        for lid, (slot, rid) in placement.items():
            lesson = problem.lessons.get(lid)
            room = problem.rooms.get(rid)
            if lesson is None or room is None:
                continue
            if not self.slot_ok(problem, lesson, slot):
                errors.append(Violation(self.code, f"{problem.describe(lid)}: время недоступно группе", (lid,)))
            if not self.room_ok(problem, lesson, room):
                errors.append(Violation(self.code, f"{problem.describe(lid)}: корпус или оборудование {room.name} не подходят", (lid,)))
            if not problem.academic_semester:
                continue
            day, pair = problem.grid.split(slot)
            for bit in (0, 1):
                if not lesson.mask & (1 << bit):
                    continue
                for role, entity in resource_keys(lesson):
                    days[role, entity, day, bit].append((pair, lid, room.building))
                    occupancy[role, entity, slot].add(bit)
        if not problem.academic_semester:
            return errors
        for (role, entity, day, bit), meetings in days.items():
            meetings.sort()
            group = role == "group"
            name = problem.groups[entity].code if group else problem.teachers[entity].name
            week = ("чётная", "нечётная")[bit]
            context = f"{name}, {problem.grid.days[day]}, {week} неделя"
            li = tuple(lid for _, lid, _ in meetings)
            pattern = [0] * problem.grid.pairs
            for pair, lid, _ in meetings:
                subject = problem.disciplines[problem.lessons[lid].discipline_id]
                pattern[pair] = 2 if group and subject.physical_education else 1
            issues = list(group_day_errors(pattern, allow_single_pair=problem.allow_single_group_pair)
                          if group else teacher_day_errors(pattern))
            limit = 1 if group else problem.teachers[entity].building_changes
            if sum(a[2] != b[2] for a, b in zip(meetings, meetings[1:])) > limit:
                issues.append(f"переходов между корпусами больше {limit}")
            if group:
                if sum(problem.lessons[lid].kind == LECTURE for lid in li) > 2:
                    issues.append("более двух лекций в день")
                for a, b, c in zip(meetings, meetings[1:], meetings[2:]):
                    if a[0]+1 == b[0] and b[0]+1 == c[0] and len({
                        problem.lessons[value[1]].discipline_id for value in (a, b, c)
                    }) == 1:
                        issues.append("три пары подряд по одной дисциплине")
                        break
                for i, lid in enumerate(li):
                    lesson = problem.lessons[lid]
                    if edge_lesson(problem, lesson) and i not in (0, len(li) - 1):
                        issues.append("блочное занятие должно стоять первой или последней парой")
                    if geometry_block(problem, lesson) and sum(
                        not edge_lesson(problem, problem.lessons[other]) for other in li
                    ) != 2:
                        issues.append("к начертательной геометрии нужны две полноценные пары")
            errors.extend(Violation(self.code, f"{context}: {issue}", li) for issue in dict.fromkeys(issues))
        for late, early, changes_week in next_early_slots(problem.grid):
            for role, entities in (("group", problem.groups), ("teacher", problem.teachers)):
                for entity in entities:
                    if any((bit ^ changes_week) in occupancy.get((role, entity, early), ())
                           for bit in occupancy.get((role, entity, late), ())):
                        name = problem.groups[entity].code if role == "group" else problem.teachers[entity].name
                        errors.append(Violation(self.code, f"{name}: пара в 08:30 после занятия до 20:45"))
        for ids in ordered_request_lessons(problem).values():
            if len(ids) != 2 or not joint_lab(problem, problem.lessons[ids[0]]) or not all(i in placement for i in ids):
                continue
            a, b = (placement[i][0] for i in ids)
            if abs(a - b) != 1 or a // problem.grid.pairs != b // problem.grid.pairs:
                errors.append(Violation(self.code, f"{problem.describe(ids[0])}: лабораторные пары должны идти подряд", tuple(ids)))
        return errors
