"""Yandex Disk credentials and read-only folder browsing."""

from __future__ import annotations

import json
import os
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .workspace_settings import APP_DIR


TOKEN_FILE = APP_DIR / "yandex_token.age"
IDENTITY_FILE = APP_DIR / "yandex_identity.txt"
API_ROOT = "https://cloud-api.yandex.net/v1/disk"


class YandexCredentialError(RuntimeError):
    """A credential could not be read or written safely."""


class YandexDiskError(RuntimeError):
    """A user-facing Yandex Disk API failure without credential details."""

    def __init__(self, message: str, *, status: int | None = None):
        super().__init__(message)
        self.status = status


def _pyrage():
    try:
        import pyrage
        from pyrage import x25519
    except ImportError as error:
        raise YandexCredentialError("Компонент шифрования age недоступен") from error
    return pyrage, x25519


def _atomic_write(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        path.chmod(0o600)
    except Exception:
        Path(temporary).unlink(missing_ok=True)
        raise


class YandexTokenStore:
    """Store an OAuth token in an age file encrypted for a local identity."""

    def __init__(self, token_path: Path = TOKEN_FILE, identity_path: Path = IDENTITY_FILE):
        self.token_path = Path(token_path)
        self.identity_path = Path(identity_path)

    def load(self) -> str:
        if not self.token_path.exists():
            return ""
        if not self.identity_path.exists():
            raise YandexCredentialError("Не найден ключ для расшифрования токена")
        pyrage, x25519 = _pyrage()
        try:
            identity = x25519.Identity.from_str(self.identity_path.read_text(encoding="utf-8").strip())
            plaintext = pyrage.decrypt(self.token_path.read_bytes(), [identity])
            token = plaintext.decode("utf-8").strip()
        except Exception as error:
            raise YandexCredentialError("Не удалось расшифровать сохранённый токен") from error
        if not token:
            raise YandexCredentialError("Сохранённый токен пуст")
        return token

    def save(self, token: str) -> None:
        value = str(token).strip()
        if not value:
            raise ValueError("Введите OAuth-токен")
        pyrage, x25519 = _pyrage()
        try:
            if self.identity_path.exists():
                identity = x25519.Identity.from_str(self.identity_path.read_text(encoding="utf-8").strip())
            else:
                identity = x25519.Identity.generate()
            encrypted = pyrage.encrypt(value.encode("utf-8"), [identity.to_public()])
        except Exception as error:
            raise YandexCredentialError("Не удалось зашифровать токен") from error
        if not self.identity_path.exists():
            _atomic_write(self.identity_path, f"{identity}\n".encode("utf-8"))
        _atomic_write(self.token_path, encrypted)

    def delete(self) -> None:
        self.token_path.unlink(missing_ok=True)
        self.identity_path.unlink(missing_ok=True)


@dataclass(frozen=True)
class YandexFolder:
    name: str
    path: str
    has_children: bool = True


@dataclass(frozen=True)
class YandexFolderPage:
    folders: tuple[YandexFolder, ...]
    total: int
    offset: int
    limit: int


Transport = Callable[[str, dict[str, str], float], dict]


class YandexDiskClient:
    def __init__(self, token: str, *, timeout: float = 15.0, transport: Transport | None = None):
        self._token = str(token).strip()
        self.timeout = float(timeout)
        self._transport = transport or self._request_json

    @property
    def connected(self) -> bool:
        return bool(self._token)

    def check_connection(self) -> dict:
        if not self._token:
            raise YandexDiskError("OAuth-токен не настроен")
        page = self.list_folders("/", 0, 1)
        return {"folder_count": page.total}

    def list_folders(self, path: str = "/", offset: int = 0, limit: int = 200) -> YandexFolderPage:
        if not self._token:
            raise YandexDiskError("OAuth-токен не настроен")
        safe_limit = max(1, min(int(limit), 1000))
        safe_offset = max(0, int(offset))
        data = self._call(
            f"{API_ROOT}/resources",
            {
                "path": self._api_path(path),
                "offset": str(safe_offset),
                "limit": str(safe_limit),
                "fields": "_embedded.items.name,_embedded.items.path,_embedded.items.type,_embedded.items._embedded.total,_embedded.total,_embedded.offset,_embedded.limit",
            },
        )
        embedded = data.get("_embedded") if isinstance(data, dict) else None
        if not isinstance(embedded, dict):
            raise YandexDiskError("Яндекс Диск вернул некорректный список папок")
        folders = []
        for item in embedded.get("items", ()):
            if not isinstance(item, dict) or item.get("type") != "dir":
                continue
            child_data = item.get("_embedded")
            has_children = not isinstance(child_data, dict) or int(child_data.get("total", 0) or 0) > 0
            folders.append(YandexFolder(
                str(item.get("name") or "Папка"),
                self._display_path(str(item.get("path") or "")),
                has_children,
            ))
        folders.sort(key=lambda item: item.name.casefold())
        return YandexFolderPage(
            tuple(folders),
            int(embedded.get("total", len(folders)) or 0),
            int(embedded.get("offset", safe_offset) or 0),
            int(embedded.get("limit", safe_limit) or safe_limit),
        )

    def list_all_folders(self, path: str = "/", limit: int = 200) -> tuple[YandexFolder, ...]:
        result = []
        offset = 0
        while True:
            page = self.list_folders(path, offset, limit)
            result.extend(page.folders)
            offset = page.offset + page.limit
            if offset >= page.total or page.limit <= 0:
                return tuple(result)

    def _call(self, base_url: str, parameters: dict[str, str]) -> dict:
        query = urllib.parse.urlencode(parameters)
        return self._transport(
            f"{base_url}?{query}",
            {"Accept": "application/json", "Authorization": f"OAuth {self._token}"},
            self.timeout,
        )

    @staticmethod
    def _api_path(path: str) -> str:
        value = str(path or "/").strip()
        if value.startswith("disk:"):
            value = value[5:]
        return "/" + value.lstrip("/")

    @staticmethod
    def _display_path(path: str) -> str:
        return YandexDiskClient._api_path(path)

    @staticmethod
    def _request_json(url: str, headers: dict[str, str], timeout: float) -> dict:
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = response.read()
        except urllib.error.HTTPError as error:
            messages = {
                401: "Токен Яндекс Диска недействителен",
                403: "Недостаточно прав для доступа к Яндекс Диску",
                404: "Папка Яндекс Диска не найдена",
                429: "Слишком много запросов к Яндекс Диску. Повторите позже",
            }
            raise YandexDiskError(messages.get(error.code, "Ошибка Яндекс Диска"), status=error.code) from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise YandexDiskError("Не удалось подключиться к Яндекс Диску") from error
        try:
            data = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise YandexDiskError("Яндекс Диск вернул некорректный ответ") from error
        if not isinstance(data, dict):
            raise YandexDiskError("Яндекс Диск вернул некорректный ответ")
        return data


class YandexDiskService:
    """Own the in-memory credential used by settings and folder pickers."""

    def __init__(self, token_store: YandexTokenStore | None = None, *, transport: Transport | None = None):
        self.token_store = token_store or YandexTokenStore()
        self.transport = transport
        self._token = ""
        self.credential_error = ""
        try:
            self._token = self.token_store.load()
        except YandexCredentialError as error:
            self.credential_error = str(error)

    @property
    def has_token(self) -> bool:
        return bool(self._token)

    def client(self, token: str | None = None) -> YandexDiskClient:
        value = self._token if token is None else str(token).strip()
        return YandexDiskClient(value, transport=self.transport)

    def verify(self, token: str) -> dict:
        return self.client(token).check_connection()

    def save_verified(self, token: str) -> None:
        value = str(token).strip()
        self.token_store.save(value)
        self._token = value
        self.credential_error = ""

    def delete(self) -> None:
        self.token_store.delete()
        self._token = ""
        self.credential_error = ""
