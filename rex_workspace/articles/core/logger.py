"""Thread-safe daily application logs and stdout/stderr capture."""
from __future__ import annotations

import datetime
import os
import re
import sys
import threading
from typing import TextIO


LOG_RETENTION_DAYS = 30
_LOG_FILENAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.log$")
_SENSITIVE_DETAIL_NAMES = {"api_key", "authorization", "password", "token"}
_BEARER_VALUE_RE = re.compile(r"(?i)(bearer\s+)[^\s]+")
_WRITE_LOCK = threading.RLock()
_ACTIVE_LOG_FILE = ""


def get_log_dir() -> str:
    """Return the directory containing the application's daily logs."""
    from rex_workspace.articles.core.paths import get_data_dir
    return os.path.join(get_data_dir(), "logs")


def get_log_file_path(log_date: str | None = None) -> str:
    """Return a daily log path in YYYY-MM-DD.log format."""
    if log_date is None:
        log_date = datetime.date.today().isoformat()
    return os.path.join(get_log_dir(), f"{log_date}.log")


def list_log_files() -> list[tuple[str, str]]:
    """Return retained daily logs, newest first, as (date, path) pairs."""
    directory = get_log_dir()
    try:
        entries = os.listdir(directory)
    except OSError:
        return []
    result = []
    for name in entries:
        match = _LOG_FILENAME_RE.match(name)
        if match:
            result.append((match.group(1), os.path.join(directory, name)))
    return sorted(result, reverse=True)


def format_bytes(size_bytes: int | float) -> str:
    """Return a compact human-readable byte count for structured events."""
    value = max(0, int(size_bytes or 0))
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if value < 1024 or unit == "ГБ":
            return f"{value:.0f} {unit}" if unit == "Б" else f"{value:.1f} {unit}"
        value /= 1024
    return "0 Б"


def _redact_text(value: object) -> str:
    return _BEARER_VALUE_RE.sub(r"\1***", str(value))


def _cleanup_old_logs(log_dir: str, today: datetime.date) -> None:
    cutoff = today - datetime.timedelta(days=LOG_RETENTION_DAYS - 1)
    try:
        entries = os.listdir(log_dir)
    except OSError:
        return
    for name in entries:
        match = _LOG_FILENAME_RE.match(name)
        if not match:
            continue
        try:
            log_date = datetime.date.fromisoformat(match.group(1))
        except ValueError:
            continue
        if log_date < cutoff:
            try:
                os.remove(os.path.join(log_dir, name))
            except OSError:
                pass


def _write_record(record: str) -> None:
    """Append one already-formatted record without using stdout."""
    global _ACTIVE_LOG_FILE
    path = _ACTIVE_LOG_FILE or get_log_file_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with _WRITE_LOCK, open(path, "a", encoding="utf-8") as file:
            file.write(record.rstrip("\n") + "\n")
    except OSError:
        # Logging must never interrupt the print-search workflow.
        pass


def log_event(component: str, message: str, *, level: str = "INFO", **details) -> None:
    """Write a structured, human-readable application event."""
    timestamp = datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
    fields = []
    for key, value in details.items():
        if value is None or value == "":
            continue
        rendered = "***" if key.casefold() in _SENSITIVE_DETAIL_NAMES else _redact_text(value)
        fields.append(f"{key}={rendered}")
    suffix = f" | {'; '.join(fields)}" if fields else ""
    _write_record(
        f"{timestamp} | {str(level).upper()} | {component} | "
        f"{_redact_text(message).replace(chr(10), ' ')}{suffix}"
    )


class LogCapture:
    """Forward legacy stdout/stderr writes into the structured daily log."""

    def __init__(self, original_stream: TextIO, component: str, level: str):
        self.original_stream = original_stream
        self.component = component
        self.level = level
        self.encoding = getattr(original_stream, "encoding", "utf-8") or "utf-8"

    def write(self, text: str):
        try:
            self.original_stream.write(text)
            self.original_stream.flush()
        except Exception:
            pass
        for line in str(text or "").splitlines():
            if line.strip():
                log_event(self.component, line.strip(), level=self.level)

    def flush(self):
        try:
            self.original_stream.flush()
        except Exception:
            pass

    def isatty(self):
        return False


def setup_logging(log_dir: str | None = None, log_filename: str | None = None):
    """Start daily capture and retain the latest 30 calendar days of logs."""
    global _ACTIVE_LOG_FILE
    directory = log_dir or get_log_dir()
    today = datetime.date.today()
    os.makedirs(directory, exist_ok=True)
    _cleanup_old_logs(directory, today)
    _ACTIVE_LOG_FILE = os.path.join(
        directory, log_filename or f"{today.isoformat()}.log"
    )
    sys.stdout = LogCapture(sys.__stdout__, "STDOUT", "INFO")
    sys.stderr = LogCapture(sys.__stderr__, "STDERR", "ERROR")
    log_event(
        "APP", "Логирование запущено",
        python=sys.version.split()[0], pid=os.getpid(),
    )
