# -*- coding: utf-8 -*-
"""Отчёт о качестве расписания (ФТ-9, п. 4.1.6 ТЗ)."""
from __future__ import annotations

from collections import defaultdict
from typing import Dict, Tuple

from .constraints import default_hard, default_soft
from .evaluator import SoftEvaluator
from .model import PRIORITY_UNITS
from .state import State
from .validator import validate


def quality_report(problem, placement: Dict[int, Tuple[int, int]], weights=None, soft=None, hard=None) -> dict:
    soft = soft if soft is not None else default_soft(weights)
    hv = validate(problem, placement, hard if hard is not None else default_hard())
    valid = {
        lid: tuple(pos) for lid, pos in placement.items()
        if lid in problem.lessons and isinstance(pos, (tuple, list)) and len(pos) == 2
        and all(type(value) is int for value in pos) and problem.grid.contains(pos[0])
        and pos[1] in problem.rooms
    }
    state = State(problem)
    state.load(valid)
    ev = SoftEvaluator(problem, soft)
    hard_by_code: Dict[str, int] = defaultdict(int)
    for v in hv:
        hard_by_code[v.code] += 1

    seen = {}
    for lid, pos in valid.items():
        for key in ev.affected(problem.lessons[lid], [pos]):
            seen[key] = None

    soft_rows = []
    pref_ok = defaultdict(lambda: [0.0, 0.0])    # teacher -> [satisfied weight, total weight]
    total_F = 0.0
    for idx, c in enumerate(soft):
        out: list = []
        units = 0.0
        for (i, key) in seen:
            if i != idx:
                continue
            u = c.evaluate(state, key, out)
            units += u
            if c.pref_kind is not None:
                pid = key[0]
                pref = problem.pref_by_id[pid]
                w = PRIORITY_UNITS[pref.priority]
                pref_ok[pref.teacher_id][1] += w
                if u == 0:
                    pref_ok[pref.teacher_id][0] += w
        penalty = units * c.weight
        total_F += penalty
        soft_rows.append({"code": c.code, "name": c.name, "weight": c.weight,
                          "violations": len(out), "units": round(units, 3),
                          "penalty": round(penalty, 3), "examples": [m for _u, m in out[:5]]})

    wishes = defaultdict(int)
    for pref in problem.preferences:
        wishes[pref.teacher_id] += 1
        if pref.is_hard and not hv:
            weight = PRIORITY_UNITS[pref.priority]
            pref_ok[pref.teacher_id][0] += weight
            pref_ok[pref.teacher_id][1] += weight
    teachers = {}
    for t, teacher in problem.teachers.items():
        ok, tot = pref_ok[t]
        rate = ok / tot if tot else 1.0
        teachers[t] = {"name": teacher.name, "satisfaction": round(rate, 3),
                       "percent": round(rate * 100, 1), "wishes": wishes[t],
                       "gaps": sum(state.gaps(state.occ_t, t, day)
                                   for day in range(problem.grid.n_days))}
    ok_all = sum(v[0] for v in pref_ok.values())
    tot_all = sum(v[1] for v in pref_ok.values())

    t_gaps = sum(t["gaps"] for t in teachers.values())
    g_gaps = sum(state.gaps(state.occ_g, g, d) for g in problem.groups
                 for d in range(problem.grid.n_days))
    return {
        "feasible": not hv,
        "hard_violations": dict(hard_by_code),
        "hard_messages": [v.message for v in hv[:20]],
        "soft": soft_rows,
        "F": round(total_F, 3),
        "preference_satisfaction": round(ok_all / tot_all, 3) if tot_all else 1.0,
        "preference_percent": round(100 * ok_all / tot_all, 1) if tot_all else 100.0,
        "teachers": teachers,
        "teacher_gaps": t_gaps,
        "group_gaps": g_gaps,
        "lessons": len(problem.lessons),
        "placed": len(valid),
    }
