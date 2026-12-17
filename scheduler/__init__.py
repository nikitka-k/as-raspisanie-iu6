# -*- coding: utf-8 -*-
"""Ядро построения расписания «АС Расписание» (не зависит от Django)."""
from .diagnostics import Issue, diagnose_unplaced, precheck
from .report import quality_report
from .solver import Solver, SolveResult
from .validator import validate

__all__ = ["Solver", "SolveResult", "validate", "precheck", "diagnose_unplaced",
           "quality_report", "Issue"]
