import hashlib
import json
from collections import defaultdict
from functools import wraps

from django.contrib import messages
from django.contrib.admin.models import LogEntry
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from scheduler import precheck, quality_report
from scheduler import model as core
from scheduler.constraints import default_soft
from scheduler.institution import geometry_block

from . import exports
from .forms import BuildForm, CalendarForm, LoadForm, ReviewForm, WishForm
from .models import Account, Audit, DAYS, HARD_KINDS, Job, Load, Publication, Subject, TimeSlot, Version, Wish
from .services import current_problem, log, modify_version, placement, publish, restore, snapshot


def role_required(*roles):
    def decorator(view):
        @login_required
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if request.user.access_role not in roles:
                raise PermissionDenied("У вашей роли нет доступа к этому действию.")
            return view(request, *args, **kwargs)
        return wrapped
    return decorator


ADMIN, TEACHER, STUDENT = Account.Role.ADMIN, Account.Role.TEACHER, Account.Role.STUDENT


def current_version():
    pointer = Publication.objects.select_related("version").filter(pk=1).first()
    return pointer.version if pointer else None


@login_required
def home(request):
    role = request.user.access_role
    version = current_version()
    context = {"role": role, "published": version}
    if role == ADMIN:
        context.update(pending=Load.objects.filter(status=Load.Status.PENDING).count()
                       + Wish.objects.filter(status=Wish.Status.PENDING).count(),
                       latest=Version.objects.first(), job=Job.objects.first())
    if role == TEACHER:
        context.update(loads=Load.objects.filter(teacher=request.user).select_related("subject")[:5],
                       wishes=Wish.objects.filter(teacher=request.user)[:5])
    return render(request, "web/home.html", context)


