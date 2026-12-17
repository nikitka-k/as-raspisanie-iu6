# -*- coding: utf-8 -*-
"""Автономные испытания ядра (раздел 8.1 ТЗ). Запуск: python -m unittest -v"""
import os
import threading
import time
import unittest

from scheduler import Solver, diagnose_unplaced, precheck, quality_report, validate
from scheduler.constraints import default_hard, default_soft
from scheduler.constraints.base import SoftConstraint
from scheduler.model import (EVEN, LAB, LECTURE, ODD, PRACTICE, ROOM_REGULAR, Discipline,
                             Group, LoadRequest, Problem, Room, Teacher, TimeGrid)
from scheduler import testdata


def solve(problem, seed=0, iters=8000, **kw):
    return Solver(problem, seed=seed, **kw).solve(time_limit=None, max_iterations=iters)


class TestDatasets(unittest.TestCase):
    def test_n1_minimal_feasible_and_valid(self):
        p = testdata.dataset_n1()
        self.assertEqual(precheck(p), [])
        r = solve(p)
        self.assertTrue(r.complete and r.feasible, [v.message for v in r.violations])
        self.assertEqual(len(r.placement), len(p.lessons))
        self.assertEqual(validate(p, r.placement), [])          # независимый валидатор
        self.assertGreaterEqual(len(p.lessons), 18)

    def test_n3_infeasible_gives_diagnosis_not_schedule(self):
        p = testdata.dataset_n3()
        issues = precheck(p)
        self.assertTrue(any(i.severity == "error" for i in issues))
        codes = {i.code for i in issues}
        self.assertIn("ДАННЫЕ-2", codes)                         # нет аудитории на 100 чел.
        self.assertIn("ДАННЫЕ-3", codes)                         # перегрузка преподавателя
        self.assertIn("ДАННЫЕ-5", codes)                         # не хватает лабораторий
        self.assertTrue(all(i.suggestions for i in issues))      # даны варианты решения
        r = solve(p, iters=500)
        self.assertFalse(r.feasible)                             # не выдаём как допустимое
        self.assertTrue(r.unplaced)
        self.assertTrue(diagnose_unplaced(p, r.placement, r.unplaced))

    def test_n4_priorities_respected(self):
        p = testdata.dataset_n4()
        r = solve(p, iters=5000)
        self.assertTrue(r.feasible)
        by_teacher = {p.lessons[l].teacher_id: s for l, (s, _r) in r.placement.items()}
        self.assertEqual(by_teacher[1], 0)                       # высокий приоритет получил пару
        self.assertNotEqual(by_teacher[2], 0)
        rep = quality_report(p, r.placement)
        self.assertGreater(rep["teachers"][1]["satisfaction"], rep["teachers"][2]["satisfaction"])

    def test_n5_flow_lectures(self):
        p = testdata.dataset_n5()
        r = solve(p, iters=4000)
        self.assertTrue(r.feasible, [v.message for v in r.violations[:3]])
        for lid, (s, room) in r.placement.items():
            l = p.lessons[lid]
            self.assertGreaterEqual(p.rooms[room].capacity, l.size)       # ЖО-4
            self.assertEqual(p.rooms[room].type, l.room_type)             # ЖО-5

    @unittest.skipUnless(os.environ.get("RUN_N2"), "медленный тест; RUN_N2=1")
    def test_n2_typical_volume(self):
        p = testdata.dataset_n2()
        t0 = time.time()
        r = Solver(p, seed=1).solve(time_limit=120)
        self.assertTrue(r.feasible)
        self.assertLess(time.time() - t0, 600)


