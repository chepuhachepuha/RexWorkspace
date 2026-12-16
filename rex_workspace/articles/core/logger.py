"""Bounded background diagnostics shared by all Rex Workspace modules."""

from __future__ import annotations

import datetime
import os
import re
import sys
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from itertools import count
from queue import Empty, Full, Queue
from uuid import uuid4


LOG_RETENTION_DAYS = 30
MAX_LOG_BYTES = 2 * 1024 * 1024
_MAX_RECORD_CHARS = 4096
_BATCH_SIZE = 128
_BATCH_SECONDS = 0.25
_LOG_FILENAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(\.1)?\.log$")
_SECRET_FIELDS = re.compile(
    r"(?i)(?:^|[_-])(?:api[_-]?key|authorization|cookie|password|secret|token)(?:$|[_-])"
)
_SECRET_TEXT = re.compile(
    r"""(?i)(\bbearer\s+)[^\s'";,]+|"""
    r"""(\b(?:[\w-]*token|[\w-]*password|api[_-]?key|authorization|cookie|client[_-]?secret)['"]?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|bearer\s+[^\s,;&]+|[^\s,;&]+)|"""
    r"""(\b\w+://[^\s/:@]+:)[^\s/@]+(?=@)"""
)
_WRITE_LOCK = threading.Lock()
_CURRENT_OPERATION = ContextVar("log_operation", default=None)
_OPERATION_IDS = count(1)
_writer: _LogWriter | None = None


def get_log_dir() -> str:
    from rex_workspace.articles.core.paths import get_data_dir
    return os.path.join(get_data_dir(), "logs")


def get_log_file_path(log_date: str | None = None) -> str:
    if _writer is not None:
        return _writer.path_for(log_date or datetime.date.today().isoformat())
    return os.path.join(get_log_dir(), f"{log_date or datetime.date.today().isoformat()}.log")


def list_log_files() -> list[tuple[str, str]]:
    directory = _writer.directory if _writer is not None else get_log_dir()
    try:
        entries = os.listdir(directory)
    except OSError:
        return []
    result = []
    for name in entries:
        match = _LOG_FILENAME_RE.fullmatch(name)
        if match:
            date, archive = match.groups()
            label = f"{date} · архив" if archive else date
            result.append((label, os.path.join(directory, name)))
    return sorted(result, key=lambda item: (item[0][:10], len(item[0]) == 10), reverse=True)


def clear_log_file(path: str) -> None:
    with _WRITE_LOCK, open(path, "w", encoding="utf-8"):
        pass


def format_bytes(size_bytes: int | float) -> str:
    """Return a compact human-readable byte count for structured events."""
    value = max(0, int(size_bytes or 0))
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if value < 1024 or unit == "ГБ":
            return f"{value:.0f} {unit}" if unit == "Б" else f"{value:.1f} {unit}"
        value /= 1024
    return "0 Б"


def _redact(value: object) -> str:
    raw = str(value)
    safe = _SECRET_TEXT.sub(lambda match: next(group for group in match.groups() if group) + "***", raw)
    return safe.replace("\r", "\\r").replace("\n", "\\n")[:_MAX_RECORD_CHARS]


def _cleanup_old_logs(directory: str, today: datetime.date) -> None:
    cutoff = (today - datetime.timedelta(days=LOG_RETENTION_DAYS - 1)).isoformat()
    for name in os.listdir(directory):
        match = _LOG_FILENAME_RE.fullmatch(name)
        if match and match[1] < cutoff:
            try:
                os.remove(os.path.join(directory, name))
            except OSError:
                pass


