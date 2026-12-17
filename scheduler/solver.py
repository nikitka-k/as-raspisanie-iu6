# -*- coding: utf-8 -*-
"""Построение расписания (п. 4.1.7 ТЗ): двухэтапный эвристический алгоритм.

Этап 1. Конструктивное построение допустимого расписания с возвратом.
    Занятия ставятся по очереди, самые «тесные» первыми. Если для занятия нет
    свободного места, выбирается вариант с наименьшим числом мешающих занятий,
    они снимаются («возврат») и возвращаются в очередь. Закреплённые занятия
    (ЖО-10) никогда не снимаются.

Этап 2. Улучшение имитацией отжига. Перенос одного занятия и обмен двух занятий
    принимаются только если не нарушают жёстких ограничений; по штрафу F
    действует критерий Метрополиса. Запоминается лучшее найденное расписание.

Воспроизводимость: при одинаковых данных, seed и ограничении по max_iterations
результат одинаков. Ограничение по времени (time_limit) зависит от скорости
компьютера, поэтому для строго воспроизводимых запусков задавайте max_iterations.
"""
from __future__ import annotations

import math
import random
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from .constraints import default_hard, default_soft
from .constraints.base import HardConstraint, Violation
from .evaluator import SoftEvaluator
from .state import State
from .validator import validate


@dataclass
class SolveResult:
    placement: Dict[int, Tuple[int, int]]
    complete: bool                 # все занятия размещены
    feasible: bool                 # complete и валидатор не нашёл нарушений
    unplaced: List[int]
    penalty: float                 # итоговое значение F
    initial_penalty: float         # F после этапа 1
    iterations: int
    accepted: int
    construct_steps: int
    elapsed: float
    stopped_by: str                # iterations | time | stop | construct_failed | converged
    violations: List[Violation] = field(default_factory=list)


