"""Local delivery rules and their filesystem destinations."""

from dataclasses import dataclass
from pathlib import Path


LAYOUT_OPTIONS = {
    "none": "Без раскладки",
    "mug": "Автораскладка кружек",
    "print": "Раскладка принтов",
    "manual": "Ручная раскладка",
    "manual_local": "Ручная раскладка в папке поставки",
}
READY_FOLDER = "!READY"
PRINT_LAYOUT_FOLDER = "!РУЧНАЯ"
PRINT_EXTENSIONS = (".png", ".tif", ".tiff", ".pdf", ".jpg", ".jpeg", ".webp", ".bmp")
MANUAL_LOCAL_FOLDER = "!НАДО РАССТАВИТЬ ВРУЧНУЮ"


def condition_values(value: str | tuple[str, ...] | list[str]) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,) if value.strip() else ()
    return tuple(value)


def working_directory(root: Path, relative: str) -> Path:
    root = root.resolve()
    path = Path(relative)
    if (
        not relative.strip() or path.is_absolute() or ".." in path.parts or path == Path(".")
        or path.parts[0].casefold() == ".rex-workflow"
    ):
        raise ValueError("Укажите подпапку внутри рабочей папки")
    destination = (root / path).resolve()
    if destination == root or not destination.is_relative_to(root):
        raise ValueError(f"Папка находится за пределами рабочего каталога: {destination}")
    return destination


def ready_relative_path(value: str) -> str:
    path = Path(value.strip())
    if path.parts and path.parts[0].casefold() == READY_FOLDER.casefold():
        rest = path.parts[1:]
        return "/".join(rest)
    return value.strip()


def print_layout_directory(root: Path, marketplace: str = "") -> Path:
    platform = marketplace.strip().upper()
    relative = Path(PRINT_LAYOUT_FOLDER)
    if platform in {"WB", "OZON"}:
        relative /= platform
    target = working_directory(root, str(relative))
    if target != root.resolve() / relative or (target.exists() and not target.is_dir()):
        raise ValueError(f"Папка раскладки принтов недоступна: {root / relative}")
    return target


def final_directory(root: Path, relative: str) -> Path:
    ready = root.resolve() / READY_FOLDER
    if ready.is_symlink() or (ready.exists() and not ready.is_dir()):
        raise ValueError(f"Папка финальных результатов недоступна: {ready}")
    destination = working_directory(ready, ready_relative_path(relative))
    if destination.exists() and not destination.is_dir():
        raise ValueError(f"На месте папки назначения уже есть файл: {destination}")
    return destination


@dataclass(frozen=True)
class ShopDestination:
    shops: tuple[str, ...]
    final_folder: str
    marketplaces: tuple[str, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "shops", condition_values(self.shops))
        object.__setattr__(self, "marketplaces", condition_values(self.marketplaces))


@dataclass(frozen=True)
class Direction:
    key: str
    name: str
    category: str | tuple[str, ...] = ""
    shop: str | tuple[str, ...] = ""
    marketplace: str | tuple[str, ...] = ""

    enabled: bool = True
    resize: bool = False
    layout: str = "none"
    final_folder: str = "Готовые"
    manual_inbox: str = ""
    manual_outbox: str = ""
    except_categories: tuple[str, ...] = ()
    shop_destinations: tuple[ShopDestination, ...] = ()
    default_shops: tuple[str, ...] = ()
    default_marketplaces: tuple[str, ...] = ()

    def __post_init__(self):
        for field in ("category", "shop", "marketplace", "except_categories", "default_shops", "default_marketplaces"):
            value = getattr(self, field)
            if isinstance(value, list):
                object.__setattr__(self, field, tuple(value))

    def matches(self, category: str, shop: str, marketplace: str) -> bool:
        return self.enabled and not _includes(self.except_categories, category) and all(
            not condition_values(expected) or _includes(expected, actual)
            for expected, actual in ((self.category, category), (self.shop, shop), (self.marketplace, marketplace))
        ) and self.final_folder_for(shop, marketplace) is not None

    def final_folder_for(self, shop: str, marketplace: str = "") -> str | None:
        if self.layout in {"manual_local", "print"}:
            return self.final_folder
        default = self.final_folder if (
            (not self.default_shops or _includes(self.default_shops, shop))
            and (not self.default_marketplaces or _includes(self.default_marketplaces, marketplace))
        ) else None
        return next(
            (branch.final_folder for branch in self.shop_destinations
             if _includes(branch.shops, shop)
             and (not branch.marketplaces or _includes(branch.marketplaces, marketplace))),
            default,
        )

    def validate(self, root: Path) -> None:
        if not self.name.strip() or self.layout not in LAYOUT_OPTIONS:
            raise ValueError("Укажите название и тип раскладки")
        if Path(self.key).name != self.key or self.key in {"", ".", ".."}:
            raise ValueError("Недопустимый идентификатор направления")
        if self.layout == "manual_local":
            return
        if self.layout == "print":
            print_layout_directory(root)
            return
        final_paths = {final_directory(root, self.final_folder)}
        assigned = {}
        direction_platforms = {value.strip().casefold() for value in condition_values(self.marketplace)}
        for branch in self.shop_destinations:
            shops = {shop.strip().casefold() for shop in branch.shops if shop.strip()}
            if not shops:
                raise ValueError("Выберите магазины для каждой ветки")
            platforms = {value.strip().casefold() for value in branch.marketplaces} or direction_platforms
            if direction_platforms and not platforms <= direction_platforms:
                raise ValueError("Площадки ветки должны входить в список площадок направления")
            for shop in shops:
                prior = assigned.setdefault(shop, [])
                if any(not selection or not platforms or selection & platforms for selection in prior):
                    raise ValueError("Для магазина и площадки можно указать только один путь в направлении")
                prior.append(platforms)
            if condition_values(self.shop) and any(not _includes(self.shop, shop) for shop in shops):
                raise ValueError("Магазины ветки должны входить в список магазинов направления")
            final_paths.add(final_directory(root, branch.final_folder))
        if self.layout == "manual":
            inbox = working_directory(root, self.manual_inbox)
            outbox = working_directory(root, self.manual_outbox)
            if inbox == outbox or {inbox, outbox} & final_paths:
                raise ValueError("Для передачи, приёма и финальной отправки выберите разные папки")


def _includes(values, actual: str) -> bool:
    actual = actual.strip().casefold()
    return any(value.strip().casefold() == actual for value in condition_values(values))


DEFAULT_DIRECTION = Direction("default", "По умолчанию")
