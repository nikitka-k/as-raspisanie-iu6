from io import BytesIO

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from openpyxl import Workbook, load_workbook

from scheduler import precheck, validate
from scheduler.constraints import default_soft
from web.models import Account, Audit, Classroom, Job, Load, Publication, StudyGroup, Subject, TimeSlot, Version, Wish
from web.services import current_problem, placement, process_job, restore

pytestmark = pytest.mark.django_db
PASSWORD = "Tests-Local_2026!schedule"


@pytest.fixture
def data():
    group = StudyGroup.objects.create(code="ИУ6-11", course=1, size=20)
    other = StudyGroup.objects.create(code="СЕКРЕТНАЯ", course=2, size=20)
    admin = Account.objects.create_superuser("dispatcher", password=PASSWORD, role=Account.Role.ADMIN)
    teacher = Account.objects.create_user("teacher", password=PASSWORD, role=Account.Role.TEACHER,
                                         display_name="Первый преподаватель")
    other_teacher = Account.objects.create_user("other", role=Account.Role.TEACHER, display_name="Второй преподаватель")
    student = Account.objects.create_user("student", password=PASSWORD, study_group=group)
    subject = Subject.objects.create(code="МАТ", name="Математика")
    room = Classroom.objects.create(number="101", building="А", capacity=45, type="regular")
    small = Classroom.objects.create(number="102", building="А", capacity=15, type="regular")
    times = [
        TimeSlot.objects.create(day=0, pair_number=1, start="08:30", end="10:05"),
        TimeSlot.objects.create(day=0, pair_number=2, start="10:15", end="11:50"),
        TimeSlot.objects.create(day=2, pair_number=1, start="08:30", end="10:05"),
    ]
    return locals()


def submit_load(client, data, **overrides):
    fields = {
        "subject": data["subject"].pk, "groups": [data["group"].pk], "kind": "practice",
        "weeks": "every", "room_type": "regular", "per_week": 1,
    }
    return client.post(reverse("teacher_items", args=["load"]), {**fields, **overrides})


def review_item(client, item_type, item_id, decision="approve", comment=""):
    return client.post(reverse("review", args=[item_type, item_id]), {"decision": decision, "comment": comment})


def build_fields(**overrides):
    fields = {"time_limit": 2, "iterations": 180, "seed": 1, "max_group_per_day": 6, "action": "start",
              **{r.code: r.weight for r in default_soft()}}
    return {**fields, **overrides}


def approved_load(client, data):
    client.force_login(data["teacher"])
    assert submit_load(client, data).status_code == 302
    load = Load.objects.get()
    client.force_login(data["admin"])
    assert review_item(client, "load", load.pk).status_code == 302
    return load


def draft(client):
    response = client.post(reverse("build"), build_fields())
    assert response.status_code == 302, response.content.decode()[:500]
    assert process_job()
    job = Job.objects.first()
    assert job.status == Job.Status.DONE
    return job.version