class Solver:
    def __init__(self, problem, hard=None, soft=None, weights=None, seed: int = 0,
                 candidates: int = 24):
        self.p = problem
        self.hard = hard if hard is not None else default_hard()
        self.soft = soft if soft is not None else default_soft(weights)
        if soft is not None and weights:
            for c in self.soft:
                if c.code in weights:
                    c.weight = float(weights[c.code])
        self.ev = SoftEvaluator(problem, self.soft)
        self.rng = random.Random(seed)
        self.K = candidates
        self.slot_hard = [c for c in self.hard
                          if type(c).slot_blockers is not HardConstraint.slot_blockers]
        self.room_hard = [c for c in self.hard
                          if type(c).room_blockers is not HardConstraint.room_blockers]
        self._build_domains()

    # ------------------------------------------------------------------ области
    def _build_domains(self) -> None:
        p = self.p
        rooms = sorted(p.rooms.values(), key=lambda r: (r.capacity, r.id))
        self.dom_slots: Dict[int, List[int]] = {}
        self.dom_rooms: Dict[int, List[int]] = {}
        self.dom_slot_set: Dict[int, set] = {}
        self.dom_room_set: Dict[int, set] = {}
        for lid, l in p.lessons.items():
            slots = [s for s in range(p.grid.n_slots)
                     if all(c.slot_ok(p, l, s) for c in self.hard)]
            rr = [r.id for r in rooms if all(c.room_ok(p, l, r) for c in self.hard)]
            self.dom_slots[lid], self.dom_rooms[lid] = slots, rr
            self.dom_slot_set[lid], self.dom_room_set[lid] = set(slots), set(rr)

    # ------------------------------------------------------------- проверки
    def feasible_at(self, state: State, lesson, slot: int, room: int) -> bool:
        """Можно ли поставить lesson в (slot, room). Само занятие не мешает себе."""
        for c in self.slot_hard:
            if c.slot_blockers(state, lesson, slot):
                return False
        for c in self.room_hard:
            if c.room_blockers(state, lesson, slot, room):
                return False
        return True

    def _scan(self, state: State, lesson):
        """Все свободные места и (если их нет) места с минимумом мешающих занятий."""
        lessons = state.lessons
        feas: List[Tuple[int, int]] = []
        best: Optional[int] = None
        best_list: list = []
        slots = list(self.dom_slots[lesson.id])
        self.rng.shuffle(slots)
        rooms = self.dom_rooms[lesson.id]
        for s in slots:
            sb: List[int] = []
            for c in self.slot_hard:
                b = c.slot_blockers(state, lesson, s)
                if b:
                    sb.extend(b)
            if sb and feas:
                continue
            for r in rooms:
                rb: List[int] = []
                for c in self.room_hard:
                    b = c.room_blockers(state, lesson, s, r)
                    if b:
                        rb.extend(b)
                if not sb and not rb:
                    feas.append((s, r))
                    continue
                if feas:
                    continue
                blk = set(sb)
                blk.update(rb)
                n = len(blk)
                if best is not None and n > best:
                    continue
                if any(lessons[b].pinned is not None for b in blk):
                    continue
                if best is None or n < best:
                    best, best_list = n, []
                if len(best_list) < 40:
                    best_list.append((s, r, blk))
        return feas, best_list

    # ---------------------------------------------------------------- этап 1
    def _construct(self, state: State, deadline: Optional[float], stop_event) -> Tuple[List[int], int]:
        p, rng, ev = self.p, self.rng, self.ev
        order = sorted(p.lessons, key=lambda i: (
            0 if p.lessons[i].pinned is not None else 1,
            len(self.dom_slots[i]) * len(self.dom_rooms[i]),
            -len(p.lessons[i].group_ids),
            rng.random()))
        queue = deque(order)
        eject_cnt: Dict[int, int] = defaultdict(int)
        unplaceable = set()
        steps = 0
        max_steps = 80 * len(order) + 2000
        while queue:
            if steps >= max_steps:
                break
            if deadline is not None and time.monotonic() > deadline:
                break
            if stop_event is not None and stop_event.is_set():
                break
            lid = queue.popleft()
            steps += 1
            if lid in state.placement or lid in unplaceable:
                continue
            lesson = p.lessons[lid]
            if not self.dom_slots[lid] or not self.dom_rooms[lid]:
                unplaceable.add(lid)
                continue
            feas, ejects = self._scan(state, lesson)
            if feas:
                cands = feas if len(feas) <= self.K else rng.sample(feas, self.K)
                best = None
                for s, r in cands:
                    aff = ev.affected(lesson, [(s, r)])
                    before = ev.cost(state, aff)
                    state.place(lid, s, r)
                    after = ev.cost(state, aff)
                    state.remove(lid)
                    d = after - before
                    if best is None or d < best[0]:
                        best = (d, s, r)
                state.place(lid, best[1], best[2])
            elif ejects:
                scored = [(len(b), sum(eject_cnt[x] for x in b), rng.random(), s, r, b)
                          for s, r, b in ejects]
                _n, _w, _rnd, s, r, blk = min(scored, key=lambda t: t[:3])
                for b in blk:
                    state.remove(b)
                    eject_cnt[b] += 1
                    queue.append(b)
                state.place(lid, s, r)
            else:
                unplaceable.add(lid)
        unplaced = [i for i in p.lessons if i not in state.placement]
        return unplaced, steps

    # ---------------------------------------------------------------- этап 2
    def _anneal(self, state: State, cost0: float, sa_deadline: Optional[float],
                max_iter: Optional[int], stop_event, t_start: float, t_end: float,
                progress: Optional[Callable[[int, float], None]]):
        p, rng, ev = self.p, self.rng, self.ev
        movable = [i for i, l in p.lessons.items() if l.pinned is None
                   and (len(self.dom_slots[i]) > 1 or len(self.dom_rooms[i]) > 1)]
        cur = best = cost0
        best_pl = dict(state.placement)
        it = accepted = 0
        sa_start = time.monotonic()
        sa_budget = (sa_deadline - sa_start) if sa_deadline is not None else None
        stopped = "iterations"
        f_time = 0.0
        if not movable:
            return best_pl, best, 0, 0, "converged"
        while True:
            if max_iter is not None and it >= max_iter:
                stopped = "iterations"
                break
            if (it & 63) == 0:
                if stop_event is not None and stop_event.is_set():
                    stopped = "stop"
                    break
                now = time.monotonic()
                if sa_deadline is not None and now >= sa_deadline:
                    stopped = "time"
                    break
                if sa_budget:
                    f_time = (now - sa_start) / sa_budget
                if progress is not None and (it & 1023) == 0:
                    progress(it, best)
            f = max(f_time, it / max_iter) if max_iter else f_time
            it += 1
            T = t_start * (t_end / t_start) ** min(1.0, f)

            if len(movable) == 1 or rng.random() < 0.65:
                # --- перенос одного занятия
                lid = rng.choice(movable)
                les = p.lessons[lid]
                old = state.placement[lid]
                s = rng.choice(self.dom_slots[lid])
                r = rng.choice(self.dom_rooms[lid])
                if (s, r) == old or not self.feasible_at(state, les, s, r):
                    continue
                aff = ev.affected(les, [old, (s, r)])
                before = ev.cost(state, aff)
                state.remove(lid)
                state.place(lid, s, r)
                d = ev.cost(state, aff) - before
                if d <= 0 or rng.random() < math.exp(-d / T):
                    cur += d
                    accepted += 1
                else:
                    state.remove(lid)
                    state.place(lid, *old)
            else:
                # --- обмен двух занятий
                a, b = rng.sample(movable, 2)
                la, lb = p.lessons[a], p.lessons[b]
                pa, pb = state.placement[a], state.placement[b]
                if pa == pb:
                    continue
                if (pb[0] not in self.dom_slot_set[a] or pb[1] not in self.dom_room_set[a]
                        or pa[0] not in self.dom_slot_set[b] or pa[1] not in self.dom_room_set[b]):
                    continue
                state.remove(a)
                state.remove(b)
                ok = False
                if self.feasible_at(state, la, *pb):
                    state.place(a, *pb)
                    ok = self.feasible_at(state, lb, *pa)
                    state.remove(a)
                state.place(a, *pa)
                state.place(b, *pb)
                if not ok:
                    continue
                aff = ev.affected_many([(la, [pa, pb]), (lb, [pa, pb])])
                before = ev.cost(state, aff)
                state.remove(a)
                state.remove(b)
                state.place(a, *pb)
                state.place(b, *pa)
                d = ev.cost(state, aff) - before
                if d <= 0 or rng.random() < math.exp(-d / T):
                    cur += d
                    accepted += 1
                else:
                    state.remove(a)
                    state.remove(b)
                    state.place(a, *pa)
                    state.place(b, *pb)
            if cur < best - 1e-9:
                best = cur
                best_pl = dict(state.placement)
        return best_pl, best, it, accepted, stopped

    # ---------------------------------------------------------------- запуск
    def solve(self, time_limit: Optional[float] = 60.0, max_iterations: Optional[int] = None,
              stop_event=None, t_start: float = 3.0, t_end: float = 0.05,
              progress: Optional[Callable[[int, float], None]] = None) -> SolveResult:
        """Построить расписание.

        time_limit      – лимит времени, секунд (None – без лимита по времени);
        max_iterations  – лимит итераций отжига (даёт воспроизводимый результат);
        stop_event      – threading.Event: установить, чтобы остановить построение
                          и получить лучшее найденное расписание.
        """
        t0 = time.monotonic()
        if time_limit is None and max_iterations is None:
            max_iterations = 100_000
        deadline = t0 + time_limit if time_limit is not None else None
        construct_deadline = t0 + 0.6 * time_limit if time_limit is not None else None

        if time_limit is not None and (not math.isfinite(time_limit) or time_limit <= 0):
            raise ValueError("Лимит времени должен быть положительным конечным числом.")
        if max_iterations is not None and (type(max_iterations) is not int or max_iterations < 0):
            raise ValueError("Число итераций должно быть целым неотрицательным числом.")
        if not all(math.isfinite(t) and t > 0 for t in (t_start, t_end)):
            raise ValueError("Температура отжига должна быть положительным конечным числом.")

        state = State(self.p)
        unplaced, steps = self._construct(state, construct_deadline, stop_event)
        if unplaced:
            pl = dict(state.placement)
            viol = [v for v in validate(self.p, pl, self.hard) if v.code != "ЖО-6"]
            reason = "construct_failed"
            if stop_event is not None and stop_event.is_set():
                reason = "stop"
            elif construct_deadline is not None and time.monotonic() >= construct_deadline:
                reason = "time"
            return SolveResult(pl, False, False, unplaced, self.ev.total(state), 0.0, 0, 0,
                               steps, time.monotonic() - t0, reason, viol)

        cost0 = self.ev.total(state)
        best_pl, best, it, acc, stopped = self._anneal(
            state, cost0, deadline, max_iterations, stop_event, t_start, t_end, progress)

        final = State(self.p)
        final.load(best_pl)
        viol = validate(self.p, best_pl, self.hard)
        return SolveResult(best_pl, True, not viol, [], self.ev.total(final), cost0, it, acc,
                           steps, time.monotonic() - t0, stopped, viol)
