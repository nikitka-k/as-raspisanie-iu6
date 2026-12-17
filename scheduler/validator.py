# -*- coding: utf-8 -*-
"""Независимый валидатор (п. 4.1.7, 4.2.4 ТЗ).

Не использует индексы решателя: каждое жёсткое ограничение заново проверяет
готовое расписание по исходным данным. Расписание выдаётся как допустимое
только при пустом списке нарушений.
"""
from __future__ import annotations

from typing import Dict, List, Tuple

from .constraints import default_hard
from .constraints.base import Violation
from .constraints.hard import GridBounds


def validate(problem, placement: Dict[int, Tuple[int, int]], hard=None) -> List[Violation]:
    out: List[Violation] = []
    rules = list(hard if hard is not None else default_hard())
    valid_positions = {}
    for lid, position in placement.items():
        if (not isinstance(position, (tuple, list)) or len(position) != 2
                or any(type(value) is not int for value in position)):
            out.append(Violation("ЖО-9", f"Занятие {lid}: неверный формат размещения", (lid,)))
            continue
        s, r = position
        valid_positions[lid] = (s, r)
    in_grid = {lid: pos for lid, pos in valid_positions.items()
               if problem.grid.contains(pos[0])}
    for c in rules:
        checked = valid_positions if isinstance(c, GridBounds) or c.code == "ЖО-6" else in_grid
        out.extend(c.violations(problem, checked))
    return out
