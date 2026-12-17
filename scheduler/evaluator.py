# -*- coding: utf-8 -*-
"""Целевая функция F = Σ w_i · V_i с пересчётом только затронутых ключей."""
from __future__ import annotations

from typing import Dict, List, Sequence, Tuple


class SoftEvaluator:
    def __init__(self, problem, constraints):
        self.p = problem
        self.cons = list(constraints)
        self.active = [(i, c) for i, c in enumerate(self.cons) if c.weight > 0]

    def affected(self, lesson, positions: Sequence[Tuple[int, int]]) -> List[tuple]:
        seen: Dict[tuple, None] = {}
        for i, c in self.active:
            for slot, room in positions:
                for k in c.keys(self.p, lesson, slot, room):
                    seen[(i, k)] = None
        return list(seen)

    def affected_many(self, items) -> List[tuple]:
        """items: [(lesson, [positions])] -> объединённый список затронутых ключей."""
        seen: Dict[tuple, None] = {}
        for lesson, positions in items:
            for key in self.affected(lesson, positions):
                seen[key] = None
        return list(seen)

    def cost(self, state, affected) -> float:
        total = 0.0
        cons = self.cons
        for i, k in affected:
            c = cons[i]
            total += c.weight * c.evaluate(state, k)
        return total

    def total(self, state) -> float:
        seen: Dict[tuple, None] = {}
        for lid, pos in state.placement.items():
            for key in self.affected(state.lessons[lid], [pos]):
                seen[key] = None
        return self.cost(state, list(seen))
