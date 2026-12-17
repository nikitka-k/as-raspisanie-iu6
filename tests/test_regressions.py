import collections
import threading

import pytest

from scheduler import Solver, precheck, quality_report, validate
from scheduler.model import (EVEN, LECTURE, ODD, PRACTICE, Discipline, Group, LoadRequest,
                             Preference, Problem, Room, Teacher, TimeGrid)
from scheduler.testdata import dataset_n2


def make_problem(requests, **kwargs):
    return Problem(
        kwargs.pop("grid", TimeGrid(days=("Пн",), pairs=2)),
        [Group(1, "Г-1", 25)], [Teacher(1, "Преподаватель")], [Room(1, "101", "А", 25)],
        [Discipline(1, "Математика")], requests, **kwargs,
    )


def test_single_movable_lesson():
    problem = make_problem([LoadRequest(1, 1, 1, PRACTICE, (1,))])
    result = Solver(problem, seed=0).solve(time_limit=None, max_iterations=100)
    assert result.feasible and result.iterations == 100
    assert not validate(problem, result.placement)


def test_out_of_bounds_and_invalid_placement_reported():
    problem = make_problem([LoadRequest(1, 1, 1, PRACTICE, (1,), 2)], max_group_per_day=1)
    assert {v.code for v in validate(problem, {1: (999, 1), 2: (999, 1)})} == {"ЖО-9"}
    assert {"ЖО-6", "ЖО-9"} <= {v.code for v in validate(problem, {1: "broken", 2: (0, 1)})}
    rejected = {1: (0, 1), 2: (1, 999)}
    assert {v.code for v in validate(problem, rejected)} >= {"ЖО-9"}
    report = quality_report(problem, rejected)
    assert not report["feasible"] and report["placed"] == 1 and report["hard_violations"]["ЖО-9"] == 1


@pytest.mark.parametrize("options", [{"max_iterations": -1}, {"time_limit": 0}, {"t_start": float("nan")}])
def test_invalid_solver_settings(options):
    problem = make_problem([LoadRequest(1, 1, 1, PRACTICE, (1,))])
    with pytest.raises(ValueError):
        Solver(problem).solve(**options)


@pytest.mark.parametrize("amount", [-1, 0, 57, "2"])
def test_invalid_workload(amount):
    with pytest.raises(ValueError, match="от 1 до 56"):
        make_problem([LoadRequest(1, 1, 1, PRACTICE, (1,), amount)])


def test_duplicate_requests_and_group_ids():
    duplicate = LoadRequest(1, 1, 1, PRACTICE, (1,))
    with pytest.raises(ValueError, match="повторный идентификатор"):
        make_problem([duplicate, duplicate])
    with pytest.raises(ValueError, match="группы не должны повторяться"):
        make_problem([LoadRequest(1, 1, 1, PRACTICE, (1, 1))])


def test_optional_pairs_and_week_parity():
    grid = TimeGrid(days=("Пн",), pairs=2, slot_times={1: ("10:00", "11:00")})
    problem = make_problem(
        [LoadRequest(1, 1, 1, PRACTICE, (1,), weeks=EVEN),
         LoadRequest(2, 1, 1, PRACTICE, (1,), weeks=ODD)],
        grid=grid, max_group_per_day=1,
    )
    assert not precheck(problem)
    result = Solver(problem).solve(time_limit=None, max_iterations=20)
    assert result.feasible and result.placement == {1: (1, 1), 2: (1, 1)}
    assert "ЖО-9" in {v.code for v in validate(problem, {1: (0, 1), 2: (1, 1)})}


def test_empty_input_and_stop_after_complete():
    assert precheck(make_problem([]))[0].code == "ДАННЫЕ-0"
    problem = make_problem([LoadRequest(1, 1, 1, PRACTICE, (1,))])
    stopped = threading.Event()

    def progress(*_):
        stopped.set()

    result = Solver(problem).solve(time_limit=None, max_iterations=1000, stop_event=stopped, progress=progress)
    assert result.stopped_by == "stop" and result.feasible
    assert not validate(problem, result.placement)


