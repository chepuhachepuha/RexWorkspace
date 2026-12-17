"""Edit the daily order workbook using Google Sheets API v4."""

import json
import re
import secrets
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .order_counts import CountSheet, address, coordinates, entered, normalize
from .articles.core.logger import operation


SERVICE = "_RexWorkspace"
SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
SPREADSHEET_ID = r"[A-Za-z0-9_-]+"


@dataclass(frozen=True)
class SheetsSettings:
    spreadsheet_id: str = ""
    worksheet: str = "Подсчет"
    credentials_path: str = ""

    @property
    def configured(self) -> bool:
        return bool(self.spreadsheet_id and self.credentials_path)


def spreadsheet_id_from(value: str) -> str:
    value = value.strip()
    if re.fullmatch(SPREADSHEET_ID, value):
        return value
    match = re.fullmatch(
        rf"https://docs\.google\.com/spreadsheets/(?:u/\d+/)?d/({SPREADSHEET_ID})(?:[/?#].*)?", value,
    )
    if match:
        return match.group(1)
    raise ValueError("Укажите ссылку на Google-таблицу или её ID.")


@contextmanager
def connection(settings):
    try:
        from google.auth.exceptions import GoogleAuthError
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2.service_account import Credentials
        from requests.exceptions import RequestException
    except ImportError as error:
        raise RuntimeError("Для выгрузки установите зависимости из requirements.txt.") from error

    spreadsheet_id = spreadsheet_id_from(settings.spreadsheet_id)
    try:
        credentials = Credentials.from_service_account_file(
            str(Path(settings.credentials_path).expanduser()), scopes=[SHEETS_SCOPE],
        )
    except (OSError, ValueError, GoogleAuthError) as error:
        raise ValueError("Проверьте файл JSON сервисного аккаунта Google.") from error

    try:
        with AuthorizedSession(credentials, refresh_timeout=20) as session:
            yield Workbook(session, spreadsheet_id)
    except GoogleAuthError as error:
        raise RuntimeError("Google не подтвердил доступ сервисного аккаунта.") from error
    except RequestException as error:
        raise RuntimeError("Не удалось связаться с Google Sheets. Повторите отправку.") from error


def _check_response(response) -> None:
    if response.ok:
        return
    details = {
        400: "Google отклонил изменения. Обновите лист и проверьте структуру и формулы.",
        401: "Проверьте доступ сервисного аккаунта.",
        403: "Включите Google Sheets API и предоставьте сервисному аккаунту права редактора.",
        404: "Проверьте ссылку на таблицу и доступ сервисного аккаунта.",
        429: "Лимит запросов Google исчерпан. Повторите отправку позже.",
    }
    raise RuntimeError(details.get(response.status_code, f"Google Sheets вернул ошибку {response.status_code}."))


def grid_range(sheet_id, rect):
    top, left, bottom, right = rect
    return dict(sheetId=sheet_id, startRowIndex=top, startColumnIndex=left,
                endRowIndex=bottom, endColumnIndex=right)


def update(sheet_id, row, col, values):
    return {"updateCells": {
        "start": dict(sheetId=sheet_id, rowIndex=row, columnIndex=col),
        "rows": [{"values": [{"userEnteredValue": entered(value)}]} for value in values],
        "fields": "userEnteredValue",
    }}


def sheet_requests(model):
    requests = []
    if model.source is not None:
        requests.append({"duplicateSheet": dict(sourceSheetId=model.source, newSheetId=model.id,
                                                 newSheetName=model.title, insertSheetIndex=0)})
    for rect in model.original_merges:
        if rect not in model.merges:
            requests.append({"unmergeCells": {"range": grid_range(model.id, rect)}})
    for name, value in model.changes().items():
        requests.append(update(model.id, *coordinates(name), [value]))
    for name, style in model.preview.fills.items():
        if style == model.background(name):
            continue
        row, col = coordinates(name)
        requests.append({"repeatCell": {
            "range": grid_range(model.id, [row, col, row+1, col+1]),
            "cell": {"userEnteredFormat": {"backgroundColorStyle": style} if style else {}},
            "fields": "userEnteredFormat.backgroundColorStyle,userEnteredFormat.backgroundColor",
        }})
    for rect in model.merges:
        if rect not in model.original_merges:
            requests.append({"mergeCells": {"range": grid_range(model.id, rect), "mergeType": "MERGE_ALL"}})
    return requests


def new_id():
    return secrets.randbelow(2**30) + 1


def service_requests(service, state):
    requests = []
    revision = state.get("revision")
    if service is None:
        service = dict(sheetId=new_id(), title=SERVICE, hidden=True,
                       gridProperties=dict(rowCount=1000, columnCount=1))
        requests.append({"addSheet": {"properties": service}})
    service_id = service["sheetId"]
    # Replacing this named range in the same atomic batch rejects a stale Rex writer.
    if revision:
        requests.append({"deleteNamedRange": {"namedRangeId": revision}})
    state["revision"] = uuid4().hex
    requests.append({"addNamedRange": {"namedRange": {
        "name": "RexWorkspaceRevision", "namedRangeId": state["revision"],
        "range": grid_range(service_id, [0, 0, 1, 1]),
    }}})
    payload = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
    chunks = [payload[i:i+20000] for i in range(0, len(payload), 20000)]
    # Prefix chunks so arbitrary text at a boundary never becomes a spreadsheet formula.
    values = ["RexWorkspace/v1", len(chunks), *["~" + chunk for chunk in chunks]]
    extra = len(values) - service["gridProperties"]["rowCount"]
    if extra > 0:
        requests.append({"appendDimension": dict(sheetId=service_id, dimension="ROWS", length=extra)})
    requests.append(update(service_id, 0, 0, values))
    return requests


