"""Read-only client for the Trigu supplies API."""
from __future__ import annotations

import json
import os
import ssl
from dataclasses import dataclass
from datetime import datetime
from time import perf_counter
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from rex_workspace.articles.core.paths import get_data_path, get_settings_dir, resource_path
from rex_workspace.articles.core.json_storage import atomic_write_json
from rex_workspace.articles.core.logger import elapsed_ms, operation


API_URL = "https://wbpar.ru/users/api/v1/supplies.php"
TOKEN_CONFIG_KEY = "trigu_api_key"
MARKETPLACE_ORDER_CONFIG_KEY = "trigu_marketplace_order"
CATEGORY_ORDER_CONFIG_KEY = "trigu_category_order"
PROCESSED_SUPPLIES_CONFIG_KEY = "trigu_processed_supply_numbers"
DAILY_SUPPLY_EXPORT_DATE_CONFIG_KEY = "trigu_daily_supply_export_date"
DAILY_SUPPLY_EXPORT_FILENAME = "поставки_магазины.txt"
DEFAULT_MARKETPLACE_ORDER = ["WB", "OZON"]


class TriguApiError(RuntimeError):
    """A user-safe Trigu API error; never contains the API key."""


def _build_ssl_context() -> ssl.SSLContext:
    """Use a verified CA bundle in source and PyInstaller builds."""
    candidates = [
        os.environ.get("SSL_CERT_FILE", ""),
        resource_path(os.path.join("certificates", "ca-bundle.pem")),
        resource_path(os.path.join("certificates", "cert.pem")),
        resource_path(os.path.join("certificates", "ca-certificates.crt")),
        ssl.get_default_verify_paths().cafile or "",
        "/etc/ssl/cert.pem",
        "/private/etc/ssl/cert.pem",
        "/etc/ssl/certs/ca-certificates.crt",
    ]
    for certificate_file in candidates:
        if certificate_file and os.path.isfile(certificate_file):
            try:
                return ssl.create_default_context(cafile=certificate_file)
            except (OSError, ssl.SSLError):
                continue
    return ssl.create_default_context()


def _read_config() -> dict:
    try:
        with open(get_data_path("config.json"), encoding="utf-8") as file:
            config = json.load(file)
    except (OSError, json.JSONDecodeError):
        return {}
    return config if isinstance(config, dict) else {}


def _normalise_marketplace_order(value) -> list[str]:
    values = [str(item).strip().upper() for item in value or []]
    if values and values[0] == "OZON":
        return ["OZON", "WB"]
    return list(DEFAULT_MARKETPLACE_ORDER)


def _normalise_category_order(value) -> list[str]:
    result, seen = [], set()
    for item in value or []:
        category = str(item or "").strip()
        key = category.casefold()
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(category)
    return result


def load_api_key() -> str:
    return str(_read_config().get(TOKEN_CONFIG_KEY, "") or "").strip()


def _local_today() -> str:
    return datetime.now().astimezone().date().isoformat()


def _normalise_export_date(value: str | None) -> str:
    try:
        return datetime.fromisoformat(str(value or "")).date().isoformat()
    except (TypeError, ValueError):
        return _local_today()


def get_daily_supply_export_path() -> str:
    """Return the stable text file beside the application's settings."""
    return os.path.join(get_settings_dir(), DAILY_SUPPLY_EXPORT_FILENAME)


def is_daily_supply_export_due(export_date: str | None = None) -> bool:
    """Return whether the active-supplies export still needs today's snapshot."""
    today = _normalise_export_date(export_date)
    return _read_config().get(DAILY_SUPPLY_EXPORT_DATE_CONFIG_KEY) != today


def _supply_export_line(supply: "TriguSupply") -> str:
    name = " ".join(str(supply.name or "").split())
    shop = " ".join(str(supply.shop or "").split())
    return f"{name} - {shop}"


def save_daily_supply_export(
    supplies: list["TriguSupply"], export_date: str | None = None,
) -> str:
    """Atomically publish today's active-supply mapping and mark it complete."""
    today = _normalise_export_date(export_date)
    destination = get_daily_supply_export_path()
    directory = os.path.dirname(destination)
    os.makedirs(directory, exist_ok=True)
    temporary = destination + ".tmp"
    content = "\n".join(_supply_export_line(supply) for supply in supplies)
    if content:
        content += "\n"
    try:
        with open(temporary, "w", encoding="utf-8", newline="\n") as file:
            file.write(content)
        os.replace(temporary, destination)
    except OSError:
        try:
            os.remove(temporary)
        except OSError:
            pass
        raise

    config = _read_config()
    config[DAILY_SUPPLY_EXPORT_DATE_CONFIG_KEY] = today
    atomic_write_json(get_data_path("config.json"), config)
    return destination


