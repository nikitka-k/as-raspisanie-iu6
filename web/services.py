import time
from collections import defaultdict
from dataclasses import asdict
from threading import Event

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from scheduler import Solver, diagnose_unplaced, precheck, validate
from scheduler import model as core
from scheduler.diagnostics import Issue

from .models import (Account, Audit, Classroom, CourseMilitaryDay, DAYS, GroupUnavailability, Job, Load,
                     Publication, StudyGroup, Subject, TimeSlot, Version, Wish)


def log(actor, action, details=""):
    Audit.objects.create(actor=actor, action=action, details=str(details)[:300])


def snapshot(problem):
    return {
        "grid": asdict(problem.grid),
        "groups": [asdict(g) for g in problem.groups.values()],
        "teachers": [asdict(t) for t in problem.teachers.values()],
        "rooms": [asdict(r) for r in problem.rooms.values()],
        "disciplines": [asdict(d) for d in problem.disciplines.values()],
        "requests": [asdict(r) for r in problem.requests.values()],
        "preferences": [asdict(p) for p in problem.preferences],
        "max_group_per_day": problem.max_group_per_day,
        "academic_semester": problem.academic_semester,
        "term_start": problem.term_start,
        "exclude_labs": problem.exclude_labs,
        "ignore_teacher_wishes": problem.ignore_teacher_wishes,
        "allow_single_group_pair": problem.allow_single_group_pair,
    }


def restore(data):
    grid_data = dict(data["grid"])
    if grid_data.get("slot_times") is not None:
        grid_data["slot_times"] = {int(s): tuple(times) for s, times in grid_data["slot_times"].items()}
    requests = [
        core.LoadRequest(**{**r, "group_ids": tuple(r["group_ids"]),
                            "co_teacher_ids": tuple(r.get("co_teacher_ids", ())),
                            "pinned": tuple(tuple(pos) if pos is not None else None for pos in r["pinned"])})
        for r in data["requests"]
    ]
    return core.Problem(
        core.TimeGrid(**grid_data), [core.Group(**g) for g in data["groups"]],
        [core.Teacher(**t) for t in data["teachers"]],
        [core.Room(**{**r, "sections": tuple(r.get("sections", ()))}) for r in data["rooms"]],
        [core.Discipline(**d) for d in data["disciplines"]], requests,
        [core.Preference(**p) for p in data["preferences"]], data["max_group_per_day"],
        data.get("academic_semester"), data.get("term_start", ""),
        exclude_labs=data.get("exclude_labs", False),
        ignore_teacher_wishes=data.get("ignore_teacher_wishes", False),
        allow_single_group_pair=data.get("allow_single_group_pair", False),
    )


def placement(version):
    return {int(lid): tuple(value) for lid, value in version.placement.items()}


def active_grid():
    slots = list(TimeSlot.teaching_slots())
    if not slots:
        raise ValueError("Заполните сетку учебного времени в справочниках.")
    days = sorted({slot.day for slot in slots})
    index = {day: i for i, day in enumerate(days)}
    pairs = max(slot.pair_number for slot in slots)
    slot_times = {index[s.day] * pairs + s.pair_number - 1:
                  (s.start.strftime("%H:%M"), s.end.strftime("%H:%M")) for s in slots}
    return core.TimeGrid(days=tuple(DAYS[d] for d in days), pairs=pairs,
                         slot_times=slot_times, weekdays=tuple(days)), index


