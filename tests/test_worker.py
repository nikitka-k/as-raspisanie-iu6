import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
from django.core.management.base import CommandError

from web.management.commands.run_scheduler import worker_lock


def test_sqlite_worker_lock_is_exclusive_and_released(tmp_path):
    path = tmp_path / "schedule.sqlite3"
    database = SimpleNamespace(vendor="sqlite", settings_dict={"NAME": path})

    with worker_lock(database):
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE sample (version integer)")
        with pytest.raises(CommandError, match="Обработчик очереди уже запущен"):
            with worker_lock(database):
                pytest.fail("Второй обработчик захватил блокировку")

    with worker_lock(database):
        pass
