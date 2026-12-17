import hashlib
import os
import sys
from datetime import time
from getpass import getpass

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from scheduler.testdata import dataset_n1, dataset_n2
from web.models import Account, Classroom, Load, StudyGroup, Subject, TimeSlot, Wish


class Command(BaseCommand):
    help = "Заполняет пустую учебную базу синтетическими данными Н1 или Н2."

    def add_arguments(self, parser):
        parser.add_argument("--dataset", choices=("n1", "n2"), default="n1")

    @transaction.atomic
    def handle(self, *args, **options):
        password = os.getenv("SCHEDULE_DEMO_PASSWORD", "")
        if not password and sys.stdin.isatty():
            password = getpass("Придумайте пароль для учебных аккаунтов: ")
        try:
            validate_password(password)
        except ValidationError as exc:
            raise CommandError("Задайте SCHEDULE_DEMO_PASSWORD. " + " ".join(exc.messages)) from exc
        if any(model.objects.exists() for model in (Account, StudyGroup, Subject, Classroom, TimeSlot)):
            raise CommandError("Заполнение доступно только для пустой базы.")
        problem = (dataset_n2 if options["dataset"] == "n2" else dataset_n1)()
        groups, teachers, rooms, subjects, slots = {}, {}, {}, {}, {}
        Account.objects.create_superuser("demo-admin", password=password, role=Account.Role.ADMIN)
        for group in problem.groups.values():
            groups[group.id] = StudyGroup.objects.create(code=group.code, size=group.size, course=group.course)
        for teacher in problem.teachers.values():
            teachers[teacher.id] = Account.objects.create_user(
                f"demo-teacher-{teacher.id}", password=password, role=Account.Role.TEACHER,
                display_name=teacher.name,
            )
        Account.objects.create_user("demo-student", password=password, study_group=groups[1])
        for room in problem.rooms.values():
            rooms[room.id] = Classroom.objects.create(
                number=room.name, building=room.building, capacity=room.capacity, type=room.type,
            )
        for subject in problem.disciplines.values():
            subjects[subject.id] = Subject.objects.create(code=f"D{subject.id:03}", name=subject.name)
        for day in range(problem.grid.n_days):
            for pair in range(problem.grid.pairs):
                start, end = (time.fromisoformat(s) for s in problem.grid.times[pair])
                slots[(day, pair)] = TimeSlot.objects.create(day=day, pair_number=pair + 1, start=start, end=end)
        for request in problem.requests.values():
            load = Load.objects.create(
                teacher=teachers[request.teacher_id], subject=subjects[request.discipline_id], kind=request.kind,
                room_type=request.room_type, weeks=request.weeks, per_week=request.per_week,
                status=Load.Status.APPROVED, signature=hashlib.sha256(f"demo-{request.id}".encode()).hexdigest(),
            )
            load.groups.set(groups[g] for g in request.group_ids)
        for pref in problem.preferences:
            room_ids = pref.params.get("rooms", [])
            buildings = pref.params.get("buildings", [])
            wish = Wish.objects.create(
                teacher=teachers[pref.teacher_id], kind=pref.kind, priority=pref.priority,
                status=Wish.Status.APPROVED, mandatory=pref.mandatory, hard=pref.is_hard,
                day=pref.params.get("day"), max_per_day=pref.params.get("n"),
                room=rooms[room_ids[0]] if room_ids else None, building=buildings[0] if buildings else "",
            )
            wish.slots.set(slots[tuple(slot)] for slot in pref.params.get("slots", []))
        self.stdout.write(self.style.SUCCESS(
            "Демо-данные созданы. Логины demo-admin, demo-teacher-1 …, demo-student."
        ))
