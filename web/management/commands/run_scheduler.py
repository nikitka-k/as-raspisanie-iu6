import logging
import signal
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Event

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from web.models import Job
from web.services import process_job

logger = logging.getLogger(__name__)
WORKER_LOCK = 431876022


@contextmanager
def worker_lock(database):
    if database.vendor == "sqlite":
        # Отдельный файл держит блокировку процесса и оставляет базу приложения доступной для записи.
        lock_path = str(Path(database.settings_dict["NAME"]).resolve()) + ".worker-lock"
        with closing(sqlite3.connect(lock_path, timeout=0)) as lock:
            try:
                lock.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                    raise CommandError("Обработчик очереди уже запущен.") from exc
                raise
            yield
        return

    with database.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [WORKER_LOCK])
        if not cursor.fetchone()[0]:
            raise CommandError("Обработчик очереди уже запущен.")
    yield


class Command(BaseCommand):
    help = "Обрабатывает очередь построения расписаний."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Обработать одно задание и завершиться.")

    def handle(self, *args, **options):
        shutdown = Event()

        def stop(*_):
            shutdown.set()

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        try:
            with worker_lock(connection):
                Job.objects.filter(status=Job.Status.RUNNING).update(status=Job.Status.QUEUED)
                while not shutdown.is_set():
                    try:
                        processed = process_job(shutdown)
                    except Exception:
                        logger.exception("Обработчик построения завершился с ошибкой")
                        Job.objects.filter(status=Job.Status.RUNNING).update(
                            status=Job.Status.FAILED, result={"issues": [{
                                "message": "Не удалось обработать задание. Проверьте журнал сервера и повторите построение.",
                                "suggestions": [],
                            }]},
                        )
                        if options["once"]:
                            raise CommandError("Ошибка построения, подробности в журнале.")
                        processed = True
                    if options["once"]:
                        return
                    if not processed:
                        shutdown.wait(0.5)
        finally:
            connection.close()
