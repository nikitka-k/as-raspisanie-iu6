"""Serve a temporary protected, read-only view of selected timetables."""
import base64
from collections import defaultdict
import fcntl
import hmac
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import signal
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from threading import Thread
import time
from urllib.parse import parse_qs, urlencode, urlsplit

ROOT = Path(__file__).resolve().parent
SHARE = ROOT / ".share"
USERNAME = "teacher"
REALM = 'Basic realm="IU6 schedule"'
URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com\b")
SECTION_NAMES = {"group": "Группы", "teacher": "Преподаватели", "room": "Аудитории"}
WEEKS = {"all": "Обе недели", "even": "Чётная", "odd": "Нечётная"}


@dataclass(frozen=True)
class SharedSchedule:
    version: int
    grid: object
    options: dict
    lessons: dict
    military: dict
    placed: int
    total: int
    labs_placed: int
    labs_total: int
    exclude_labs: bool
    css: str


class UnknownVersion(LookupError):
    pass


def load_schedules():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "web.settings")
    import django
    django.setup()
    from django.conf import settings

    config = settings.DATABASES["default"]
    if config["ENGINE"] != "django.db.backends.sqlite3":
        raise RuntimeError("Внешний просмотр поддерживает локальную базу SQLite.")
    database = Path(config["NAME"]).resolve()
    versions = settings.SCHEDULE_SHARED_VERSIONS
    with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as db:
        if versions:
            rows = []
            for version in versions:
                row = db.execute("SELECT id, snapshot, placement FROM web_version WHERE id = ?", (version,)).fetchone()
                if row is None:
                    raise RuntimeError(f"В базе нет версии расписания №{version}.")
                rows.append(row)
        else:
            rows = db.execute("SELECT id, snapshot, placement FROM web_version ORDER BY id DESC LIMIT 1").fetchall()
    if not rows:
        raise RuntimeError("В приложении пока нет сохранённого расписания.")
    css = (ROOT / "web" / "static" / "web" / "main.css").read_text()
    return {str(row[0]): build_schedule(row, css) for row in rows}


def build_schedule(row, css):
    from scheduler.model import KIND_RU, LAB, WEEK_RU
    from web.services import restore

    version, data, placement = row
    problem = restore(json.loads(data))
    plan = {int(lid): tuple(position) for lid, position in json.loads(placement).items()}
    options = {
        "group": {g.id: g.code for g in problem.groups.values()},
        "teacher": {t.id: t.name for t in problem.teachers.values()},
        "room": {r.id: f"{r.name} · {r.building}" for r in problem.rooms.values()},
    }
    military = {g.id: g.military_day for g in problem.groups.values() if g.military_day is not None}
    by_section = defaultdict(list)
    for lid, (slot, room) in sorted(plan.items(), key=lambda item: (item[1][0], item[0])):
        lesson = problem.lessons[lid]
        request = problem.requests[lesson.request_id]
        teachers = ", ".join(problem.teachers[t].name for t in lesson.teacher_ids)
        groups = ", ".join(problem.groups[g].code for g in lesson.group_ids)
        location = problem.rooms[room]
        week_label = WEEK_RU[lesson.weeks]
        if request.period_start:
            week_label += f", с {request.period_start}"
        if request.period_end:
            week_label += f", до {request.period_end}"
        entry = {
            "subject": problem.disciplines[lesson.discipline_id].name,
            "kind": KIND_RU[lesson.kind],
            "week": week_label,
            "room": f"{location.name} · {location.building}",
            "time": "–".join(problem.grid.time_at(slot)),
        }
        for mode, ids, details in (("group", lesson.group_ids, teachers),
                                   ("teacher", lesson.teacher_ids, groups),
                                   ("room", (room,), f"{teachers} · {groups}")):
            for entity in ids:
                by_section[mode, entity].append((slot, lesson.weeks, {**entry, "details": details}))
    options = {
        mode: sorted(((key, label) for key, label in items.items() if (mode, key) in by_section),
                     key=lambda item: item[1])
        for mode, items in options.items()
    }
    return SharedSchedule(
        version, problem.grid, options, by_section, military, len(plan), len(problem.lessons),
        sum(problem.lessons[lid].kind == LAB for lid in plan),
        sum(lesson.kind == LAB for lesson in problem.lessons.values()), problem.exclude_labs, css,
    )