@role_required(TEACHER)
def teacher_items(request, item_type):
    if item_type == "load":
        model, form_class, title = Load, LoadForm, "Заявки на нагрузку"
    elif item_type == "wish":
        model, form_class, title = Wish, WishForm, "Пожелания"
    else:
        raise Http404
    form = form_class(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                item = form.save(commit=False)
                item.teacher = request.user
                if model is Load:
                    data = form.cleaned_data
                    code = item.subject.code if item.subject else item.proposed_code
                    values = (item.teacher_id, code, item.kind, item.weeks,
                              sorted(g.pk for g in data["groups"]))
                    item.signature = hashlib.sha256(json.dumps(values).encode()).hexdigest()
                    active = Load.objects.filter(teacher=item.teacher, kind=item.kind, weeks=item.weeks
                                                 ).exclude(status=Load.Status.REJECTED)
                    if item.subject_id:
                        active = active.filter(Q(subject_id=item.subject_id) | Q(subject__isnull=True, proposed_code=code))
                    else:
                        active = active.filter(proposed_code=code)
                    group_ids = values[-1]
                    if any(sorted(g.pk for g in load.groups.all()) == group_ids
                           for load in active.prefetch_related("groups")):
                        raise ValueError("Такая нагрузка уже подана. Укажите её объём в одной заявке.")
                    previous = Load.objects.select_for_update().filter(signature=item.signature).first()
                    if previous and previous.status != Load.Status.REJECTED:
                        raise ValueError("Такая нагрузка уже подана. Укажите её объём в одной заявке.")
                    if previous:
                        previous.signature = hashlib.sha256(f"rejected:{previous.pk}".encode()).hexdigest()
                        previous.save(update_fields=["signature"])
                    item.save()
                    form.save_m2m()
                else:
                    item.save()
                    slots = form.cleaned_data["slots"] if item.kind in (core.PREF_PREFERRED, core.PREF_AVOID) else []
                    item.slots.set(slots)
                log(request.user, "Подача заявки" if model is Load else "Подача пожелания", f"Запись {item.pk}")
            messages.success(request, "Отправлено на рассмотрение.")
            return redirect("teacher_items", item_type=item_type)
        except ValueError as exc:
            form.add_error(None, str(exc))
        except IntegrityError:
            form.add_error(None, "Данные изменились или такая нагрузка уже подана. Обновите страницу.")
    grid = []
    days = []
    if model is Wish:
        slots = list(TimeSlot.teaching_slots())
        by_position = {(s.day, s.pair_number): s for s in slots}
        day_ids = sorted({s.day for s in slots})
        days = [DAYS[day] for day in day_ids]
        selected = {str(x) for x in request.POST.getlist("slots")}
        grid = [(p, [(s, str(s.pk) in selected) if (s := by_position.get((d, p))) else (None, False)
                     for d in day_ids]) for p in range(1, max((s.pair_number for s in slots), default=0) + 1)]
    return render(request, "web/teacher_items.html", {
        "form": form, "items": model.objects.filter(teacher=request.user), "title": title,
        "item_type": item_type, "days": days, "grid": grid,
    })


@role_required(ADMIN)
def review_queue(request):
    return render(request, "web/review_queue.html", {
        "loads": Load.objects.select_related("teacher", "subject"),
        "wishes": Wish.objects.select_related("teacher"),
    })


@role_required(ADMIN)
def review(request, item_type, item_id):
    models = {"load": Load, "wish": Wish}
    if item_type not in models:
        raise Http404
    model = models[item_type]
    item = get_object_or_404(model, pk=item_id)
    form = ReviewForm(request.POST if request.method == "POST" else None)
    if model is Load or item.kind not in HARD_KINDS or item.priority != 3:
        form.fields["decision"].choices = form.fields["decision"].choices[:2]
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                item = model.objects.select_for_update().get(pk=item_id)
                decision = form.cleaned_data["decision"]
                if model is Load and decision == "approve":
                    replaced = hashlib.sha256(f"rejected:{item.pk}".encode()).hexdigest()
                    if item.signature == replaced:
                        raise ValueError("На эту нагрузку уже подана новая заявка. Рассмотрите новую запись.")
                if model is Load and decision == "approve" and not item.subject_id:
                    subject, _ = Subject.objects.get_or_create(
                        code=item.proposed_code, defaults={"name": item.proposed_name},
                    )
                    if subject.name != item.proposed_name:
                        raise ValueError("Код уже связан с другой дисциплиной. Отклоните заявку с пояснением.")
                    item.subject = subject
                item.status = model.Status.REJECTED if decision == "reject" else model.Status.APPROVED
                item.review_comment = form.cleaned_data["comment"]
                if model is Wish:
                    item.hard = decision == "hard"
                item.save()
                log(request.user, "Рассмотрение заявки" if model is Load else "Рассмотрение пожелания",
                    f"Запись {item.pk}, {item.get_status_display()}")
            messages.success(request, "Решение сохранено.")
            return redirect("review_queue")
        except ValueError as exc:
            form.add_error(None, str(exc))
    return render(request, "web/review.html", {"item": item, "form": form, "item_type": item_type})


@role_required(ADMIN)
def build(request):
    latest = Version.objects.first()
    versions = Version.objects.all()[:100]
    form = BuildForm(request.POST if request.method == "POST" else None)
    issues = None
    selected = request.POST.get("source", str(latest.pk) if latest else "")
    if request.method == "POST" and form.is_valid():
        try:
            source = get_object_or_404(Version, pk=int(selected)) if selected else None
            if source is None and latest is not None:
                source = latest
            opts = form.cleaned_data
            problem = current_problem(opts["max_group_per_day"], source, exclude_labs=opts["exclude_labs"],
                                      ignore_teacher_wishes=opts["ignore_teacher_wishes"],
                                      allow_single_group_pair=opts.get("allow_single_group_pair", False),
                                      allow_preferred_slot_exceptions=opts.get("allow_preferred_slot_exceptions", False))
            issues = precheck(problem)
            if request.POST.get("action") == "start" and (problem.academic_semester or not issues):
                with transaction.atomic():
                    job = Job.objects.create(author=request.user, source=source, snapshot=snapshot(problem), options={
                        "time_limit": opts["time_limit"], "iterations": opts["iterations"], "seed": opts["seed"],
                        "allow_preferred_slot_exceptions": opts.get("allow_preferred_slot_exceptions", False),
                        "weights": {rule.code: opts[rule.code] for rule in default_soft()},
                    })
                    log(request.user, "Запуск построения", f"Задание {job.pk}")
                return redirect("job", pk=job.pk)
            if not issues:
                messages.success(request, f"Предварительная проверка пройдена. Занятий: {len(problem.lessons)}.")
        except ValueError as exc:
            form.add_error(None, str(exc))
    return render(request, "web/build.html", {
        "form": form, "issues": issues, "versions": versions, "selected": selected, "jobs": Job.objects.all()[:10],
        "settings_fields": [form[name] for name in ("time_limit", "iterations", "seed", "max_group_per_day")],
        "scope_fields": [form[name] for name in ("exclude_labs", "ignore_teacher_wishes",
                                                  "allow_preferred_slot_exceptions", "allow_single_group_pair")
                         if name in form.fields],
        "weight_fields": [form[rule.code] for rule in default_soft()],
    })


@role_required(ADMIN)
def job(request, pk):
    item = get_object_or_404(Job, pk=pk)
    response = render(request, "web/job.html", {
        "job": item, "waiting": item.status in (Job.Status.RUNNING, Job.Status.QUEUED) and not item.stop_requested,
        "polling": item.status in (Job.Status.RUNNING, Job.Status.QUEUED),
    })
    response["Cache-Control"] = "no-store"
    return response


@role_required(ADMIN)
@require_POST
def stop_job(request, pk):
    with transaction.atomic():
        item = get_object_or_404(Job.objects.select_for_update(), pk=pk)
        if item.status in (Job.Status.RUNNING, Job.Status.QUEUED):
            item.stop_requested = True
            if item.status == Job.Status.QUEUED:
                item.status = Job.Status.STOPPED
            item.save(update_fields=["stop_requested", "status"])
            log(request.user, "Остановка построения", f"Задание {item.pk}")
    return redirect("job", pk=pk)


@role_required(ADMIN)
def versions(request):
    return render(request, "web/versions.html", {"versions": Version.objects.select_related("author"), "published": current_version()})


@role_required(ADMIN)
def edit_version(request, pk):
    version = get_object_or_404(Version, pk=pk)
    problem = restore(version.snapshot)
    plan = placement(version)
    errors = []
    selected = request.POST.get("lesson", "")
    if request.method == "POST":
        try:
            action = request.POST.get("action")
            if action == "publish":
                if request.POST.get("confirm") != "yes":
                    raise ValueError("Подтвердите публикацию.")
                publish(version, request.user)
                messages.success(request, f"Версия {version.pk} опубликована.")
                return redirect("versions")
            lesson = int(selected)
            slot = int(request.POST["slot"]) if action == "move" else None
            room = int(request.POST["room"]) if action == "move" else None
            saved = modify_version(version, request.user, action, lesson, slot, room)
            messages.success(request, f"Создана версия {saved.pk}. Проверка конфликтов пройдена.")
            return redirect("edit_version", pk=saved.pk)
        except (ValueError, KeyError) as exc:
            errors = str(exc).splitlines() if isinstance(exc, ValueError) else ["Укажите пару и аудиторию."]
    rows = [(lid, problem.describe(lid), problem.grid.label(plan[lid][0]), problem.rooms[plan[lid][1]],
             bool(problem.lessons[lid].pinned)) for lid in sorted(plan)]
    return render(request, "web/edit_version.html", {
        "version": version, "rows": rows, "errors": errors, "selected": selected,
        "slots": [(s, problem.grid.label(s)) for s in range(problem.grid.n_slots) if problem.grid.contains(s)],
        "rooms": problem.rooms.values(),
    })


def permitted_version(user, pk=None):
    if pk is not None:
        if user.access_role != ADMIN:
            raise PermissionDenied
        return get_object_or_404(Version, pk=pk)
    return current_version()


@login_required
def schedule(request, pk=None, fmt=None):
    version = permitted_version(request.user, pk)
    if version is None:
        if fmt:
            raise Http404
        return render(request, "web/schedule.html", {})
    problem = restore(version.snapshot)
    role = request.user.access_role
    objects = {"teacher": problem.teachers, "group": problem.groups, "room": problem.rooms}
    labels = {"teacher": "Преподаватель", "group": "Учебная группа", "room": "Аудитория"}
    if role == ADMIN:
        kind = request.GET.get("kind", "group")
        if kind not in objects:
            raise Http404
        try:
            entity = int(request.GET["entity"]) if request.GET.get("entity") else next(iter(objects[kind]), None)
        except ValueError as exc:
            raise Http404 from exc
    else:
        kind, entity = ("teacher", request.user.pk) if role == TEACHER else ("group", request.user.study_group_id)
    period = request.GET.get("week", "all")
    if period not in ("all", core.EVEN, core.ODD):
        raise Http404
    target = objects[kind].get(entity)
    if not target and (fmt or role == ADMIN and entity is not None):
        raise Http404

    def label(item):
        if kind == "group":
            return item.code
        if kind == "room":
            return f"{item.name} · {item.building}"
        return item.name

    title = f"{labels[kind]} · {label(target)}" if target else labels[kind]
    cells = defaultdict(list)
    events = []
    plan = placement(version)
    for lid, (slot, room_id) in sorted(plan.items()):
        lesson = problem.lessons[lid]
        matches = {"teacher": entity in lesson.teacher_ids, "group": entity in lesson.group_ids,
                   "room": room_id == entity}[kind]
        if not matches or (period != "all" and not lesson.mask & core.WEEK_MASK[period]):
            continue
        room = problem.rooms[room_id]
        time_label = "–".join(problem.grid.time_at(slot))
        entry = {
            "subject": problem.disciplines[lesson.discipline_id].name,
            "kind": core.KIND_RU[lesson.kind], "week": core.WEEK_RU[lesson.weeks],
            "details": ", ".join(problem.groups[g].code for g in lesson.group_ids)
            if kind == "teacher" else ", ".join(problem.teachers[t].name for t in lesson.teacher_ids),
            "room": f"{room.name} · {room.building}", "time": time_label,
        }
        short_block = geometry_block(problem, lesson)
        load_request = problem.requests[lesson.request_id]
        if short_block:
            entry["week"] += ", первые 8 недель семестра"
        if load_request.period_start:
            entry["week"] += f", с {load_request.period_start}"
        if load_request.period_end:
            entry["week"] += f", до {load_request.period_end}"
        if kind == "room":
            entry["details"] += " · " + ", ".join(problem.groups[g].code for g in lesson.group_ids)
        cells[slot].append(entry)
        if fmt == "ics":
            day, _ = problem.grid.split(slot)
            events.append({**entry, "day": DAYS.index(problem.grid.days[day]), "id": lid,
                           "times": problem.grid.time_at(slot), "weeks": lesson.weeks,
                           "block_start": problem.term_start if short_block else "",
                           "period_start": load_request.period_start, "period_end": load_request.period_end})
    grid = problem.grid
    military_day = target.military_day if target and kind == "group" else None
    military_day_label = grid.days[military_day] if military_day is not None else ""
    rows = []
    export_rows = []
    for pair in range(grid.pairs):
        entries = []
        export_row = [f"{pair + 1}-я пара"]
        for day in range(grid.n_days):
            slot = grid.slot(day, pair)
            lessons = cells[slot]
            available = grid.contains(slot) and day != military_day
            entries.append((grid.days[day], available, lessons))
            if day == military_day:
                export_row.append("Военная подготовка" if pair == 0 else "—")
                continue
            export_row.append("\n\n".join(
                "\n".join((e["subject"], e["kind"], e["details"], e["room"], e["time"], e["week"]))
                for e in lessons
            ) if available else "—")
        rows.append((pair + 1, entries))
        export_rows.append(export_row)
    headers = ["Пара", *grid.days]
    if fmt == "ics":
        form = CalendarForm(request.GET if request.GET.get("action") == "export" else None)
        if form.is_valid():
            data = form.cleaned_data
            response = HttpResponse(exports.calendar(events, version.pk, data["start"], data["end"], data["anchor"]),
                                    content_type="text/calendar; charset=utf-8")
            response["Content-Disposition"] = f'attachment; filename="schedule-{version.pk}.ics"'
            response["Cache-Control"] = "private, no-store"
            return response
        return render(request, "web/calendar.html", {
            "form": form, "title": title, "kind": kind, "entity": entity, "period": period,
        })
    if fmt:
        formats = {
            "pdf": (exports.pdf, "application/pdf"),
            "xlsx": (exports.workbook, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        }
        if fmt not in formats:
            raise Http404
        writer, media = formats[fmt]
        response = HttpResponse(writer(title, headers, export_rows), content_type=media)
        response["Content-Disposition"] = f'attachment; filename="schedule-{version.pk}.{fmt}"'
        response["Cache-Control"] = "private, no-store"
        return response
    return render(request, "web/schedule.html", {
        "version": version, "title": title, "role": role, "target": target, "kind": kind,
        "kinds": labels.items(), "entities": [(i, label(e)) for i, e in objects[kind].items()],
        "entity": entity, "period": period, "days": grid.days, "rows": rows, "pk": pk,
        "military_day_label": military_day_label,
        "exclude_labs": problem.exclude_labs,
        "allow_single_group_pair": problem.allow_single_group_pair,
    })


@role_required(ADMIN, TEACHER)
def quality(request, pk=None):
    version = permitted_version(request.user, pk)
    if not version:
        return render(request, "web/quality.html", {})
    problem = restore(version.snapshot)
    report = quality_report(problem, placement(version), weights=version.weights)
    if request.user.access_role == TEACHER:
        report = {"teachers": {request.user.pk: report["teachers"].get(request.user.pk)}}
    return render(request, "web/quality.html", {"report": report, "version": version,
                                                "teacher_rows": [t for t in report["teachers"].values() if t]})


@role_required(ADMIN)
def audit(request):
    return render(request, "web/audit.html", {
        "entries": Audit.objects.select_related("actor")[:200],
        "catalog_entries": LogEntry.objects.select_related("user", "content_type")[:200],
    })


@role_required(ADMIN)
def catalog_import(request):
    from .imports import CATALOGS, import_records

    error = ""
    if request.method == "POST":
        kind, file = request.POST.get("catalog"), request.FILES.get("file")
        try:
            if kind not in CATALOGS or file is None:
                raise ValueError("Выберите справочник и файл.")
            if kind == "teachers" and not request.user.is_superuser:
                raise PermissionDenied
            count = import_records(request.user, kind, file)
            messages.success(request, f"Импортировано записей: {count}.")
            return redirect("catalog_import")
        except ValueError as exc:
            error = str(exc)
        except IntegrityError:
            error = "Найдены повторяющиеся записи. Обновите файл и повторите импорт."
    catalogs = {kind: val for kind, val in CATALOGS.items()
                if kind != "teachers" or request.user.is_superuser}
    return render(request, "web/import.html", {"catalogs": catalogs.items(), "error": error})