def test_end_to_end_workflow_and_access(client, data):
    assert client.get(reverse("schedule")).url == f'{reverse("login")}?next={reverse("schedule")}'
    assert client.login(username="teacher", password=PASSWORD)
    assert Account.objects.get(pk=data["teacher"].pk).password.startswith("argon2$")
    assert client.get(reverse("build")).status_code == 403
    assert client.get(reverse("admin:index")).status_code == 302
    assert submit_load(client, data, per_week=2, groups=[data["group"].pk, data["other"].pk]).status_code == 302
    load = Load.objects.get()
    assert load.status == Load.Status.PENDING
    wish_fields = {"kind": "avoid", "priority": 3, "mandatory": "on",
                   "slots": [data["times"][0].pk], "comment": "Недоступен"}
    assert client.post(reverse("teacher_items", args=["wish"]), wish_fields).status_code == 302
    wish = Wish.objects.get()

    client.force_login(data["admin"])
    assert review_item(client, "load", load.pk).status_code == 302
    assert review_item(client, "wish", wish.pk, "hard").status_code == 302
    assert current_problem().blocked[data["teacher"].pk] == {0}
    version = draft(client)
    plan = placement(version)
    assert len(plan) == 2 and {s for s, _ in plan.values()} == {1, 2}
    version.refresh_from_db()
    assert placement(version) == plan
    assert validate(restore(version.snapshot), plan) == []
    assert not Publication.objects.exists()
    assert client.get(reverse("version_quality", args=[version.pk])).status_code == 200
    bad = client.post(reverse("edit_version", args=[version.pk]),
                      {"action": "move", "lesson": 1, "slot": 0, "room": data["small"].pk})
    assert "ЖО-4".encode() in bad.content and "ЖО-7".encode() in bad.content
    assert Version.objects.count() == 1
    no_confirmation = client.post(reverse("edit_version", args=[version.pk]), {"action": "publish"})
    assert "Подтвердите публикацию".encode() in no_confirmation.content

    result = client.post(reverse("edit_version", args=[version.pk]), {"action": "pin", "lesson": 1})
    assert result.status_code == 302
    pinned = Version.objects.first()
    assert not restore(version.snapshot).lessons[1].pinned
    assert restore(pinned.snapshot).lessons[1].pinned == plan[1]
    rebuilt = draft(client)
    assert placement(rebuilt)[1] == plan[1]
    assert client.post(reverse("edit_version", args=[rebuilt.pk]),
                       {"action": "publish", "confirm": "yes"}).status_code == 302
    assert Publication.objects.get().version_id == rebuilt.pk
    assert Audit.objects.filter(action="Публикация").exists()
    later_draft = draft(client)
    assert later_draft.pk != rebuilt.pk and Publication.objects.get().version_id == rebuilt.pk
    unpinned_response = client.post(reverse("edit_version", args=[later_draft.pk]), {"action": "unpin", "lesson": 1})
    assert unpinned_response.status_code == 302
    assert restore(Version.objects.first().snapshot).lessons[1].pinned is None

    browser = Client()
    assert browser.login(username="student", password=PASSWORD)
    published = browser.get(reverse("schedule"), {"kind": "room", "entity": data["small"].pk})
    assert "Математика".encode() in published.content and "СЕКРЕТНАЯ".encode() not in published.content
    assert browser.get(reverse("version_schedule", args=[later_draft.pk])).status_code == 403
    assert browser.get(reverse("quality")).status_code == 403
    pdf = browser.get(reverse("export", args=["pdf"]))
    xlsx = browser.get(reverse("export", args=["xlsx"]))
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    sheet = load_workbook(BytesIO(xlsx.content)).active
    assert any("Математика" in str(c.value) for row in sheet for c in row)
    assert all("СЕКРЕТНАЯ" not in str(c.value) for row in sheet for c in row)

    browser.force_login(data["teacher"])
    assert "Первый преподаватель".encode() in browser.get(reverse("quality")).content
    assert "Второй преподаватель".encode() not in browser.get(reverse("quality")).content
    assert "СЕКРЕТНАЯ".encode() in browser.get(reverse("schedule")).content


def test_input_validation_and_replacement_after_rejection(client, data):
    client.force_login(data["teacher"])
    assert submit_load(client, data, per_week=0).status_code == 200
    assert submit_load(client, data, groups=["999"]).status_code == 200
    assert not Load.objects.exists()
    assert submit_load(client, data).status_code == 302
    assert "уже подана".encode() in submit_load(client, data).content
    assert client.post(reverse("teacher_items", args=["wish"]),
                       {"kind": "avoid", "slots": ["999"], "priority": 2, "mandatory": "on"}).status_code == 200
    assert not Wish.objects.exists()
    load = Load.objects.get()
    client.force_login(data["admin"])
    assert review_item(client, "load", load.pk, "reject").status_code == 200
    assert review_item(client, "load", load.pk, "reject", "Уточните объём").status_code == 302
    client.force_login(data["teacher"])
    assert submit_load(client, data, per_week=2).status_code == 302
    client.force_login(data["admin"])
    assert "новая заявка".encode() in review_item(client, "load", load.pk).content
    assert Load.objects.filter(status=Load.Status.REJECTED).count() == 1