def current_problem(max_group=6, source=None, *, exclude_labs=False, ignore_teacher_wishes=False,
                    allow_single_group_pair=False, allow_preferred_slot_exceptions=False):
    grid, day_index = active_grid()
    military_days = dict(CourseMilitaryDay.objects.values_list("course", "day"))
    unavailable = defaultdict(list)
    for gid, day, weeks in GroupUnavailability.objects.values_list("group_id", "day", "weeks"):
        if day is None or day in day_index:
            unavailable[gid].append((day_index.get(day), weeks))
    groups = [core.Group(g.pk, g.code, g.size, g.course,
                         g.period_start.isoformat() if g.period_start else "",
                         g.period_end.isoformat() if g.period_end else "",
                         day_index.get(military_days.get(g.course)), tuple(unavailable[g.pk]))
              for g in StudyGroup.objects.order_by("pk")]
    rooms = [core.Room(r.pk, r.number, r.building, r.capacity, r.type, tuple(r.uses),
                       r.equipment, r.department, tuple(r.sections))
             for r in Classroom.objects.filter(schedulable=True).order_by("pk")]
    teachers = [core.Teacher(t.pk, t.display_name, t.department, t.coordination_pending, t.building_changes) for t in
                Account.objects.filter(role=Account.Role.TEACHER).order_by("pk")]
    disciplines = [core.Discipline(d.pk, d.name, d.code, d.stream_lecture_building,
                                   d.department, d.university_wide, d.physical_education)
                   for d in Subject.objects.order_by("pk")]
    loads = Load.objects.filter(status=Load.Status.APPROVED)
    excluded_ids = set(loads.filter(kind=core.LAB).values_list("pk", flat=True)) if exclude_labs else set()
    if excluded_ids:
        loads = loads.exclude(pk__in=excluded_ids)
    pins = defaultdict(dict)
    if source:
        old = restore(source.snapshot)
        counters = defaultdict(int)
        for lesson in old.lessons.values():
            index = counters[lesson.request_id]
            counters[lesson.request_id] += 1
            if lesson.pinned is None or exclude_labs and (
                lesson.kind == core.LAB or lesson.request_id in excluded_ids
            ):
                continue
            slot, rid = lesson.pinned
            day, pair = old.grid.split(slot)
            label = old.grid.days[day]
            if label not in grid.days or pair >= grid.pairs:
                raise ValueError("Закреплённая пара исчезла из сетки. Снимите закрепление в версии-источнике.")
            new_slot = grid.slot(grid.days.index(label), pair)
            if not grid.contains(new_slot) or old.grid.time_at(slot) != grid.time_at(new_slot):
                raise ValueError("Время закреплённой пары изменилось. Снимите закрепление в версии-источнике.")
            pins[lesson.request_id][index] = new_slot, rid
    requests = []
    for r in loads.prefetch_related("groups", "co_teachers").order_by("pk"):
        r_pins = pins.pop(r.pk, {})
        if any(i >= r.per_week for i in r_pins):
            raise ValueError("Сократилась нагрузка с закреплёнными занятиями. Снимите закрепление.")
        if not r.subject_id:
            raise ValueError("У утверждённой заявки должна быть дисциплина.")
        requests.append(core.LoadRequest(
            r.pk, r.teacher_id, r.subject_id, r.kind, tuple(sorted(g.pk for g in r.groups.all())),
            r.per_week, r.weeks, r.room_type,
            tuple(r_pins.get(i) for i in range(max(r_pins, default=-1) + 1)),
            r.academic_hours, r.equipment, tuple(sorted(t.pk for t in r.co_teachers.all())),
            r.period_start.isoformat() if r.period_start else "", r.period_end.isoformat() if r.period_end else "",
            equipment_wishes={} if ignore_teacher_wishes else r.equipment_wishes,
        ))
    if pins:
        raise ValueError("Одна из закреплённых заявок больше не утверждена. Снимите закрепление.")
    wishes = Wish.objects.none() if ignore_teacher_wishes else Wish.objects.filter(status=Wish.Status.APPROVED)
    if exclude_labs:
        teacher_ids = {teacher for load in requests for teacher in (load.teacher_id, *load.co_teacher_ids)}
        wishes = wishes.filter(teacher_id__in=teacher_ids)
    prefs = []
    for w in wishes.prefetch_related("slots").order_by("pk"):
        flexible_time = allow_preferred_slot_exceptions and w.hard and w.kind == core.PREF_PREFERRED
        if w.kind in (core.PREF_PREFERRED, core.PREF_AVOID):
            allowed = [
                (day_index[s.day], s.pair_number - 1)
                for s in w.slots.all()
                if s.day in day_index and s.pair_number <= grid.pairs
                and grid.contains(grid.slot(day_index[s.day], s.pair_number - 1))
            ]
            if not allowed and not flexible_time:
                if w.kind == core.PREF_PREFERRED and w.hard:
                    raise ValueError(f"В обязательном пожелании № {w.pk} нет пар в действующей сетке.")
                continue
            params = {"slots": allowed}
        elif w.kind == core.PREF_FREE_DAY:
            if w.day not in day_index:
                continue
            params = {"day": day_index.get(w.day)}
        elif w.kind == core.PREF_MAX_PER_DAY:
            params = {"n": w.max_per_day}
        elif w.kind == core.PREF_ROOM:
            if w.room_id and not any(room.id == w.room_id for room in rooms) and not w.building:
                continue
            params = {"rooms": [w.room_id] if any(room.id == w.room_id for room in rooms) else [],
                      "buildings": [w.building] if w.building else []}
        else:
            params = {}
        prefs.append(core.Preference(w.pk, w.teacher_id, w.kind, params, w.priority,
                                     w.hard, w.hard, w.comment, flexible_time=flexible_time))
    return core.Problem(grid, groups, teachers, rooms, disciplines, requests, prefs, max_group,
                        settings.SCHEDULE_ACADEMIC_SEMESTER, settings.SCHEDULE_TERM_START, exclude_labs=exclude_labs,
                        ignore_teacher_wishes=ignore_teacher_wishes, allow_single_group_pair=allow_single_group_pair)


