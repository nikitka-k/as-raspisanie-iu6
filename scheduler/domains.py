"""Пары и аудитории, допустимые до расстановки занятий."""
from collections import defaultdict

from .model import EVEN, ODD, WEEK_MASK


def eligible_domains(problem, hard):
    for lid, lesson in problem.lessons.items():
        slots = [slot for slot in range(problem.grid.n_slots)
                 if all(rule.slot_ok(problem, lesson, slot) for rule in hard)]
        rooms = [room for room in problem.rooms.values()
                 if all(rule.room_ok(problem, lesson, room) for rule in hard)]
        yield lid, lesson, slots, rooms


def prune_days_without_companion(problem, slots):
    """Исключить пары без второго занятия группы в тот же день и чётность.

    Любая допустимая расстановка содержит такую вторую пару в другом слоте.
    После исключения пары повторно проверяются занятия, которым она могла
    служить второй парой. Прочие конфликты проверяет решатель.
    """
    if not problem.academic_semester or problem.allow_single_group_pair:
        return slots, {}

    active = {lid: set(values) for lid, values in slots.items()}
    memberships = {
        lid: [(gid, week) for gid in lesson.group_ids for week in (EVEN, ODD)
              if lesson.mask & WEEK_MASK[week]]
        for lid, lesson in problem.lessons.items()
    }
    days = problem.grid.pairs
    causes = defaultdict(set)
    while True:
        group_day = defaultdict(set)
        for lid, values in active.items():
            for slot in values:
                for gid, week in memberships[lid]:
                    group_day[gid, week, slot // days].add((lid, slot))

        rejected = defaultdict(set)
        for lid, values in active.items():
            for slot in values:
                day = slot // days
                for gid, week in memberships[lid]:
                    if not any(other != lid and pair != slot for other, pair in group_day[gid, week, day]):
                        rejected[lid].add(slot)
                        causes[lid].add((gid, week, day))
        if not rejected:
            break
        for lid, values in rejected.items():
            active[lid].difference_update(values)
    return active, {lid: sorted(why) for lid, why in causes.items() if not active[lid]}