def test_build_can_leave_laboratory_days_to_teachers(client, data, settings):
    practice = approved_load(client, data)
    client.force_login(data["teacher"])
    assert submit_load(client, data, kind="lab", room_type="lab").status_code == 302
    lab = Load.objects.get(kind="lab")
    Classroom.objects.create(number="201", building="А", capacity=45, type="lab")
    client.force_login(data["admin"])
    assert review_item(client, "load", lab.pk).status_code == 302

    version = draft(client)
    full = restore(version.snapshot)
    lab_id = next(i for i, lesson in full.lessons.items() if lesson.request_id == lab.pk)
    assert client.post(reverse("edit_version", args=[version.pk]), {"action": "pin", "lesson": lab_id}).status_code == 302
    pinned = Version.objects.first()
    assert restore(pinned.snapshot).lessons[lab_id].pinned is not None

    settings.SCHEDULE_BUILD_INITIAL = {"exclude_labs": True}
    form = client.get(reverse("build")).context["form"]
    assert form["exclude_labs"].value() is True
    response = client.post(reverse("build"), build_fields(source=pinned.pk, exclude_labs="on"))
    assert response.status_code == 302
    assert process_job()
    job = Job.objects.first()
    assert job.status == Job.Status.DONE
    result = restore(job.version.snapshot)
    assert result.exclude_labs and set(result.requests) == {practice.pk}
    assert not validate(result, placement(job.version))
    lab.refresh_from_db()
    assert lab.status == Load.Status.APPROVED
    rendered = client.get(reverse("version_schedule", args=[job.version_id]))
    assert "Даты лабораторных работ определяют преподаватели." in rendered.content.decode()

    settings.SCHEDULE_ACADEMIC_SEMESTER = 2
    issues = precheck(current_problem(exclude_labs=True))
    assert any(issue.code == "ДАННЫЕ-8" for issue in issues)


def test_build_can_ignore_wishes_and_keep_equipment_requirements(client, data, settings):
    load = approved_load(client, data)
    load.equipment = {"Доска": 1}
    load.equipment_wishes = {"Проектор": 1}
    load.save(update_fields=["equipment", "equipment_wishes"])
    room = data["room"]
    room.equipment = {"Доска": 1}
    room.save()
    wish = Wish.objects.create(teacher=data["teacher"], kind="avoid", hard=True, priority=3,
                               status=Wish.Status.APPROVED)
    wish.slots.set(data["times"])
    settings.SCHEDULE_ACADEMIC_SEMESTER = 2
    settings.SCHEDULE_BUILD_INITIAL = {"ignore_teacher_wishes": True}

    original = current_problem()
    assert original.requests[load.pk].equipment == {"Доска": 1}
    assert original.requests[load.pk].equipment_wishes == {"Проектор": 1}
    assert len(original.blocked[data["teacher"].pk]) == len(data["times"])
    strict = current_problem(ignore_teacher_wishes=True)
    assert not strict.blocked and strict.requests[load.pk].equipment == {"Доска": 1}
    assert not strict.requests[load.pk].equipment_wishes
    assert {issue.code for issue in precheck(strict)} == {"ДАННЫЕ-8"}
    assert client.get(reverse("build")).context["form"]["ignore_teacher_wishes"].value() is True

    pytest.importorskip("ortools")
    response = client.post(reverse("build"), build_fields(ignore_teacher_wishes="on", allow_single_group_pair="on"))
    assert response.status_code == 302
    assert process_job()
    job = Job.objects.first()
    assert job.status == Job.Status.DONE
    result = restore(job.version.snapshot)
    assert result.ignore_teacher_wishes and result.allow_single_group_pair
    assert not validate(result, placement(job.version))
    assert Wish.objects.filter(pk=wish.pk, hard=True).exists()
    load.refresh_from_db()
    assert load.equipment_wishes == {"Проектор": 1}


