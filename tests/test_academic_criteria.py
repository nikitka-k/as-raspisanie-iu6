from datetime import date

import pytest

from scheduler import precheck, validate
from scheduler.domains import prune_days_without_companion
from scheduler.institution import InstitutionalRules, group_day_errors, teacher_day_errors
from scheduler.model import (EVEN, ODD, PRACTICE, PREF_AVOID, PREF_PREFERRED, ROOM_COMPUTER, ROOM_LAB, Discipline,
                             Group, LoadRequest, Preference, Problem, Room, Teacher, TimeGrid)
from web.exports import calendar


def test_exact_solver_checks_parity_shared_teachers_and_inventory():
    pytest.importorskip("ortools")
    from scheduler.institution_solver import solve_institution

    problem = Problem(
        TimeGrid(days=("Пн", "Вт"), pairs=2),
        [Group(1, "ИУ6-61Б", 23, military_day=0)], [Teacher(1, "А"), Teacher(2, "Б")],
        [Room(1, "Класс", "A1 ГУК", 30, ROOM_LAB, (ROOM_COMPUTER, ROOM_LAB),
              {"Компьютер": 23, "Проектор": 1}),
         Room(2, "Малый класс", "A1 ГУК", 35, ROOM_LAB, (ROOM_COMPUTER, ROOM_LAB),
              {"Компьютер": 22, "Проектор": 1})],
        [Discipline(1, "Программирование"), Discipline(2, "Сети")],
        [LoadRequest(i, 1, subject, PRACTICE, (1,), weeks=week, room_type=ROOM_COMPUTER,
                     equipment={"Проектор": 1}, co_teacher_ids=(2,))
         for i, (subject, week) in enumerate(((1, ODD), (2, ODD), (1, EVEN), (2, EVEN)), 1)],
        academic_semester=2,
    )
    assert not precheck(problem)
    result = solve_institution(problem, time_limit=5)
    assert result.feasible and not validate(problem, result.placement)
    assert set(result.placement.values()) == {(2, 1), (3, 1)}
    assert {v.code for v in validate(problem, {i: (2, 1) for i in problem.lessons})} >= {"ЖО-1"}
    assert not InstitutionalRules().room_ok(problem, problem.lessons[1], problem.rooms[2])


def test_daily_patterns_apply_pe_exception_and_teacher_gap_limit():
    assert not group_day_errors((1, 0, 2, 1, 1))
    assert group_day_errors((1, 0, 2, 0, 1))
    assert not group_day_errors((1, 1, 1, 1, 2))
    assert group_day_errors((1, 2, 1, 1, 1))
    assert group_day_errors((0, 0, 1))
    assert not teacher_day_errors((1, 1, 0, 1, 1))
    assert teacher_day_errors((1, 0, 0, 1))
    assert teacher_day_errors((1, 1, 1, 1, 1))


def test_group_day_pruning_respects_parity_and_preserves_a_valid_pair():
    problem = Problem(
        TimeGrid(days=("Пн", "Вт"), pairs=2),
        [Group(1, "ИУ6-61Б", 20), Group(2, "ИУ6-62Б", 20)],
        [Teacher(1, "А"), Teacher(2, "Б")], [Room(1, "101", "ГЗ", 30)], [Discipline(1, "Математика")],
        [LoadRequest(1, 1, 1, PRACTICE, (1,)), LoadRequest(2, 1, 1, PRACTICE, (1,), weeks=ODD),
         LoadRequest(3, 2, 1, PRACTICE, (1,), weeks=EVEN),
         LoadRequest(4, 1, 1, PRACTICE, (2,), per_week=2)],
        [Preference(1, 1, PREF_PREFERRED, {"slots": [(0, 0), (0, 1)]}, 3, True, True),
         Preference(2, 2, PREF_PREFERRED, {"slots": [(1, 0), (1, 1)]}, 3, True, True)],
        academic_semester=2,
    )
    initial = {1: [0, 1], 2: [0, 1], 3: [2, 3], 4: [0, 1], 5: [0, 1]}
    slots, reasons = prune_days_without_companion(problem, initial)
    assert reasons[1] == [(1, EVEN, 0)]
    assert slots == {1: set(), 2: set(), 3: set(), 4: {0, 1}, 5: {0, 1}}
    assert initial[1] == [0, 1]
    assert any(issue.code == "ДАННЫЕ-9" and "ИУ6-61Б" in issue.message for issue in precheck(problem))

    pytest.importorskip("ortools")
    from scheduler.constraints import default_hard
    from scheduler.institution_solver import solve_institution

    result = solve_institution(problem, time_limit=5, partial=True)
    assert result.stopped_by == "optimal" and set(result.placement) == {4, 5}
    checks = [rule for rule in default_hard() if rule.code != "ЖО-6"]
    assert not validate(problem, result.placement, checks)
    problem.allow_single_group_pair = True
    assert prune_days_without_companion(problem, initial) == (initial, {})