class TestBehaviour(unittest.TestCase):
    def test_reproducible(self):
        p = testdata.dataset_n1()
        a, b = solve(p, seed=5, iters=3000), solve(p, seed=5, iters=3000)
        self.assertEqual(a.placement, b.placement)
        self.assertEqual(a.penalty, b.penalty)

    def test_annealing_does_not_worsen(self):
        p = testdata.dataset_n1()
        r = solve(p, iters=6000)
        self.assertLessEqual(r.penalty, r.initial_penalty + 1e-9)

    def test_stop_returns_best_found(self):
        p = testdata.dataset_n1()
        ev = threading.Event()
        ev.set()
        r = Solver(p).solve(time_limit=None, max_iterations=10 ** 6, stop_event=ev)
        self.assertTrue(r.feasible or r.unplaced)               # вернулось без зависания

    def test_pinned_lessons_not_moved(self):
        b = testdata._B(TimeGrid(days=testdata.DAYS5, pairs=5))
        g = b.group("Г-1")
        t = b.teacher("Т")
        b.room("1", "А", 30, ROOM_REGULAR)
        b.room("2", "А", 30, ROOM_REGULAR)
        d = b.disc("Д")
        b.req(t, d, PRACTICE, [g], per_week=3, pinned=[(7, 2)])
        p = b.build()
        r = solve(p, iters=3000)
        self.assertTrue(r.feasible)
        pinned_id = [i for i, l in p.lessons.items() if l.pinned][0]
        self.assertEqual(r.placement[pinned_id], (7, 2))

    def test_even_odd_weeks_share_slot(self):
        g = TimeGrid(days=("Пн",), pairs=1)
        p = Problem(g, [Group(1, "Г", 20)], [Teacher(1, "Т")], [Room(1, "1", "А", 30, ROOM_REGULAR)],
                    [Discipline(1, "Д")],
                    [LoadRequest(1, 1, 1, PRACTICE, (1,), 1, EVEN), LoadRequest(2, 1, 1, PRACTICE, (1,), 1, ODD)])
        r = solve(p, iters=10)
        self.assertTrue(r.feasible)                              # один слот, одна аудитория

    def test_new_constraint_without_touching_core(self):
        class NoFridayEnd(SoftConstraint):
            code, name, default_weight = "МО-X", "Не ставить последнюю пару пятницы", 50.0
            def keys(self, problem, lesson, slot, room):
                return [lesson.id]
            def evaluate(self, state, key, out=None):
                pos = state.placement.get(key)
                return 1.0 if pos and pos[0] == state.p.grid.n_slots - 1 else 0.0
        p = testdata.dataset_n1()
        soft = default_soft() + [NoFridayEnd()]
        r = Solver(p, soft=soft, seed=1).solve(time_limit=None, max_iterations=6000)
        self.assertTrue(r.feasible)
        self.assertTrue(all(s != p.grid.n_slots - 1 for s, _ in r.placement.values()))


class TestValidator(unittest.TestCase):
    """Каждое жёсткое ограничение должно ловить своё нарушение."""

    def setUp(self):
        self.p = testdata.dataset_n1()
        self.ok = solve(self.p, iters=1000).placement

    def codes(self, placement):
        return {v.code for v in validate(self.p, placement)}

    def test_valid_has_no_violations(self):
        self.assertEqual(self.codes(self.ok), set())

    def test_zho6_missing_lesson(self):
        pl = dict(self.ok)
        pl.pop(next(iter(pl)))
        self.assertIn("ЖО-6", self.codes(pl))

    def test_zho1_zho2_zho3_same_place(self):
        pl = dict(self.ok)
        a, b = 1, 7                                              # лекция и практика Иванова для общей группы
        pl[b] = pl[a]
        self.assertTrue({"ЖО-1", "ЖО-2", "ЖО-3"} <= self.codes(pl))

    def test_zho4_zho5(self):
        pl = dict(self.ok)
        lab = next(i for i, l in self.p.lessons.items() if l.kind == LAB)
        pl[lab] = (pl[lab][0], 2)                                # обычная аудитория вместо компьютерной
        self.assertIn("ЖО-5", self.codes(pl))

    def test_zho9_out_of_grid(self):
        pl = dict(self.ok)
        pl[1] = (999, pl[1][1])
        self.assertIn("ЖО-9", self.codes(pl))

    def test_zho7_and_zho8_and_zho10(self):
        b = testdata._B(TimeGrid(days=("Пн", "Вт"), pairs=4), max_group_per_day=2)
        g = b.group("Г")
        t = b.teacher("Т")
        for i in range(3):
            b.room(str(i), "А", 30, ROOM_REGULAR)
        d = b.disc("Д")
        b.req(t, d, PRACTICE, [g], per_week=3, pinned=[(0, 1)])
        b.pref(t, "avoid", 3, mandatory=True, approved=True, slots=[(1, 0)])
        p = b.build()
        day_overload = {1: (0, 1), 2: (1, 2), 3: (2, 3)}          # 3 занятия в Пн при лимите 2
        self.assertIn("ЖО-8", {v.code for v in validate(p, day_overload)})
        blocked = {1: (4, 1), 2: (5, 2), 3: (6, 3)}               # Вт, 1-я пара запрещена пожеланием
        self.assertIn("ЖО-7", {v.code for v in validate(p, blocked)})
        moved = {1: (3, 1), 2: (5, 1), 3: (6, 1)}                 # закреплённое занятие 1 сдвинуто
        self.assertIn("ЖО-10", {v.code for v in validate(p, moved)})


if __name__ == "__main__":
    unittest.main()
