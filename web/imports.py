import csv
from io import BytesIO, StringIO
from zipfile import BadZipFile, ZipFile

from django.core.exceptions import ValidationError
from django.db import transaction
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from .models import Account, Classroom, DAYS, StudyGroup, Subject, TimeSlot
from .services import log

CATALOGS = {
    "groups": ("Учебные группы", ("code", "course", "size")),
    "rooms": ("Аудитории", ("number", "building", "capacity", "type")),
    "subjects": ("Дисциплины", ("code", "name")),
    "teachers": ("Преподаватели", ("full_name", "department", "login")),
    "timegrid": ("Сетка времени", ("day", "pair_number", "start", "end")),
}


def read_rows(file):
    if file.size > 2_000_000:
        raise ValueError("Размер файла не должен превышать 2 МБ.")
    suffix = file.name.rsplit(".", 1)[-1].lower()
    try:
        data = file.read()
    except OSError as exc:
        raise ValueError("Не удалось прочитать загруженный файл. Повторите загрузку.") from exc
    if suffix == "csv":
        try:
            return list(csv.reader(StringIO(data.decode("utf-8-sig")), delimiter=";", strict=True))
        except (UnicodeError, csv.Error) as exc:
            raise ValueError("Сохраните CSV в кодировке UTF-8 с разделителем «;».") from exc
    if suffix == "xlsx":
        try:
            with ZipFile(BytesIO(data)) as archive:
                if sum(info.file_size for info in archive.infolist()) > 12_000_000:
                    raise ValueError("Распакованный файл XLSX слишком велик.")
            workbook = load_workbook(BytesIO(data), read_only=True, data_only=False)
            try:
                sheet = workbook.active
                if not sheet or (sheet.max_row and sheet.max_row > 5001) or (sheet.max_column and sheet.max_column > 10):
                    raise ValueError("Проверьте число строк и столбцов в XLSX.")
                return [tuple(cell.value for cell in row) for row in
                        sheet.iter_rows(max_row=min(sheet.max_row or 5001, 5001), max_col=min(sheet.max_column or 10, 10))]
            finally:
                workbook.close()
        except (BadZipFile, InvalidFileException, KeyError, OSError, SyntaxError) as exc:
            raise ValueError("Не удалось прочитать XLSX. Откройте и пересохраните файл.") from exc
    raise ValueError("Загрузите файл CSV или XLSX.")


def value(raw):
    return "" if raw is None else str(raw).strip()


def make_record(kind, row):
    if kind == "groups":
        return StudyGroup(**row)
    if kind == "rooms":
        return Classroom(**row)
    if kind == "subjects":
        return Subject(**row)
    if kind == "teachers":
        if not row["full_name"] or not row["login"]:
            raise ValidationError("Укажите ФИО и логин.")
        record = Account(username=row["login"], display_name=row["full_name"], department=row["department"],
                         role=Account.Role.TEACHER)
        record.set_unusable_password()
        return record
    day = row["day"]
    labels = {label.casefold(): i for i, label in enumerate(DAYS)}
    labels.update(dict(zip(("пн", "вт", "ср", "чт", "пт", "сб", "вс"), range(7))))
    # Числа в файле обозначают дни от 1 (понедельник) до 7.
    row["day"] = int(day) - 1 if day in {str(i) for i in range(1, 8)} else labels.get(day.casefold(), -1)
    return TimeSlot(**row)


@transaction.atomic
def import_records(actor, kind, file):
    expected = CATALOGS[kind][1]
    rows = read_rows(file)
    if not rows:
        raise ValueError("Файл пуст.")
    header = [value(cell) for cell in rows[0]]
    while header and not header[-1]:
        header.pop()
    if tuple(header) != expected:
        raise ValueError(f"Проверьте заголовки. Ожидается {'; '.join(expected)}.")
    count = 0
    for index, row in enumerate(rows[1:], 2):
        fields = [value(cell) for cell in row]
        if not any(fields):
            continue
        if len(fields) < len(expected) or any(fields[len(expected):]):
            raise ValueError(f"Строка {index}. Проверьте число столбцов.")
        count += 1
        if count > 5000:
            raise ValueError("Ограничение на один импорт составляет 5000 записей.")
        try:
            record = make_record(kind, dict(zip(expected, fields)))
            record.full_clean()
            record.save()
        except ValidationError as exc:
            raise ValueError(f"Строка {index}. " + " ".join(exc.messages)) from exc
    if not count:
        raise ValueError("Добавьте хотя бы одну строку данных после заголовков.")
    log(actor, "Импорт справочника", f"{CATALOGS[kind][0]}, {count} записей")
    return count
