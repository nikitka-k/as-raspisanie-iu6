# -*- coding: utf-8 -*-
"""Базовые классы ограничений.

Каждое ограничение – отдельный класс в отдельном месте, а ядро алгоритма
работает только с этим интерфейсом. Чтобы добавить новое ограничение,
достаточно написать класс и добавить его в список (см. constraints/__init__.py);
код решателя менять не нужно (п. 4.1.7 ТЗ).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Hashable, Iterable, List, Optional, Tuple


@dataclass
class Violation:
    code: str                  # код ограничения, например «ЖО-1»
    message: str               # понятное пояснение
    lessons: Tuple[int, ...] = ()
    units: float = 1.0


class HardConstraint:
    """Жёсткое ограничение.

    Три способа проверки (решатель использует первые два, валидатор – третий):

    slot_ok / room_ok      – «статические» запреты, не зависящие от других занятий
                             (из них строится область допустимых значений занятия);
    slot_blockers / room_blockers
                           – занятия, которые мешают поставить lesson в слот/аудиторию
                             (пустой список – можно ставить). Само занятие lesson в
                             список не входит;
    violations             – полная независимая проверка готового расписания.
    """
    code = ""
    name = ""

    def slot_ok(self, problem, lesson, slot: int) -> bool:
        return True

    def room_ok(self, problem, lesson, room) -> bool:
        return True

    def slot_blockers(self, state, lesson, slot: int) -> List[int]:
        return []

    def room_blockers(self, state, lesson, slot: int, room: int) -> List[int]:
        return []

    def violations(self, problem, placement: Dict[int, Tuple[int, int]]) -> List[Violation]:
        raise NotImplementedError


class SoftConstraint:
    """Мягкое ограничение: штраф = weight * evaluate(...).

    keys(problem, lesson, slot, room) – ключи «подзадач», на значение которых влияет
    размещение lesson в (slot, room); evaluate(state, key) – штрафные единицы по
    одному ключу. Благодаря этому при переносе одного занятия пересчитываются только
    затронутые ключи, а не всё расписание.
    """
    code = ""
    name = ""
    default_weight = 1.0
    pref_kind: Optional[str] = None   # вид пожелания, если ограничение его реализует

    def __init__(self, weight: Optional[float] = None):
        self.weight = self.default_weight if weight is None else float(weight)

    def keys(self, problem, lesson, slot: int, room: int) -> Iterable[Hashable]:
        return ()

    def evaluate(self, state, key: Hashable, out: Optional[list] = None) -> float:
        """Штрафные единицы по ключу. Если out не None – добавить (единицы, текст)."""
        return 0.0
