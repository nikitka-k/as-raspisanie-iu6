"""Точный решатель для режима с критериями учебных дней."""
from collections import defaultdict
from threading import Event, Thread
from time import monotonic

from .constraints import EquipmentWish, MastersEvening, MastersStudyDays, default_hard, default_soft
from .domains import eligible_domains, prune_days_without_companion
from .institution import (department, edge_lesson, geometry_block, joint_lab, next_early_slots,
                          ordered_request_lessons, patterns, resource_keys)
from .model import (LECTURE, PREF_AVOID, PREF_FREE_DAY, PREF_MAX_PER_DAY, PREF_NO_GAPS,
                    PREF_PREFERRED, PREF_ROOM)
from .report import quality_report
from .solver import SolveResult
from .validator import validate


def _building_transitions(building_count, limit):
    def state(building, count):
        return count * building_count + building
    transitions = [(0, 0, 0)] + [(0, b, state(b, 0)) for b in range(1, building_count + 1)]
    for count in range(limit + 1):
        for old in range(1, building_count + 1):
            current = state(old, count)
            transitions.extend([(current, 0, current), (current, old, current)])
            if count < limit:
                transitions.extend((current, new, state(new, count + 1))
                                   for new in range(1, building_count + 1) if new != old)
    return list(range(1 + building_count * (limit + 1))), transitions


def _has_gap(pattern):
    busy = [i for i, value in enumerate(pattern) if value]
    return int(bool(busy) and busy[-1] - busy[0] + 1 > len(busy))