def modify_version(version, actor, action, lesson_id, slot=None, room=None):
    problem = restore(version.snapshot)
    plan = placement(version)
    lesson = problem.lessons.get(lesson_id)
    if lesson is None:
        raise ValueError("Выберите существующее занятие.")
    if action == "move":
        if lesson.pinned:
            raise ValueError("Занятие закреплено. Сначала снимите закрепление.")
        plan[lesson_id] = slot, room
    elif action in ("pin", "unpin"):
        request = problem.requests[lesson.request_id]
        siblings = [l.id for l in problem.lessons.values() if l.request_id == request.id]
        index = siblings.index(lesson_id)
        data = snapshot(problem)
        payload = next(r for r in data["requests"] if r["id"] == request.id)
        pins = list(request.pinned)
        pins.extend([None] * (index + 1 - len(pins)))
        pins[index] = plan[lesson_id] if action == "pin" else None
        payload["pinned"] = pins
        problem = restore(data)
    else:
        raise ValueError("Выберите допустимое действие.")
    violations = validate(problem, plan)
    if violations:
        raise ValueError("\n".join(f"{v.code} · {v.message}" for v in violations[:12]))
    with transaction.atomic():
        saved = Version.objects.create(
            author=actor, source=version, snapshot=snapshot(problem), placement=plan, weights=version.weights,
        )
        log(actor, {"move": "Перенос занятия", "pin": "Закрепление", "unpin": "Снятие закрепления"}[action],
            f"Версия {saved.pk}, занятие {lesson_id}")
    return saved


@transaction.atomic
def publish(version, actor):
    problem = restore(version.snapshot)
    if not problem.lessons or validate(problem, placement(version)):
        raise ValueError("Опубликовать можно только полное допустимое расписание.")
    version.published_at = timezone.now()
    version.save(update_fields=["published_at"])
    Publication.objects.update_or_create(pk=1, defaults={"version": version})
    log(actor, "Публикация", f"Версия {version.pk}")


class JobStop:
    def __init__(self, job_id, shutdown):
        self.job_id = job_id
        self.shutdown = shutdown
        self.next_check = 0
        self.stopped = False

    def is_set(self):
        if self.shutdown.is_set():
            return True
        if not self.stopped and time.monotonic() >= self.next_check:
            self.next_check = time.monotonic() + 0.15
            self.stopped = Job.objects.filter(pk=self.job_id, stop_requested=True).exists()
        return self.stopped


