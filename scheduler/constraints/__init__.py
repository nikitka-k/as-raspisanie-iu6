# -*- coding: utf-8 -*-
"""Реестр ограничений. Новое ограничение подключается добавлением в списки ниже."""
from .base import HardConstraint, SoftConstraint, Violation
from .hard import (AllPlaced, GridBounds, GroupBusy, GroupDayLimit, GroupMilitaryDay,
                   PinnedFixed, RoomBusy, RoomCapacity, RoomType, StreamLectureBuilding,
                   TeacherBusy, TeacherUnavailable)
from .soft import (AvoidSlots, BuildingChanges, EquipmentWish, FreeDay, GroupEvenness, GroupGaps,
                   LectureBeforePractice, MastersEvening, MastersStudyDays, MaxPerDay, PreferredSlots, RoomPreference,
                   TeacherNoGaps)
from ..institution import InstitutionalRules


def default_hard():
    return [TeacherBusy(), GroupBusy(), RoomBusy(), RoomCapacity(), RoomType(),
            AllPlaced(), TeacherUnavailable(), GroupDayLimit(), GridBounds(), PinnedFixed(),
            GroupMilitaryDay(), StreamLectureBuilding(), InstitutionalRules()]


def default_soft(weights=None):
    cons = [PreferredSlots(), AvoidSlots(), FreeDay(), MaxPerDay(), TeacherNoGaps(),
            RoomPreference(), GroupGaps(), GroupEvenness(), LectureBeforePractice(),
            BuildingChanges(), EquipmentWish(), MastersEvening(), MastersStudyDays()]
    for c in cons:
        if weights and c.code in weights:
            c.weight = float(weights[c.code])
    return cons
