# -*- coding: utf-8 -*-
"""Изменяемое состояние расписания с индексами занятости.

Индексы нужны, чтобы проверка конфликтов и пересчёт штрафов при переносе
одного занятия занимали микросекунды (ТЗ, табл. 6: проверка переноса ≤ 1 с).
"""
from __future__ import annotations

from collections import defaultdict
from typing import Dict, List, Tuple

from .model import Problem


class State:
    def __init__(self, problem: Problem):
        self.p = problem
        self.lessons = problem.lessons
        self.P = problem.grid.pairs
        self.lmask: Dict[int, int] = {i: l.mask for i, l in problem.lessons.items()}
        self.placement: Dict[int, Tuple[int, int]] = {}
        self.occ_t: Dict[Tuple[int, int], List[int]] = defaultdict(list)  # (преп., слот)
        self.occ_g: Dict[Tuple[int, int], List[int]] = defaultdict(list)  # (группа, слот)
        self.room_sections = {rid: room.occupied_sections for rid, room in problem.rooms.items()}
        self.occ_r: Dict[Tuple[Tuple[str, str], int], List[int]] = defaultdict(list)  # (секция, слот)
        self.group_day_counts: Dict[Tuple[int, int, int], int] = defaultdict(int)

    # -- изменение -------------------------------------------------------------
    def place(self, lid: int, slot: int, room: int) -> None:
        l = self.lessons[lid]
        self.placement[lid] = (slot, room)
        for teacher in l.teacher_ids:
            self.occ_t[(teacher, slot)].append(lid)
        for section in self.room_sections[room]:
            self.occ_r[(section, slot)].append(lid)
        day = slot // self.P
        for g in l.group_ids:
            self.occ_g[(g, slot)].append(lid)
            for parity in (0, 1):
                self.group_day_counts[(g, day, parity)] += (self.lmask[lid] >> parity) & 1

    def remove(self, lid: int) -> None:
        slot, room = self.placement.pop(lid)
        l = self.lessons[lid]
        for teacher in l.teacher_ids:
            self.occ_t[(teacher, slot)].remove(lid)
        for section in self.room_sections[room]:
            self.occ_r[(section, slot)].remove(lid)
        day = slot // self.P
        for g in l.group_ids:
            self.occ_g[(g, slot)].remove(lid)
            for parity in (0, 1):
                self.group_day_counts[(g, day, parity)] -= (self.lmask[lid] >> parity) & 1

    def load(self, placement: Dict[int, Tuple[int, int]]) -> None:
        for lid, (s, r) in placement.items():
            self.place(lid, s, r)

    # -- запросы ---------------------------------------------------------------
    def day_lessons(self, occ, ent: int, day: int, parity: int, exclude: int = -1) -> List[int]:
        """Занятия сущности (преподавателя/группы) в день на неделе данной чётности."""
        base = day * self.P
        out: List[int] = []
        for pair in range(self.P):
            for l in occ.get((ent, base + pair), ()):
                if l != exclude and (self.lmask[l] >> parity) & 1:
                    out.append(l)
        return out

    def pair_masks(self, occ, ent: int, day: int) -> List[int]:
        base = day * self.P
        out = []
        for pair in range(self.P):
            m = 0
            for l in occ.get((ent, base + pair), ()):
                m |= self.lmask[l]
            out.append(m)
        return out

    def gaps(self, occ, ent: int, day: int) -> int:
        """Число «окон» сущности в день (для худшей из недель – чётной/нечётной)."""
        masks = self.pair_masks(occ, ent, day)
        worst = 0
        for b in (0, 1):
            idx = [i for i, m in enumerate(masks) if (m >> b) & 1]
            if len(idx) > 1:
                available = sum(self.p.grid.contains(day * self.P + pair)
                                for pair in range(idx[0], idx[-1] + 1))
                worst = max(worst, available - len(idx))
        return worst