def process_job(shutdown=None):
    with transaction.atomic():
        job = Job.objects.select_for_update(skip_locked=connection.features.has_select_for_update_skip_locked).filter(
            status=Job.Status.QUEUED).order_by("pk").first()
        if job is None:
            return False
        job.status = Job.Status.RUNNING
        job.save(update_fields=["status"])
    stop = JobStop(job.pk, shutdown or Event())
    problem = restore(job.snapshot)
    options = job.options
    issues = precheck(problem)
    if stop.is_set() or issues:
        result = None
    else:
        if problem.academic_semester:
            from scheduler.institution_solver import solve_institution

            initial_placement = None
            if job.source_id:
                previous = restore(job.source.snapshot)
                if previous.grid == problem.grid and previous.requests == problem.requests:
                    initial_placement = placement(job.source)
            result = solve_institution(problem, seed=options["seed"], weights=options["weights"],
                                       time_limit=options["time_limit"], stop_event=stop,
                                       prefer_department=settings.SCHEDULE_PREFERRED_ROOM_DEPARTMENT,
                                       preferred_locations=getattr(settings, "SCHEDULE_PREFERRED_ROOM_LOCATIONS", ()),
                                       initial_placement=initial_placement)
        else:
            result = Solver(problem, seed=options["seed"], weights=options["weights"]).solve(
                time_limit=options["time_limit"], max_iterations=options.get("iterations"), stop_event=stop,
            )
        if not result.feasible and result.stopped_by != "stop":
            if result.stopped_by == "unknown":
                issues.append(Issue("warning", "ПОИСК-1",
                    "За отведённое время решатель не нашёл допустимого расписания. "
                    "Выполнимость для этих данных пока не установлена.",
                    ["Увеличить лимит времени и повторить построение"]))
            elif result.stopped_by == "infeasible":
                issues.append(Issue("error", "ПОИСК-2",
                    "Решатель подтвердил несовместимость действующих ограничений для полного расписания."))
            elif result.stopped_by == "model_invalid":
                issues.append(Issue("error", "ПОИСК-3",
                    "Решатель отклонил модель построения. Проверьте конфигурацию алгоритма."))
            else:
                issues.extend(diagnose_unplaced(problem, result.placement, result.unplaced))
    with transaction.atomic():
        job = Job.objects.select_for_update().get(pk=job.pk)
        stopped = stop.is_set() or job.stop_requested or (result and result.stopped_by == "stop")
        job.result = {"issues": [asdict(i) for i in issues]}
        if result is None and issues and problem.academic_semester:
            job.result.update(placed=0, total=len(problem.lessons), reason="precheck")
        if result:
            job.result.update(elapsed=result.elapsed, placed=len(result.placement), total=len(problem.lessons),
                              reason=result.stopped_by, violations=[v.message for v in result.violations[:20]])
            if options.get("allow_preferred_slot_exceptions"):
                job.result["preferred_time_exceptions"] = [
                    {"teacher": problem.teachers[tid].name, "slot": problem.grid.label(slot),
                     "time": "–".join(problem.grid.time_at(slot)), "lesson": problem.describe(lid)}
                    for lid, (slot, _) in sorted(result.placement.items())
                    for tid in problem.preferred_time_exceptions(problem.lessons[lid], slot)
                ]
        if result and result.feasible and not validate(problem, result.placement):
            job.version = Version.objects.create(
                author=job.author, source=job.source, snapshot=job.snapshot,
                placement=result.placement, weights=options["weights"],
            )
            log(job.author, "Создание черновика", f"Версия {job.version_id}")
        job.status = (Job.Status.STOPPED if stopped else Job.Status.DONE
                      if job.version_id else Job.Status.FAILED)
        job.save(update_fields=["status", "result", "version"])
    return True