class Workbook:
    def __init__(self, session, spreadsheet_id):
        self.session = session
        self.url = f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}"

    def get(self, **params):
        response = self.session.get(self.url, params=params, timeout=45)
        _check_response(response)
        return response.json()["sheets"]

    def catalog(self):
        props = [s["properties"] for s in self.get(fields="sheets(properties)")]
        visible = [p for p in props if not p.get("hidden") and p["title"] != SERVICE
                   and p.get("sheetType", "GRID") == "GRID"]
        if not visible:
            raise ValueError("В таблице нет доступных листов.")
        service = next((p for p in props if p["title"] == SERVICE), None)
        if service and not service.get("hidden"):
            raise ValueError("Имя _RexWorkspace занято пользовательским листом.")
        return sorted(visible, key=lambda p: p.get("index", 0)), service

    def read(self, title=None, catalog=None):
        tabs, service = catalog or self.catalog()
        if title is None:
            title = tabs[0]["title"]
        if not any(p["title"] == title for p in tabs):
            raise ValueError("Лист переименован или удалён. Обновите список листов.")
        ranges = ["'" + title.replace("'", "''") + "'"]
        if service:
            ranges.append(f"'{SERVICE}'!A:A")
        sheets = self.get(ranges=ranges, fields=(
            "sheets(properties,merges,data(startRow,startColumn,rowMetadata,columnMetadata,"
            "rowData(values(userEnteredValue,formattedValue,effectiveFormat,effectiveValue,"
            "userEnteredFormat(backgroundColorStyle,backgroundColor)))))"
        ))
        by_name = {s["properties"]["title"]: s for s in sheets}
        state = {}
        if service:
            rows = by_name[SERVICE]["data"][0]["rowData"]
            values = [r["values"][0]["formattedValue"] for r in rows[:2]]
            if values[0] != "RexWorkspace/v1":
                raise ValueError("Формат служебного листа _RexWorkspace не поддерживается.")
            chunks = [row["values"][0]["userEnteredValue"]["stringValue"]
                      for row in rows[2:2+int(values[1])]]
            state = json.loads("".join(chunk.removeprefix("~") for chunk in chunks))
        return tabs, service, by_name[title], state

    def save(self, model, revision, operation_id):
        source_title = model.title
        tabs, service = self.catalog()
        if model.source is not None:
            source_title = next(p["title"] for p in tabs if p["sheetId"] == model.source)
        tabs, service, sheet, remote = self.read(source_title, (tabs, service))
        if remote.get("operation") == operation_id:
            return self.read(model.title)
        if remote.get("revision") != revision:
            raise ValueError("Другой компьютер сохранил изменения. Обновите данные перед повтором.")
        if model.source is not None and any(normalize(p["title"]) == normalize(model.title) for p in tabs):
            raise ValueError("Лист этой даты уже создан. Обновите таблицу.")
        current = CountSheet(sheet, remote)
        if (current.id != (model.source if model.source is not None else model.id)
                or current.original_merges != model.original_merges or current.grid != model.grid):
            raise ValueError("Структура листа изменилась. Обновите таблицу и проверьте назначения.")
        checked = set(model.preview.values) | set(model.preview.owners)
        for top, left, bottom, right in model.merges:
            if [top, left, bottom, right] not in model.original_merges:
                checked.update(address(r, c) for r in range(top, bottom) for c in range(left, right))
        changed = [name for name in checked
                   if model.raw(name) != current.raw(name)]
        if model.has_background_snapshot:
            changed.extend(name for name in model.preview.fills if model.background(name) != current.background(name))
        else:
            # Drafts created before automatic fills only contain the effective style.
            for name in model.preview.backgrounds:
                model.preview.backgrounds[name] = current.background(name)
        if changed or current.shifts != model.shifts or current.shop_rows != model.shop_rows:
            raise ValueError("В Google Sheets изменились данные. Обновите лист и проверьте ячейки "
                             + ", ".join(changed[:10]))
        state = model.state
        changes = model.changes()
        if changes:
            model.day.setdefault("history", []).append({
                "at": datetime.now(timezone.utc).isoformat(),
                "cells": {name: [model.raw(name), value] for name, value in changes.items()},
            })
        model.day["ledger"] = model.preview.ledger
        model.day["backgrounds"] = model.preview.backgrounds
        state["operation"] = operation_id
        requests = sheet_requests(model) + service_requests(service, state)
        with operation("SHEETS", "Сохранение листа", sheet=model.title, cells=len(changes),
                       supplies=len(model.supplies), error_detail=False) as diagnostic:
            response = self.session.post(self.url + ":batchUpdate", json={"requests": requests}, timeout=60)
            diagnostic["http_status"] = response.status_code
            _check_response(response)
            return self.read(model.title)