def test_infeasible_queue_stop_and_publication_stability(client, data):
    load = approved_load(client, data)
    published = draft(client)
    client.post(reverse("edit_version", args=[published.pk]), {"action": "publish", "confirm": "yes"})
    Load.objects.filter(pk=load.pk).update(per_week=8)
    result = client.post(reverse("build"), build_fields())
    assert "ДАННЫЕ-3".encode() in result.content
    assert Job.objects.count() == 1
    Load.objects.filter(pk=load.pk).update(per_week=1)
    assert client.post(reverse("build"), build_fields()).status_code == 302
    queued = Job.objects.first()
    assert client.get(reverse("stop_job", args=[queued.pk])).status_code == 405
    assert client.post(reverse("stop_job", args=[queued.pk])).status_code == 302
    queued.refresh_from_db()
    assert queued.status == Job.Status.STOPPED
    assert not process_job()
    assert Publication.objects.get().version_id == published.pk


def test_import_csv_xlsx_and_transaction_rollback(client, data):
    client.force_login(data["admin"])
    url = reverse("catalog_import")
    def upload(name, raw, catalog="groups"):
        return client.post(url, {"catalog": catalog, "file": SimpleUploadedFile(name, raw)})
    assert upload("groups.csv", b"code;course;size\nvalid;1;25\nbad;-1;20\n").status_code == 200
    assert not StudyGroup.objects.filter(code="valid").exists()
    assert "Строка 3".encode() in upload("groups.csv", b"code;course;size\nvalid;1;25\nbad;1;0\n").content
    assert upload("groups.csv", b"code;course;size\nvalid;1;25\n").status_code == 302
    assert "кодировке UTF-8".encode() in upload("bad.csv", b"\xff").content
    assert "Не удалось прочитать XLSX".encode() in upload("bad.xlsx", b"broken").content
    assert "Выберите справочник и файл".encode() in client.post(url, {"catalog": "groups"}).content
    wb = Workbook()
    wb.active.append(["code", "name"])
    wb.active.append(["ФИЗ", "Физика"])
    output = BytesIO()
    wb.save(output)
    assert upload("subjects.xlsx", output.getvalue(), "subjects").status_code == 302
    assert Subject.objects.get(code="ФИЗ").name == "Физика"


@pytest.mark.parametrize("bad_row", ("1;3;14:00;bad", "1;bad;14:00;15:30", "1;3;11:00;12:00"))
def test_bad_timegrid_import_reports_row_and_rolls_back(client, data, bad_row):
    client.force_login(data["admin"])
    content = f"day;pair_number;start;end\n2;1;08:30;10:05\n{bad_row}\n"
    response = client.post(reverse("catalog_import"), {
        "catalog": "timegrid",
        "file": SimpleUploadedFile("timegrid.csv", content.encode()),
    })
    assert response.status_code == 200
    assert "Строка 3" in response.content.decode()
    assert not TimeSlot.objects.filter(day=1).exists()


def test_create_teacher_in_catalog_and_sign_in(client, data):
    client.force_login(data["admin"])
    add = reverse("admin:web_account_add")
    assert client.get(add).status_code == 200
    assert client.post(add, {
        "username": "teacher-from-catalog", "role": Account.Role.TEACHER,
        "display_name": "Учебный преподаватель", "department": "Учебная кафедра",
        "usable_password": "true", "password1": PASSWORD, "password2": PASSWORD, "_save": "Сохранить",
    }).status_code == 302
    teacher = Account.objects.get(username="teacher-from-catalog")
    assert teacher.access_role == Account.Role.TEACHER
    assert teacher.password.startswith("argon2$")
    assert Client().login(username=teacher.username, password=PASSWORD)


def test_password_change_is_available_and_email_reset_is_unpublished(client, data):
    assert client.get(reverse("login")).status_code == 200
    assert client.get(reverse("logout")).status_code == 405
    assert client.get("/account/password_reset/").status_code == 404
    client.force_login(data["teacher"])
    url = reverse("password_change")
    assert client.get(url).status_code == 200
    new_password = PASSWORD + "-new"
    response = client.post(url, {"old_password": PASSWORD, "new_password1": new_password,
                                 "new_password2": new_password})
    assert response.url == reverse("password_change_done")
    assert Client().login(username=data["teacher"].username, password=new_password)