def test_flexible_preferred_hours_preserve_workload_and_hard_unavailability():
    pytest.importorskip("ortools")
    from scheduler.institution_solver import solve_institution

    problem = Problem(
        TimeGrid(days=("Пн",), pairs=3), [Group(1, "ИУ6-61Б", 20)], [Teacher(1, "А")],
        [Room(1, "101", "ГЗ", 30)], [Discipline(1, "Математика")],
        [LoadRequest(1, 1, 1, PRACTICE, (1,), per_week=2)],
        [Preference(1, 1, PREF_PREFERRED, {"slots": [(0, 0)]}, 3, True, True, flexible_time=True),
         Preference(2, 1, PREF_AVOID, {"slots": [(0, 2)]}, 3, True, True, flexible_time=True)],
        academic_semester=2,
    )
    assert not precheck(problem)
    assert problem.blocked[1] == {2}
    result = solve_institution(problem, time_limit=5)
    assert result.feasible and not validate(problem, result.placement)
    assert set(result.placement.values()) == {(0, 1), (1, 1)}
    assert sum(len(problem.preferred_time_exceptions(problem.lessons[lid], slot))
               for lid, (slot, _) in result.placement.items()) == 1


def test_calendar_only_generates_events_during_the_block():
    event = {"day": 0, "weeks": "every", "id": 1, "times": ("08:30", "10:00"),
             "subject": "Геометрия", "room": "ГЗ", "kind": "Лекция", "details": "Тест",
             "block_start": "2027-02-01", "period_start": "2027-02-08", "period_end": "2027-02-22"}
    result = calendar([event], 1, date(2027, 2, 1), date(2027, 4, 1), date(2027, 2, 1))
    assert result.count(b"BEGIN:VEVENT") == 3
    assert b"DTSTART:20270208T053000Z" in result and b"DTSTART:20270222T053000Z" in result


def test_joined_room_reserves_its_sections_only_during_attended_weeks():
    from dataclasses import replace

    from scheduler.constraints.hard import RoomBusy
    from scheduler.state import State

    pytest.importorskip("ortools")
    from scheduler.institution_solver import solve_institution

    grid = TimeGrid(days=("Пн",), pairs=1)
    groups = [Group(1, "Большая группа", 30), Group(2, "Малая группа", 18)]
    teachers = [Teacher(1, "А"), Teacher(2, "Б")]
    rooms = [Room(1, "805.1", "ГЗ", 20), Room(2, "805.2", "ГЗ", 20),
             Room(3, "805", "ГЗ", 40, sections=("805.1", "805.2"))]
    disciplines = [Discipline(1, "Математика")]
    requests = [LoadRequest(1, 1, 1, PRACTICE, (1,), weeks=ODD),
                LoadRequest(2, 2, 1, PRACTICE, (2,), weeks=ODD)]
    problem = Problem(grid, groups, teachers, rooms, disciplines, requests,
                      academic_semester=2, allow_single_group_pair=True)
    state = State(problem)
    state.place(1, 0, 3)
    busy = RoomBusy()
    assert busy.room_blockers(state, problem.lessons[2], 0, 1) == [1]
    assert busy.room_blockers(state, problem.lessons[2], 0, 3) == [1]
    state.remove(1)
    assert not busy.room_blockers(state, problem.lessons[2], 0, 2)

    assert not validate(problem, {1: (0, 1), 2: (0, 2)}, [busy])
    assert [violation.code for violation in validate(problem, {1: (0, 3), 2: (0, 2)})] == ["ЖО-3"]
    assert solve_institution(problem, time_limit=5).stopped_by == "infeasible"

    requests[1] = replace(requests[1], weeks=EVEN)
    alternate = Problem(grid, groups, teachers, rooms, disciplines, requests,
                        academic_semester=2, allow_single_group_pair=True)
    result = solve_institution(alternate, time_limit=5)
    assert result.feasible and not validate(alternate, result.placement)