class _LogWriter(threading.Thread):
    def __init__(self, directory: str, filename: str | None):
        super().__init__(name="rex-log-writer", daemon=True)
        self.directory = directory
        self.filename = filename
        self.session = uuid4().hex[:12]
        self.records = Queue(maxsize=2048)
        self.stopping = threading.Event()
        self.dropped = 0
        self._drop_lock = threading.Lock()
        self._last_cleanup = None

    def path_for(self, date: str) -> str:
        return os.path.join(self.directory, self.filename or f"{date}.log")

    def submit(self, record) -> None:
        try:
            self.records.put_nowait(record)
        except Full:
            with self._drop_lock:
                self.dropped += 1

    def stop(self) -> None:
        self.stopping.set()
        try:
            self.records.put_nowait(None)
        except Full:
            pass
        self.join(timeout=1)

    def run(self) -> None:
        while not (self.stopping.is_set() and self.records.empty()):
            first = self.records.get()
            if first is None:
                continue
            batch = [first]
            deadline = time.monotonic() + _BATCH_SECONDS
            while len(batch) < _BATCH_SIZE:
                try:
                    timeout = 0 if self.stopping.is_set() else max(0, deadline - time.monotonic())
                    record = self.records.get(timeout=timeout)
                except Empty:
                    break
                if record is not None:
                    batch.append(record)
            self._flush(batch)

    def _flush(self, batch) -> None:
        with self._drop_lock:
            dropped, self.dropped = self.dropped, 0
        if dropped:
            batch.append((time.time(), "LOG", "Пропущены записи при переполнении очереди", "WARNING", {"dropped": dropped}))
        by_day = {}
        for stamp, component, message, level, details in batch:
            try:
                timestamp = datetime.datetime.fromtimestamp(stamp).astimezone()
                fields = [f"session={self.session}"]
                for key, value in details.items():
                    if value is not None and value != "":
                        fields.append(f"{key}={'***' if _SECRET_FIELDS.search(key) else _redact(value)}")
                header = f"{timestamp.isoformat(timespec='milliseconds')} | {level.upper()} | {component} | "
                body = f"{_redact(message)} | {'; '.join(fields)}"
                encoded = (header + body[:_MAX_RECORD_CHARS]).encode("utf-8", errors="replace")
                if len(encoded) > 8191:
                    encoded = encoded[:8191].decode("utf-8", errors="ignore").encode("utf-8")
                record = encoded + b"\n"
                by_day.setdefault(timestamp.date().isoformat(), []).append(record)
            except Exception:
                # Diagnostics must survive an invalid field from a producer.
                continue
        try:
            os.makedirs(self.directory, exist_ok=True)
            today = datetime.date.today()
            if today != self._last_cleanup:
                _cleanup_old_logs(self.directory, today)
                self._last_cleanup = today
            for day, records in by_day.items():
                self._append(self.path_for(day), b"".join(records))
        except OSError:
            # A full or unavailable disk must not interrupt Workspace.
            pass

    @staticmethod
    def _append(path: str, data: bytes) -> None:
        with _WRITE_LOCK:
            size = os.stat(path).st_size if os.path.exists(path) else 0
            if size and size + len(data) > MAX_LOG_BYTES:
                archive = os.path.splitext(path)[0] + ".1.log"
                os.replace(path, archive)
            with open(path, "ab") as file:
                file.write(data)


def log_event(component: str, message: str, *, level: str = "INFO", **details) -> None:
    writer = _writer
    if writer is not None:
        operation_id = _CURRENT_OPERATION.get()
        if operation_id is not None:
            details.setdefault("operation_id", operation_id)
        error = details.get("error")
        if isinstance(error, BaseException):
            # Queued records must not keep worker frames or image buffers alive.
            try:
                details["error"] = str(error)
            except Exception:
                details["error"] = type(error).__name__
        writer.submit((time.time(), component, message, level, details))


def elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 1)


def current_operation_id() -> int | None:
    return _CURRENT_OPERATION.get()


@contextmanager
def operation(
    component: str, name: str, *, queued_at: float | None = None,
    parent_id: int | None = None, error_detail: bool = True, **details,
):
    """Log correlated start and finish events and expose fields for the result."""
    if _writer is None:
        yield {}
        return

    started = time.perf_counter()
    operation_id = next(_OPERATION_IDS)
    parent_id = parent_id if parent_id is not None else current_operation_id()
    token = _CURRENT_OPERATION.set(operation_id)
    if queued_at is not None:
        details["queue_ms"] = elapsed_ms(queued_at)
    log_event(component, name, phase="start", parent_id=parent_id, **details)
    outcome = {}
    try:
        yield outcome
    except Exception as error:
        outcome.setdefault("status", "error")
        outcome.setdefault("error_type", type(error).__name__)
        if error_detail:
            outcome.setdefault("error", error)
        raise
    finally:
        status = outcome.pop("status", "ok")
        level = {"error": "ERROR", "partial": "WARNING", "blocked": "WARNING"}.get(status, "INFO")
        log_event(
            component, name, level=level, phase="finish", status=status, parent_id=parent_id,
            duration_ms=elapsed_ms(started), **{**details, **outcome},
        )
        _CURRENT_OPERATION.reset(token)


class LogCapture:
    """Keep existing console output and queue a local copy for diagnosis."""

    def __init__(self, original_stream, component: str, level: str):
        self.original_stream = original_stream
        self.component = component
        self.level = level

    def write(self, content: str):
        if self.original_stream is not None:
            try:
                self.original_stream.write(content)
            except (OSError, ValueError):
                pass
        for line in content.splitlines():
            if line.strip():
                log_event(self.component, line.strip(), level=self.level)
        return len(content)

    def __getattr__(self, name):
        return getattr(self.original_stream, name)

    def flush(self) -> None:
        if self.original_stream is not None:
            try:
                self.original_stream.flush()
            except (OSError, ValueError):
                pass


def setup_logging(log_dir: str | None = None, log_filename: str | None = None) -> None:
    global _writer
    if _writer is not None:
        return
    try:
        writer = _LogWriter(log_dir if log_dir is not None else get_log_dir(), log_filename)
        writer.start()
    except (OSError, RuntimeError):
        return
    _writer = writer
    sys.stdout = LogCapture(sys.stdout, "STDOUT", "INFO")
    sys.stderr = LogCapture(sys.stderr, "STDERR", "ERROR")
    log_event("APP", "Логирование запущено", python=sys.version.split()[0], pid=os.getpid())


def shutdown_logging() -> None:
    global _writer
    writer, _writer = _writer, None
    if writer is not None:
        for name in ("stdout", "stderr"):
            stream = getattr(sys, name)
            if isinstance(stream, LogCapture):
                setattr(sys, name, stream.original_stream)
        writer.stop()