def test_even_odd_visible_same_cell_and_safe_xlsx(client, data):
    client.force_login(data["teacher"])
    assert submit_load(client, data, weeks="even").status_code == 302
    assert submit_load(client, data, weeks="odd").status_code == 302
    client.force_login(data["admin"])
    for load in Load.objects.all():
        assert review_item(client, "load", load.pk).status_code == 302
    Subject.objects.filter(pk=data["subject"].pk).update(name="=Математика")
    version = draft(client)
    response = client.get(reverse("version_export", args=[version.pk, "xlsx"]))
    sheet = load_workbook(BytesIO(response.content)).active
    nonempty = [c for row in sheet.iter_rows(min_row=3) for c in row[1:] if c.value and c.value != "—"]
    assert sum(c.value.count("=Математика") for c in nonempty) == 2
    assert all(c.data_type == "s" for c in nonempty)
    response = client.get(reverse("version_schedule", args=[version.pk]), {"week": "even"})
    assert "=Математика".encode() in response.content
    assert "нечётная неделя".encode() not in response.content


def test_admin_catalog_and_move_without_conflict(client, data):
    client.force_login(data["admin"])
    params = {"code": "ИУ6-Н", "course": 1, "size": 20, "_save": "Сохранить"}
    assert client.post(reverse("admin:web_studygroup_add"), params).status_code == 302
    extra = StudyGroup.objects.get(code=params["code"])
    change = reverse("admin:web_studygroup_change", args=[extra.pk])
    assert client.post(change, {**params, "size": 30}).status_code == 302
    extra.refresh_from_db()
    assert extra.size == 30
    delete = reverse("admin:web_studygroup_delete", args=[extra.pk])
    assert client.get(delete).status_code == 200
    assert StudyGroup.objects.filter(pk=extra.pk).exists()
    assert client.post(delete, {"post": "yes"}).status_code == 302
    assert not StudyGroup.objects.filter(pk=extra.pk).exists()

    load = approved_load(client, data)
    protected = reverse("admin:web_studygroup_delete", args=[data["group"].pk])
    assert client.post(protected, {"post": "yes"}).status_code == 200
    assert load.groups.get().pk == data["group"].pk
    build_page = client.get(reverse("build"))
    assert build_page.content.count(b'id="id_time_limit"') == 1
    version = draft(client)
    before = placement(version)
    slot = next(s for s in (0, 1, 2) if s != before[1][0])
    response = client.post(reverse("edit_version", args=[version.pk]),
                           {"action": "move", "lesson": 1, "slot": slot, "room": data["room"].pk})
    assert response.status_code == 302
    modified = Version.objects.first()
    assert modified.source_id == version.pk and placement(modified)[1] == (slot, data["room"].pk)
    version.refresh_from_db()
    assert placement(version) == before
    assert not validate(restore(modified.snapshot), placement(modified))


def test_ics_calendar_parity_and_bad_date(client, data):
    client.force_login(data["teacher"])
    for week in ("even", "odd"):
        assert submit_load(client, data, weeks=week).status_code == 302
    client.force_login(data["admin"])
    for item in Load.objects.all():
        assert review_item(client, "load", item.pk).status_code == 302
    version = draft(client)
    url = reverse("version_export", args=[version.pk, "ics"])
    params = {"action": "export", "start": "2026-11-16", "end": "2026-11-29", "anchor": "2026-11-16"}
    broken = client.get(url, {**params, "anchor": "2026-11-17"})
    assert "Выберите понедельник".encode() in broken.content
    result = client.get(url, params)
    assert result["Content-Type"].startswith("text/calendar")
    assert result.content.count(b"BEGIN:VEVENT") == 2
    assert b"SUMMARY:" in result.content
    assert b"DTSTART:2026111" in result.content and b"DTSTART:2026112" in result.content
    assert all(len(line) <= 75 for line in result.content.split(b"\r\n"))