def export_daily_active_supplies(
    client: "TriguClient | None" = None, export_date: str | None = None,
) -> bool:
    """Fetch and publish active supplies once after the first daily launch."""
    if not is_daily_supply_export_due(export_date):
        return False
    supplies = (client or TriguClient()).list_active_supplies()
    save_daily_supply_export(supplies, export_date)
    return True


def load_marketplace_order() -> list[str]:
    return _normalise_marketplace_order(
        _read_config().get(MARKETPLACE_ORDER_CONFIG_KEY)
    )


def load_category_order() -> list[str]:
    return _normalise_category_order(
        _read_config().get(CATEGORY_ORDER_CONFIG_KEY, [])
    )


def load_processed_supply_numbers() -> set[str]:
    """Return Trigu supply numbers whose print search has completed."""
    values = _read_config().get(PROCESSED_SUPPLIES_CONFIG_KEY, [])
    if not isinstance(values, list):
        return set()
    return {
        str(value).strip().upper()
        for value in values
        if str(value).strip()
    }


def mark_supply_processed(number: str) -> set[str]:
    """Persist a Trigu supply only after its print search completes."""
    number = str(number or "").strip().upper()
    processed = load_processed_supply_numbers()
    if not number or number in processed:
        return processed
    processed.add(number)
    config = _read_config()
    config[PROCESSED_SUPPLIES_CONFIG_KEY] = sorted(processed)
    atomic_write_json(get_data_path("config.json"), config)
    return processed


def save_trigu_preferences(
    *, marketplace_order=None, category_order=None,
) -> None:
    config = _read_config()
    if marketplace_order is not None:
        config[MARKETPLACE_ORDER_CONFIG_KEY] = (
            _normalise_marketplace_order(marketplace_order)
        )
    if category_order is not None:
        config[CATEGORY_ORDER_CONFIG_KEY] = (
            _normalise_category_order(category_order)
        )
    atomic_write_json(get_data_path("config.json"), config)


def register_categories(values) -> list[str]:
    """Persist newly observed categories after the configured ones."""
    current = load_category_order()
    seen = {item.casefold() for item in current}
    additions_by_key = {}
    for value in values:
        category = str(value or "").strip()
        key = category.casefold()
        if category and key not in seen and key not in additions_by_key:
            additions_by_key[key] = category
    additions = sorted(additions_by_key.values(), key=str.casefold)
    if additions:
        current.extend(additions)
        save_trigu_preferences(category_order=current)
    return current


def load_excluded_shops() -> set[str]:
    return set(_read_config().get("trigu_excluded_shops", []))


def load_known_shops() -> set[str]:
    return set(_read_config().get("trigu_known_shops", []))


def save_excluded_shops(shops) -> None:
    config = _read_config()
    config["trigu_excluded_shops"] = sorted(set(shops), key=str.casefold)
    atomic_write_json(get_data_path("config.json"), config)


def remember_supply_shops(supplies) -> None:
    shops = {s.shop for s in supplies if s.shop}
    if shops == load_known_shops():
        return
    config = _read_config()
    config["trigu_known_shops"] = sorted(shops, key=str.casefold)
    atomic_write_json(get_data_path("config.json"), config)


def save_api_key(value: str) -> None:
    key = value.strip()
    if not key:
        raise TriguApiError("Ключ Trigu не может быть пустым")
    path = get_data_path("config.json")
    config = _read_config()
    config[TOKEN_CONFIG_KEY] = key
    try:
        atomic_write_json(path, config)
    except OSError as error:
        raise TriguApiError(f"Не удалось сохранить ключ Trigu: {error}") from error


@dataclass(frozen=True)
class TriguSupply:
    number: str
    name: str
    shop: str
    marketplace: str
    status: str
    status_label: str
    items_count: int
    categories: tuple[str, ...] = ()