def render_page(schedules, raw_query):
    from django.template.loader import render_to_string

    query = parse_qs(raw_query, max_num_fields=12)
    default_version = next(iter(schedules))
    version = query.get("version", [default_version])[0]
    if version not in schedules:
        raise UnknownVersion
    schedule = schedules[version]
    mode = query.get("mode", ["group"])[0]
    mode = mode if mode in SECTION_NAMES else "group"
    week = query.get("week", ["all"])[0]
    week = week if week in WEEKS else "all"
    selected_key = query.get("entity", [""])[0]
    options = schedule.options[mode]
    default = next((key for key, _ in options if schedule.lessons.get((mode, key))), None)
    if default is None and options:
        default = options[0][0]
    entity = next((key for key, _ in options if str(key) == selected_key), default)
    military_day = schedule.military.get(entity) if mode == "group" else None
    cells = defaultdict(list)
    for slot, parity, entry in schedule.lessons.get((mode, entity), ()):
        if week == "all" or parity in (week, "every"):
            cells[slot].append(entry)
    grid = schedule.grid
    rows = []
    for pair in range(grid.pairs):
        entries = []
        for day, name in enumerate(grid.days):
            slot = grid.slot(day, pair)
            entries.append((name, grid.contains(slot) and day != military_day, cells[slot]))
        rows.append((pair + 1, entries))
    return render_to_string("web/shared_schedule.html", {
        "schedule": schedule,
        "sections": [(key, title, urlencode({"version": version, "mode": key, "week": week}))
                     for key, title in SECTION_NAMES.items()],
        "versions": [(item, urlencode({"version": key, "mode": mode, "week": week, "entity": entity}))
                     for key, item in schedules.items()],
        "mode": mode, "week": week, "weeks": WEEKS.items(), "options": options, "entity": entity,
        "title": dict(options).get(entity, "Расписание"),
        "days": grid.days, "rows": rows,
        "military_day_label": grid.days[military_day] if military_day is not None else "",
    })


def make_handler(schedules, password):
    token = b"Basic " + base64.b64encode(f"{USERNAME}:{password}".encode())

    class ScheduleHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.serve_view(write=True)

        def do_HEAD(self):
            self.serve_view(write=False)

        def serve_view(self, write):
            supplied = self.headers.get("Authorization", "").encode("utf-8")
            query = urlsplit(self.path)
            challenge = not hmac.compare_digest(token, supplied)
            if challenge:
                status, page = HTTPStatus.UNAUTHORIZED, "<p>Введите логин и пароль для просмотра расписания.</p>"
            elif query.path != "/":
                status, page = HTTPStatus.NOT_FOUND, "<p>Доступна страница расписания.</p>"
            else:
                try:
                    page = render_page(schedules, query.query)
                    status = HTTPStatus.OK
                except UnknownVersion:
                    status, page = HTTPStatus.NOT_FOUND, "<p>Эта версия недоступна по ссылке.</p>"
                except ValueError:
                    status, page = HTTPStatus.BAD_REQUEST, "<p>Некорректный запрос.</p>"
            body = page.encode()
            self.send_response(status)
            if challenge:
                self.send_header("WWW-Authenticate", REALM)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("X-Robots-Tag", "noindex, nofollow")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")
            self.end_headers()
            if write:
                self.wfile.write(body)

        def log_message(self, *_):
            pass

    return ScheduleHandler


def get_public_url(process, logs):
    deadline = time.monotonic() + 40
    while process.poll() is None and time.monotonic() < deadline:
        content = logs.read_text(errors="replace")
        match = URL_RE.search(content)
        if match and "Registered tunnel connection" in content:
            return match.group()
        time.sleep(0.35)
    diagnostics = "\n".join(logs.read_text(errors="replace").splitlines()[-4:])
    raise RuntimeError(f"Внешняя ссылка пока недоступна.\n{diagnostics}")


def main():
    cloudflared = shutil.which("cloudflared") or SHARE / "cloudflared"
    if not os.access(cloudflared, os.X_OK):
        raise RuntimeError("Установите cloudflared или положите исполняемый файл в .share.")
    schedules = load_schedules()
    comparison = len(schedules) > 1
    activity = SHARE / ("comparison.json" if comparison else "active.json")
    lock_path = SHARE / ("comparison.lock" if comparison else "share.lock")
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Показ уже запущен. Ссылка и пароль находятся в его окне Терминала.")
            return
        activity.unlink(missing_ok=True)
        (SHARE / "last-error.txt").unlink(missing_ok=True)
        password = secrets.token_urlsafe(16)
        with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(schedules, password)) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            port = server.server_address[1]
            with tempfile.TemporaryDirectory(prefix="iu6-view-") as directory:
                logs = Path(directory) / "tunnel.log"
                with logs.open("w") as log:
                    tunnel = subprocess.Popen([str(cloudflared), "tunnel", "--protocol", "http2",
                                               "--url", f"http://127.0.0.1:{port}"], stdout=log,
                                              stderr=subprocess.STDOUT, start_new_session=True)
                try:
                    origin = get_public_url(tunnel, logs)
                    with os.fdopen(os.open(activity, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as state:
                        json.dump({"url": origin + "/", "username": USERNAME, "password": password,
                                   "versions": [item.version for item in schedules.values()]}, state)
                    print(f"\nСсылка для преподавателя  {origin}/\nЛогин  {USERNAME}\nПароль  {password}\n\n"
                          "Доступ закроется после Ctrl+C или выключения Mac.", flush=True)
                    if tunnel.wait() != 0:
                        raise RuntimeError("Внешнее подключение закрылось. Откройте показ заново.")
                finally:
                    activity.unlink(missing_ok=True)
                    if tunnel.poll() is None:
                        tunnel.terminate()
                        try:
                            tunnel.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            tunnel.kill()
                            tunnel.wait()
                    server.shutdown()


def interrupt(*_):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGHUP, interrupt)
    signal.signal(signal.SIGTERM, interrupt)
    SHARE.mkdir(mode=0o700, exist_ok=True)
    try:
        main()
    except KeyboardInterrupt:
        print("\nПоказ расписания остановлен.")
    except (OSError, RuntimeError) as error:
        (SHARE / "last-error.txt").write_text(str(error))
        sys.exit(str(error))