def test_all_soft_penalties_and_preference_satisfaction():
    problem = Problem(
        TimeGrid(days=("Пн", "Вт"), pairs=4), [Group(1, "Г-1", 25)], [Teacher(1, "Преподаватель")],
        [Room(1, "101", "А", 25), Room(2, "201", "Б", 25)], [Discipline(1, "Математика")],
        [LoadRequest(1, 1, 1, PRACTICE, (1,)), LoadRequest(2, 1, 1, LECTURE, (1,)),
         LoadRequest(3, 1, 1, PRACTICE, (1,), equipment_wishes={"Проектор": 1})],
        [Preference(1, 1, "preferred", {"slots": [(0, 2)]}, 2),
         Preference(2, 1, "avoid", {"slots": [(0, 0)]}, 3),
         Preference(3, 1, "free_day", {"day": 0}, 1), Preference(4, 1, "max_per_day", {"n": 2}, 2),
         Preference(5, 1, "no_gaps", {}, 3), Preference(6, 1, "room", {"rooms": [1]}, 1)],
    )
    report = quality_report(problem, {1: (0, 1), 2: (2, 1), 3: (3, 2)},
                            weights={"МО-8": 2, "МО-10": 3})
    assert report["feasible"]
    assert {row["code"]: row["penalty"] for row in report["soft"]} == {
        "МО-1": 12, "МО-2": 15, "МО-3": 24, "МО-4": 8, "МО-5": 9,
        "МО-6": 1, "МО-7": 4, "МО-8": 4.5, "МО-9": 2, "МО-10": 6, "МО-11": 1,
        "МО-12": 0, "МО-13": 0,
    }
    assert report["F"] == 86.5
    assert report["preference_percent"] == 38.5
    assert report["teacher_gaps"] == report["group_gaps"] == 1


def test_group_evenness_is_measured_within_each_week():
    problem = make_problem([
        LoadRequest(1, 1, 1, PRACTICE, (1,), per_week=2, weeks=EVEN),
        LoadRequest(2, 1, 1, PRACTICE, (1,), per_week=2, weeks=ODD),
    ], grid=TimeGrid(days=("Пн", "Вт"), pairs=2))
    skewed = {1: (0, 1), 2: (1, 1), 3: (2, 1), 4: (3, 1)}
    balanced = {1: (0, 1), 2: (2, 1), 3: (0, 1), 4: (2, 1)}
    for plan, expected in ((skewed, 1.0), (balanced, 0.0)):
        report = quality_report(problem, plan)
        assert report["feasible"]
        evenness = next(row for row in report["soft"] if row["code"] == "МО-8")
        assert evenness["units"] == expected


def independent_check(problem, plan):
    assert set(plan) == set(problem.lessons)
    teachers, groups, rooms = set(), set(), set()
    per_day = collections.Counter()
    for lid, (slot, room) in plan.items():
        lesson = problem.lessons[lid]
        assert problem.grid.contains(slot)
        assert problem.rooms[room].capacity >= sum(problem.groups[g].size for g in lesson.group_ids)
        assert problem.rooms[room].type == lesson.room_type
        assert slot not in problem.blocked[lesson.teacher_id]
        for week in (1, 2):
            if not lesson.mask & week:
                continue
            for calendar, unit in [(teachers, lesson.teacher_id), (rooms, room),
                                   *((groups, gid) for gid in lesson.group_ids)]:
                entry = (week, slot, unit)
                assert entry not in calendar
                calendar.add(entry)
            for group in lesson.group_ids:
                per_day[week, slot // problem.grid.pairs, group] += 1
    assert max(per_day.values()) <= problem.max_group_per_day
    assert collections.Counter(problem.lessons[lid].request_id for lid in plan) == {
        request.id: request.per_week for request in problem.requests.values()
    }


@pytest.mark.parametrize(("options", "teachers", "lessons"), [
    ({"streams": 2, "disciplines_per_stream": 5, "labs_per_stream": 2, "n_teachers": 16}, 16, 66),
    ({}, 80, 750),
    ({"disciplines_per_stream": 12, "n_teachers": 100}, 100, 800),
])
def test_load_benchmarks(options, teachers, lessons):
    import time

    problem = dataset_n2(**options)
    t0 = time.perf_counter()
    assert precheck(problem) == []
    result = Solver(problem, seed=1).solve(time_limit=None, max_iterations=12000)
    assert result.feasible
    assert len(problem.teachers) == teachers and len(result.placement) == lessons
    independent_check(problem, result.placement)
    report = quality_report(problem, result.placement)
    assert abs(report["F"] - result.penalty) <= 0.001
    if not options:
        assert report["preference_satisfaction"] >= 0.8
    print(f"BENCH {teachers=} {lessons=} time={time.perf_counter() - t0:.3f}s "
          f"solver={result.elapsed:.3f}s satisfaction={report['preference_percent']}%")