def solve_institution(problem, *, weights=None, seed=1, time_limit=45, stop_event=None, partial=False,
                      prefer_department="", preferred_locations=(), initial_placement=None):
    from ortools.sat.python import cp_model

    started = monotonic()
    weights = {rule.code: rule.weight for rule in default_soft(weights)}
    m = cp_model.CpModel()
    grid = problem.grid
    hard = default_hard()
    buildings = {name: i for i, name in enumerate(sorted({r.building for r in problem.rooms.values()}), 1)}
    by_slot = defaultdict(list)
    by_day = defaultdict(set)
    locations = defaultdict(list)
    times = {}
    assigned = {}
    penalties = []
    daily_counts = {}
    daily_gaps = {}
    single_group_days = []
    room_uses = defaultdict(list)
    external_use = []
    preferred_time_exceptions = []
    preferred_locations = set(preferred_locations)
    masters_groups = {gid for gid, group in problem.groups.items() if group.is_masters}
    evening_cost = round(weights["МО-12"] * 10)
    study_day_cost = round(weights["МО-13"] * 10)
    initial_placement = initial_placement or {}
    flexible_teachers = {pref.teacher_id for pref in problem.preferences if pref.flexible_time}
    time_weights = {PREF_PREFERRED: weights.get("МО-1", 3), PREF_AVOID: weights.get("МО-2", 5),
                    PREF_FREE_DAY: weights.get("МО-3", 8)}
    domains = {lid: (slots, rooms) for lid, _, slots, rooms in eligible_domains(problem, hard)}
    possible, _ = prune_days_without_companion(
        problem, {lid: slots if rooms else [] for lid, (slots, rooms) in domains.items()},
    )
    for lid, lesson in problem.lessons.items():
        _, compatible = domains[lid]
        chair = prefer_department or department(problem.disciplines[lesson.discipline_id])
        time_preferences = [
            (problem.pref_slots[pref.id], kind == PREF_PREFERRED, round(weight * pref.priority * 10))
            for teacher in lesson.teacher_ids for kind, weight in time_weights.items()
            for pref in problem.soft_prefs(teacher, kind) if not pref.flexible_time
        ]
        room_preferences = [pref for teacher in lesson.teacher_ids for pref in problem.soft_prefs(teacher, PREF_ROOM)]
        room_options = []
        for room in compatible:
            cost = round(weights["МО-11"] * len(EquipmentWish.missing(problem, lesson, room)) * 10)
            cost += sum(round(weights["МО-6"] * pref.priority * 10) for pref in room_preferences
                        if room.id not in pref.params.get("rooms", ()) and room.building not in pref.params.get("buildings", ()))
            external = ((chair or preferred_locations) and (room.building, room.name) not in preferred_locations
                        and (not chair or department(room) != chair))
            room_options.append((room, cost, external, tuple(resource_keys(lesson, room))))
        bits = [bit for bit in (0, 1) if lesson.mask & (1 << bit)]
        early_cost = evening_cost * len(masters_groups.intersection(lesson.group_ids))
        hint = initial_placement.get(lid)
        for slot in sorted(possible[lid]):
            day, _ = grid.split(slot)
            exception_count = len(problem.preferred_time_exceptions(lesson, slot))
            time_cost = sum(weight for preferred_slots, required_match, weight in time_preferences
                            if (slot in preferred_slots) != required_match)
            if early_cost and MastersEvening.earlier_than_evening(grid, slot):
                time_cost += early_cost
            for room, room_cost, external, resources in room_options:
                selected = m.new_bool_var(f"место_{lid}_{slot}_{room.id}")
                locations[lid].append((slot, room.id, selected))
                if exception_count:
                    preferred_time_exceptions.append(exception_count * selected)
                if hint == (slot, room.id):
                    m.add_hint(selected, 1)
                if external:
                    room_uses[room.id].append(selected)
                    external_use.append(selected)
                for bit in bits:
                    for role, entity in resources:
                        by_slot[role, entity, slot, bit].append((lesson, room, selected))
                        if role != "room":
                            by_day[role, entity, day, bit].add(slot)
                value = time_cost + room_cost
                if value:
                    penalties.append((value, selected))
        choices = locations[lid]
        yes = assigned[lid] = m.new_bool_var(f"занятие_{lid}")
        m.add(sum(selected for _, _, selected in choices) == yes)
        if not partial or lesson.pinned:
            m.add(yes == 1)
        time = times[lid] = m.new_int_var(-1, grid.n_slots - 1, f"пара_{lid}")
        m.add(time == sum((slot + 1) * selected for slot, _, selected in choices) - 1)

    for entries in by_slot.values():
        if len(entries) > 1:
            m.add_at_most_one(x for _, _, x in entries)
    occupied = {}
    for role, entity, day, bit in by_day:
        group = role == "group"
        day_slots = [grid.slot(day, pair) for pair in range(grid.pairs)]
        daily_entries = [by_slot[role, entity, slot, bit] for slot in day_slots]
        present = []
        layout = []
        travel = []
        for slot, entries in zip(day_slots, daily_entries):
            busy = occupied[role, entity, slot, bit] = m.new_bool_var(f"занят_{role}_{entity}_{slot}_{bit}")
            m.add(busy == sum(x for _, _, x in entries))
            present.append(busy)
            code = m.new_int_var(0, 2 if group else 1, f"вид_{role}_{entity}_{slot}_{bit}")
            m.add(code == sum((2 if group and problem.disciplines[l.discipline_id].physical_education else 1) * x
                              for l, _, x in entries))
            layout.append(code)
            if len(buildings) > 1:
                building = m.new_int_var(0, len(buildings), f"корпус_{role}_{entity}_{slot}_{bit}")
                m.add(building == sum(buildings[r.building] * x for _, r, x in entries))
                travel.append(building)
        has_pe = group and any(problem.disciplines[l.discipline_id].physical_education
                              for entries in daily_entries for l, _, _ in entries)
        alone_allowed = group and problem.allow_single_group_pair
        allowed = patterns(grid.pairs, group, has_pe, allow_single_pair=alone_allowed)
        if group or problem.soft_prefs(entity, PREF_NO_GAPS):
            gaps = daily_gaps[role, entity, day, bit] = m.new_bool_var(f"окно_{role}_{entity}_{day}_{bit}")
            m.add_allowed_assignments([*layout, gaps], [(*pattern, _has_gap(pattern)) for pattern in allowed])
        else:
            m.add_allowed_assignments(layout, allowed)
        limit = 1 if group else problem.teachers[entity].building_changes
        if travel:
            finals, transitions = _building_transitions(len(buildings), limit)
            m.add_automaton(travel, 0, finals, transitions)
        if group and len(buildings) > 1:
            one_building = m.new_int_var(0, len(buildings), f"корпус_группы_{entity}_{day}_{bit}")
            moved = m.new_bool_var(f"переход_группы_{entity}_{day}_{bit}")
            for busy, location in zip(present, travel):
                m.add(location == one_building).only_enforce_if([busy, moved.Not()])
            importance = 2 if problem.groups[entity].course == 1 else 1
            penalties.append((round(weights.get("МО-10", 1) * 10 * importance), moved))
        if not group:
            m.add(sum(present) <= min(4, problem.teacher_max_day.get(entity, 4)))
            if problem.soft_prefs(entity, PREF_MAX_PER_DAY):
                count = daily_counts[entity, day, bit] = m.new_int_var(0, 4, f"число_пар_{entity}_{day}_{bit}")
                m.add(count == sum(present))
            continue
        m.add(sum(present) <= problem.max_group_per_day)
        if alone_allowed:
            single = m.new_bool_var(f"одна_пара_{entity}_{day}_{bit}")
            m.add(sum(present) == 1).only_enforce_if(single)
            m.add(sum(present) != 1).only_enforce_if(single.Not())
            single_group_days.append(single)
        m.add(sum(x for entries in daily_entries for l, _, x in entries if l.kind == LECTURE) <= 2)
        for i in range(grid.pairs - 2):
            window = daily_entries[i:i + 3]
            disciplines = set.intersection(*({l.discipline_id for l, _, _ in entries} for entries in window))
            for discipline in disciplines:
                m.add(sum(x for entries in window for l, _, x in entries if l.discipline_id == discipline) <= 2)
        for i, entries in enumerate(daily_entries):
            ends = [x for l, _, x in entries if edge_lesson(problem, l)]
            if 0 < i < grid.pairs - 1 and ends:
                for left in present[:i]:
                    for right in present[i + 1:]:
                        m.add(left + right + sum(ends) <= 2)
            for l, _, x in entries:
                if geometry_block(problem, l):
                    m.add(sum(y for others in daily_entries for other, _, y in others
                              if not edge_lesson(problem, other)) == 2).only_enforce_if(x)

    for late, early, switch_week in next_early_slots(grid):
        for role, entities in (("group", problem.groups), ("teacher", problem.teachers)):
            for entity in entities:
                for bit in (0, 1):
                    a = occupied.get((role, entity, late, bit))
                    b = occupied.get((role, entity, early, bit ^ switch_week))
                    if a is not None and b is not None:
                        m.add(a + b <= 1)

    for ids in ordered_request_lessons(problem).values():
        if len(ids) != 2 or not joint_lab(problem, problem.lessons[ids[0]]):
            continue
        first, second = ids
        allowed = [(x, y) for x in range(grid.n_slots) for y in (x - 1, x + 1)
                   if 0 <= y < grid.n_slots and x // grid.pairs == y // grid.pairs]
        m.add_allowed_assignments([times[first], times[second]], [*allowed, (-1, -1)] if partial else allowed)

    for teacher in problem.teachers:
        for day in range(grid.n_days):
            both = [daily_gaps.get(("teacher", teacher, day, bit), 0) for bit in (0, 1)]
            for pref in problem.soft_prefs(teacher, PREF_NO_GAPS):
                gap = m.new_bool_var(f"лишнее_окно_{pref.id}_{day}")
                m.add_max_equality(gap, both)
                penalties.append((round(weights.get("МО-5", 3) * pref.priority * 10), gap))
            counts = [daily_counts.get((teacher, day, bit), 0) for bit in (0, 1)]
            for pref in problem.soft_prefs(teacher, PREF_MAX_PER_DAY):
                excess = m.new_int_var(0, 4, f"лишние_пары_{pref.id}_{day}")
                m.add_max_equality(excess, [0, *(count - pref.params["n"] for count in counts)])
                penalties.append((round(weights.get("МО-4", 4) * pref.priority * 10), excess))
    for group in problem.groups:
        for day in range(grid.n_days):
            gap = m.new_bool_var(f"окно_группы_{group}_{day}")
            m.add_max_equality(gap, [daily_gaps.get(("group", group, day, bit), 0) for bit in (0, 1)])
            penalties.append((round(weights.get("МО-7", 4) * 10), gap))

    if study_day_cost:
        for gid in sorted(masters_groups):
            weekdays = []
            saturday = None
            attendance = []
            for day in range(grid.n_days):
                taken = [occupied[key] for pair in range(grid.pairs) for bit in (0, 1)
                         if (key := ("group", gid, grid.slot(day, pair), bit)) in occupied]
                if not taken:
                    continue
                study_day = m.new_bool_var(f"учебный_день_магистратуры_{gid}_{day}")
                m.add_max_equality(study_day, taken)
                attendance.append(study_day)
                if grid.weekday(day) < 5:
                    weekdays.append(study_day)
                    penalties.append((study_day_cost, study_day))
                elif grid.weekday(day) == 5:
                    saturday = study_day
            if len(weekdays) > MastersStudyDays.weekday_target:
                extra = m.new_int_var(0, len(weekdays) - MastersStudyDays.weekday_target, f"лишние_дни_{gid}")
                m.add_max_equality(extra, [0, sum(weekdays) - MastersStudyDays.weekday_target])
                penalties.append((study_day_cost * MastersStudyDays.excess_day_cost, extra))
            if attendance and any(grid.weekday(day) == 5 for day in range(grid.n_days)):
                active = m.new_bool_var(f"есть_занятия_магистратуры_{gid}")
                m.add_max_equality(active, attendance)
                penalties.append((study_day_cost, active if saturday is None else active - saturday))

    limit = grid.n_slots
    for discipline, group in problem.dg_with_lecture:
        ids = problem.by_dg[discipline, group]
        early_practice = defaultdict(list)
        for bit in (1, 2):
            lectures = [i for i in ids if problem.lessons[i].kind == LECTURE and problem.lessons[i].mask & bit]
            practice = [i for i in ids if problem.lessons[i].kind != LECTURE and problem.lessons[i].mask & bit]
            if not lectures or not practice:
                continue
            slots = []
            for i in lectures:
                slot = m.new_int_var(0, limit, f"лекция_{discipline}_{group}_{i}_{bit}")
                m.add(slot == times[i] + (limit + 1) * (1 - assigned[i]))
                slots.append(slot)
            first = m.new_int_var(0, limit, f"первая_лекция_{discipline}_{group}_{bit}")
            m.add_min_equality(first, slots)
            any_lecture = m.new_bool_var(f"есть_лекция_{discipline}_{group}_{bit}")
            m.add_max_equality(any_lecture, [assigned[i] for i in lectures])
            for i in practice:
                out_of_order = m.new_bool_var(f"ранняя_практика_{discipline}_{group}_{i}_{bit}")
                m.add(times[i] >= first).only_enforce_if([assigned[i], out_of_order.Not(), any_lecture])
                early_practice[i].append(out_of_order)
        for i, violations in early_practice.items():
            any_violation = m.new_bool_var(f"порядок_{discipline}_{group}_{i}")
            m.add_max_equality(any_violation, violations)
            penalties.append((round(weights.get("МО-9", 8) * 10), any_violation))

    preference_bound = sum(weight * 4 for weight, _ in penalties) + len(room_uses)
    penalty = sum(weight * met for weight, met in penalties)
    for rid, choices in room_uses.items():
        used = m.new_bool_var(f"внешняя_аудитория_{rid}")
        m.add_max_equality(used, choices)
        penalty += used
    penalty += (preference_bound + 1) * sum(external_use)
    singleton_weight = (preference_bound + 1) * (1 + len(assigned))
    penalty += singleton_weight * sum(single_group_days)
    exception_weight = singleton_weight * (1 + len(single_group_days))
    penalty += exception_weight * sum(preferred_time_exceptions)
    if partial:
        max_exceptions = sum(len(flexible_teachers.intersection(lesson.teacher_ids)) for lesson in problem.lessons.values())
        count_weight = exception_weight * (1 + max_exceptions)
        m.maximize(count_weight * sum(assigned.values()) - penalty)
    else:
        m.minimize(penalty)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.random_seed = seed
    solver.parameters.num_search_workers = 4
    done = Event()

    def monitor():
        while not done.wait(0.15):
            if stop_event.is_set():
                solver.stop_search()
                return

    thread = Thread(target=monitor, daemon=True) if stop_event is not None else None
    if thread:
        thread.start()
    try:
        status = solver.solve(m)
    finally:
        done.set()
        if thread:
            thread.join()
    placed = {}
    found = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    if found:
        for lid, variants in locations.items():
            for slot, rid, selected in variants:
                if solver.boolean_value(selected):
                    placed[lid] = slot, rid
                    break
    unplaced = [lid for lid in problem.lessons if lid not in placed]
    checked = [rule for rule in hard if not partial or rule.code != "ЖО-6"]
    violations = validate(problem, placed, checked) if found else []
    score = quality_report(problem, placed, weights)["F"] if found else 0
    reason = "stop" if stop_event is not None and stop_event.is_set() else status.name.lower()
    return SolveResult(placed, not unplaced, found and not violations, unplaced, score, score,
                       0, 0, 0, monotonic() - started, reason, violations)
