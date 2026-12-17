from datetime import time

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from scheduler import Solver, precheck, validate
from web.models import Account, Classroom, CourseMilitaryDay, Load, StudyGroup, Subject, TimeSlot, Version
from web.services import current_problem, placement, restore, snapshot

pytestmark = pytest.mark.django_db


def test_mixed_course_physics_stream_has_both_military_days_and_required_building(client):
    groups = [
        StudyGroup.objects.create(code="ИУ6-61Б", course=3, size=20),
        StudyGroup.objects.create(code="ИУ6-81Б", course=4, size=20),
    ]
    CourseMilitaryDay.objects.create(course=3, day=0)
    CourseMilitaryDay.objects.create(course=4, day=1)
    teacher = Account.objects.create_user("test-teacher", role=Account.Role.TEACHER, display_name="Преподаватель")
    subject = Subject.objects.create(code="ФИЗ", name="Физика", stream_lecture_building="ГЗ")
    main = Classroom.objects.create(number="Тест-01", building="ГЗ", capacity=45, type="lecture")
    other = Classroom.objects.create(number="Тест-02", building="Другой корпус", capacity=45, type="lecture")
    for day in range(3):
        TimeSlot.objects.create(day=day, pair_number=1, start="08:30", end="10:00")
    load = Load.objects.create(subject=subject, teacher=teacher, kind="lecture", room_type="lecture",
                               per_week=1, status=Load.Status.APPROVED, signature="physics-stream")
    load.groups.set(groups)
    problem = restore(snapshot(current_problem()))
    assert not precheck(problem)
    assert Solver(problem).solve(max_iterations=0).placement == {1: (2, main.pk)}
    assert {v.code for v in validate(problem, {1: (0, main.pk)})} == {"ЖО-11"}
    assert {v.code for v in validate(problem, {1: (1, main.pk)})} == {"ЖО-11"}
    assert {v.code for v in validate(problem, {1: (2, other.pk)})} == {"ЖО-12"}

    admin = Account.objects.create_user("test-admin", role=Account.Role.ADMIN)
    version = Version.objects.create(author=admin, snapshot=snapshot(problem), placement={1: (2, main.pk)})
    client.force_login(admin)
    response = client.post(reverse("edit_version", args=[version.pk]),
                           {"action": "move", "lesson": 1, "slot": 0, "room": main.pk})
    assert "ЖО-11".encode() in response.content
    assert placement(Version.objects.get()) == {1: (2, main.pk)}

    legacy = snapshot(problem)
    for group in legacy["groups"]:
        group.pop("military_day")
    legacy["disciplines"][0].pop("stream_lecture_building")
    assert not validate(restore(legacy), {1: (0, other.pk)})


def test_cutoff_accepts_1905_and_rejects_later_slots(settings):
    settings.SCHEDULE_CLASS_END = time(19, 5)
    last = TimeSlot(day=0, pair_number=6, start=time(17, 35), end=time(19, 5))
    last.full_clean()
    last.save()
    late = TimeSlot(day=0, pair_number=7, start=time(19, 15), end=time(20, 45))
    with pytest.raises(ValidationError, match="19:05"):
        late.full_clean()
    late.save()  # Previously imported slot in an existing database.
    grid = current_problem().grid
    assert grid.pairs == 6
    assert grid.time_at(5) == ("17:35", "19:05")
    assert not grid.contains(6)