def test_laptops_count_towards_computer_room_requirement():
    problem = Problem(
        TimeGrid(days=("Пн",), pairs=1), [Group(1, "15 студентов", 15), Group(2, "16 студентов", 16)],
        [Teacher(1, "А")], [Room(1, "302", "В7", 18, ROOM_COMPUTER, equipment={"Ноутбук": 15})],
        [Discipline(1, "Программирование")],
        [LoadRequest(i, 1, 1, PRACTICE, (i,), room_type=ROOM_COMPUTER) for i in (1, 2)],
        academic_semester=2, allow_single_group_pair=True,
    )
    rules = InstitutionalRules()
    assert rules.room_ok(problem, problem.lessons[1], problem.rooms[1])
    assert not rules.room_ok(problem, problem.lessons[2], problem.rooms[1])


def test_masters_preferences_use_weekday_evenings_and_saturday():
    pytest.importorskip("ortools")
    from scheduler import quality_report
    from scheduler.institution_solver import solve_institution

    problem = Problem(
        TimeGrid(days=("Пн", "Вт", "Ср", "Сб"), pairs=2, weekdays=(0, 1, 2, 5),
                 times=(("15:55", "17:25"), ("17:35", "19:05"))),
        [Group(1, "ИУ6-21М", 20)], [Teacher(1, "А")], [Room(1, "101", "ГЗ", 30)],
        [Discipline(1, "Математика")],
        [LoadRequest(1, 1, 1, PRACTICE, (1,)), LoadRequest(2, 1, 1, PRACTICE, (1,)),
         LoadRequest(3, 1, 1, PRACTICE, (1,), weeks=EVEN),
         LoadRequest(4, 1, 1, PRACTICE, (1,), weeks=ODD),
         LoadRequest(5, 1, 1, PRACTICE, (1,), weeks=ODD)],
        academic_semester=2, allow_single_group_pair=True,
    )
    weights = {"МО-12": 6, "МО-13": 9}
    earlier = {1: (0, 1), 2: (1, 1), 3: (2, 1), 4: (3, 1), 5: (4, 1)}
    report = quality_report(problem, earlier, weights)
    assert report["feasible"]
    assert {row["code"]: row["units"] for row in report["soft"] if row["code"] in weights} == {
        "МО-12": 3, "МО-13": 7,
    }
    result = solve_institution(problem, weights=weights, time_limit=5, initial_placement=earlier)
    assert result.feasible and not validate(problem, result.placement)
    assert any(problem.grid.weekday(problem.grid.split(slot)[0]) == 5 for slot, _ in result.placement.values())
    improved = quality_report(problem, result.placement, weights)
    assert {row["code"]: row["units"] for row in improved["soft"] if row["code"] in weights}["МО-12"] < 3


def test_preferred_room_fund_applies_to_courses_from_other_departments():
    pytest.importorskip("ortools")
    from scheduler.institution_solver import solve_institution

    problem = Problem(
        TimeGrid(days=("Пн",), pairs=1), [Group(1, "ИУ6-21Б", 20)], [Teacher(1, "А")],
        [Room(1, "101", "ГЗ", 30, department="ИУ6"), Room(2, "419", "В7", 50),
         Room(3, "102", "ГЗ", 40, department="Другая кафедра")],
        [Discipline(1, "Математика", department="Другая кафедра")],
        [LoadRequest(1, 1, 1, PRACTICE, (1,))],
        academic_semester=2, allow_single_group_pair=True,
    )
    result = solve_institution(problem, time_limit=5, prefer_department="ИУ6", preferred_locations={("В7", "419")})
    assert result.feasible and result.placement[1][1] in (1, 2)
