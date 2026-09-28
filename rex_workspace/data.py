from dataclasses import dataclass, field, replace


@dataclass(frozen=True)
class Route:
    title: str
    path: str
    destination: str


@dataclass(frozen=True)
class SubtypeRule:
    name: str
    marketplaces: tuple[str, ...]
    title_keywords: tuple[str, ...]
    content_keywords: tuple[str, ...]


@dataclass
class DeliveryPdf:
    file_name: str
    source_path: str
    marketplace: str
    store: str
    suggested_paths: tuple[str, ...]
    selected_paths: list[str]
    status: str = "Готово"
    article_count: int = 0
    print_type: str = "Не определён"
    processing_path: str = "RexArticles"
    articles: tuple[tuple[str, str, str], ...] = field(default_factory=tuple)
    parse_error: str = ""


@dataclass(frozen=True)
class Supply:
    title: str
    store: str
    marketplace: str
    subtype: str
    file_name: str
    article_count: int
    stage: str
    progress: int
    action_title: str
    action_detail: str
    parsed_stores: tuple[tuple[str, int], ...] = field(default_factory=tuple)
    tags: tuple[str, ...] = field(default_factory=tuple)
    classification_source: str = "Название поставки"
    matched_keyword: str = ""
    classification_status: str = "Подтверждено"
    classification_options: tuple[str, ...] = field(default_factory=tuple)
    warning: str = ""
    groups: tuple[str, ...] = field(default_factory=tuple)
    routes: tuple[Route, ...] = field(default_factory=tuple)

    def with_subtype(self, subtype: str) -> "Supply":
        return replace(
            self,
            subtype=subtype,
            classification_status="Выбрано вручную",
            classification_source="Ручная корректировка",
            matched_keyword="—",
            classification_options=(),
            warning="",
        )


DEMO_RULES = (
    SubtypeRule("Ручная", ("WB", "Ozon"), ("ручная", "ручн"), ("ручная обработка",)),
    SubtypeRule("Ресайз", ("WB", "Ozon"), ("resize", "ресайз"), ("изменить размер", "300 ppi")),
    SubtypeRule("Авто", ("WB", "Ozon"), ("авто", "auto"), ("автоматическая", "готовый принт")),
)


DEMO_ROUTES = (
    Route("Ручная обработка", "/Kristabell/В работе/Ручная", "Тег: ручная"),
    Route("Resize", "/Kristabell/В работе/Resize", "Тег: resize"),
    Route("Готовые", "/Kristabell/Готовые", "Магазин + тег"),
)


DEMO_DELIVERIES = [
    DeliveryPdf(
        "kristabell_utro_28-09.pdf",
        "/Поставки/kristabell_utro_28-09.pdf",
        "WB",
        "Kristabell",
        ("/Поставки/Ручная/Kristabell 28.09", "/Архив/WB/28.09"),
        ["/Поставки/Ручная/Kristabell 28.09", "/Архив/WB/28.09"],
        article_count=46,
        print_type="Ручная",
        processing_path="RexArticles  ›  Папка на компьютере",
    ),
    DeliveryPdf(
        "lika_dress_utro_28-09.pdf",
        "/Поставки/lika_dress_utro_28-09.pdf",
        "Ozon",
        "Lika Dress",
        ("/Поставки/Resize/Lika Dress 28.09",),
        ["/Поставки/Resize/Lika Dress 28.09"],
        article_count=71,
        print_type="Resize",
        processing_path="RexArticles  ›  Resize  ›  Яндекс Диск",
    ),
    DeliveryPdf(
        "unknown_store_28-09.pdf",
        "/Поставки/unknown_store_28-09.pdf",
        "WB",
        "Не определён",
        (),
        [],
        "Требует проверки",
        processing_path="Маршрут не определён",
    ),
]


DEMO_SUPPLIES = [
    Supply(
        "Kristabell утро 25.09",
        "Kristabell",
        "WB",
        "Ручная",
        "kristabell_utro_25-09.pdf",
        46,
        "RexArticles",
        52,
        "Продолжить поиск принтов",
        "PDF передан в RexArticles, найдено 46 артикулов",
        parsed_stores=(("Kristabell", 46),),
        tags=("ручная", "новинки"),
        matched_keyword="ручная",
        groups=("WB", "Ручная", "Resize", "Готовые"),
        routes=DEMO_ROUTES,
    ),
    Supply(
        "Lika Dress утро 25.09",
        "Lika Dress",
        "Ozon",
        "Ресайз",
        "lika_dress_utro_25-09.pdf",
        71,
        "Распределение",
        76,
        "",
        "",
        parsed_stores=(("Lika Dress", 71),),
        tags=("resize", "приоритет"),
        matched_keyword="Resize",
        groups=("Ozon", "Resize", "Готовые"),
        routes=DEMO_ROUTES,
    ),
    Supply(
        "DStrend вечер 24.09",
        "DStrend",
        "WB",
        "Авто",
        "dstrend_vecher_24-09.pdf",
        34,
        "Финальная обработка",
        88,
        "Проверить названия и отправить",
        "Поставка готова к отправке на Яндекс Диск",
        parsed_stores=(("DStrend", 34),),
        tags=("авто", "готовые"),
        matched_keyword="авто",
        groups=("WB", "Готовые"),
        routes=DEMO_ROUTES,
    ),
    Supply(
        "Kristabell день 23.09",
        "Kristabell",
        "Ozon",
        "Требует проверки",
        "kristabell_den_23-09.pdf",
        15,
        "Требует внимания",
        15,
        "Проверить предложенный подтип",
        "Найдено несколько подходящих правил",
        parsed_stores=(("Kristabell", 15),),
        tags=("срочно",),
        matched_keyword="ручная, resize",
        classification_status="Конфликт правил",
        classification_options=("Ручная", "Ресайз"),
        warning="Название поставки подходит сразу к двум подтипам. Подтвердите выбор вручную.",
        groups=("Без группы",),
        routes=(),
    ),
    Supply(
        "Lika Dress ночь 22.09",
        "Lika Dress",
        "Ozon",
        "Авто",
        "lika_dress_noch_22-09.pdf",
        19,
        "RexArticles",
        42,
        "Продолжить поиск принтов",
        "PDF передан в RexArticles, найдено 19 артикулов",
        parsed_stores=(("Lika Dress", 19),),
        tags=("авто",),
        matched_keyword="Auto",
        groups=("Ozon", "Авто"),
        routes=DEMO_ROUTES,
    ),
    Supply(
        "Никита утро 25.09",
        "Никита",
        "WB",
        "Ручная",
        "nikita_utro_25-09.pdf",
        21,
        "RexArticles",
        35,
        "Продолжить поиск принтов",
        "PDF передан в RexArticles, найден 21 артикул",
        parsed_stores=(("Никита", 21),),
        tags=("ручная", "утро"),
        matched_keyword="утро",
        groups=("WB", "Ручная"),
        routes=DEMO_ROUTES,
    ),
]


def subtype_names() -> tuple[str, ...]:
    return tuple(rule.name for rule in DEMO_RULES)