class TriguClient:
    CATEGORY_PAGE_SIZE = 25

    def __init__(
        self, api_key: str | None = None, *, timeout: int = 25,
        ssl_context: ssl.SSLContext | None = None,
    ):
        self.api_key = (api_key or load_api_key()).strip()
        self.timeout = timeout
        self.ssl_context = ssl_context or _build_ssl_context()

    def _request(self, parameters: dict) -> dict:
        with operation("TRIGU", "Запрос списка или состава поставок", error_detail=False,
                       request="items" if "supply" in parameters else "supply" if "number" in parameters else "list",
                       page=parameters.get("page"), marketplace=parameters.get("marketplace"), limit=parameters.get("limit")) as diagnostic:
            if not self.api_key:
                diagnostic["reason"] = "missing_api_key"
                raise TriguApiError("Ключ Trigu не задан")
            request = Request(
                f"{API_URL}?{urlencode(parameters)}",
                headers={"Authorization": f"Bearer {self.api_key}", "Accept": "application/json"},
            )
            started = perf_counter()
            try:
                with urlopen(
                    request, timeout=self.timeout, context=self.ssl_context
                ) as response:
                    diagnostic["headers_ms"] = elapsed_ms(started)
                    status = getattr(response, "status", None)
                    if isinstance(status, int):
                        diagnostic["http_status"] = status
                    payload = response.read()
                    diagnostic["bytes_received"] = len(payload)
                    result = json.loads(payload.decode("utf-8"))
                    if isinstance(result, dict) and isinstance(result.get("data"), list):
                        diagnostic["rows"] = len(result["data"])
                    return result
            except HTTPError as error:
                diagnostic["http_status"] = error.code
                try:
                    body = json.loads(error.read().decode("utf-8"))
                    message = body.get("error", {}).get("message", "")
                except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                    message = ""
                if error.code == 429:
                    retry_after = error.headers.get("Retry-After", "")
                    raise TriguApiError(
                        f"Превышен лимит запросов Trigu. Повторите через {retry_after or 'некоторое время'}"
                    ) from error
                raise TriguApiError(message or f"Trigu вернул HTTP {error.code}") from error
            except (URLError, OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
                diagnostic["cause"] = type(getattr(error, "reason", error)).__name__
                raise TriguApiError(f"Не удалось получить данные Trigu: {error}") from error

    def list_active_supplies(self, *, include_categories: bool = False, cancelled=None) -> list[TriguSupply]:
        """List active supplies, optionally including their product categories."""
        result = []
        seen_numbers = set()
        for marketplace in ("wb", "ozon"):
            page = 1
            while True:
                if cancelled and cancelled():
                    return []
                parameters = {
                    "marketplace": marketplace, "page": page,
                    "limit": self.CATEGORY_PAGE_SIZE if include_categories else 200,
                }
                if include_categories:
                    parameters["include"] = "items"
                response = self._request(parameters)
                for item in response.get("data", []):
                    number = str(item.get("number", ""))
                    if not number or number in seen_numbers:
                        continue
                    seen_numbers.add(number)
                    result.append(self._supply_from_data(item, marketplace))
                if not response.get("pagination", {}).get("has_more"):
                    break
                page += 1
        return result

    def category_page(self, marketplace, page):
        response = self._request({
            "marketplace": marketplace.lower(), "page": page,
            "limit": self.CATEGORY_PAGE_SIZE, "include": "items",
        })
        return [self._supply_from_data(item, marketplace)
                for item in response["data"] if "items" in item and item.get("number")]

    @staticmethod
    def _supply_from_data(item: dict, fallback_marketplace: str = "") -> TriguSupply:
        categories = sorted({
            str(product.get("category", "") or "").strip()
            for product in item.get("items", [])
            if isinstance(product, dict)
            and str(product.get("category", "") or "").strip()
        }, key=str.casefold)
        return TriguSupply(
            number=str(item.get("number", "")),
            name=str(item.get("name", "")),
            shop=str(item.get("shop", "")),
            marketplace=str(item.get("marketplace", fallback_marketplace)).upper(),
            status=str(item.get("status", "")),
            status_label=str(item.get("status_label", "")),
            items_count=int(item.get("items_count", 0) or 0),
            categories=tuple(categories),
        )

    def get_supply(self, number: str) -> TriguSupply | None:
        """Look up a supply by its number for legacy report recovery."""
        response = self._request({"number": str(number or "").strip(), "limit": 1})
        data = response.get("data", [])
        if isinstance(data, dict):
            data = [data]
        if not data:
            return None
        return self._supply_from_data(data[0])

    def get_supply_items(self, number: str) -> list[dict]:
        result, page = [], 1
        while True:
            response = self._request({"supply": number, "page": page, "limit": 500})
            result.extend(response.get("data", {}).get("items", []))
            if not response.get("pagination", {}).get("has_more"):
                return result
            page += 1

    def check_connection(self) -> None:
        self._request({"page": 1, "limit": 1})
