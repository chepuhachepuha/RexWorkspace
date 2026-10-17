"""Pure pipeline graph planning shared by previews and real workflows."""

from __future__ import annotations

import copy
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path


DEFAULT_PERIODS = (
    {"name": "Утро", "start": "00:00", "end": "12:00"},
    {"name": "День", "start": "12:00", "end": "17:00"},
    {"name": "Вечер", "start": "17:00", "end": "24:00"},
)


def resolve_period(hour: int, minute: int, periods=None) -> str:
    current = max(0, min(1439, int(hour) * 60 + int(minute)))

    def as_minutes(value: str) -> int:
        hours, minutes = (int(part) for part in str(value).split(":", 1))
        return max(0, min(1440, hours * 60 + minutes))

    for period in periods or DEFAULT_PERIODS:
        try:
            start = as_minutes(period.get("start", "00:00"))
            end = as_minutes(period.get("end", "24:00"))
        except (AttributeError, TypeError, ValueError):
            continue
        matches = False if start == end else (start <= current < end if start < end else current >= start or current < end)
        if matches:
            return str(period.get("name", "")).strip()
    return ""


@dataclass(frozen=True)
class PlannedAction:
    stage: str
    artifact_kind: str
    storage: str
    action: str
    path: str
    node_key: str
    source_node: str = ""


@dataclass
class ExecutionPlan:
    pdf_actions: list[PlannedAction] = field(default_factory=list)
    final_actions: list[PlannedAction] = field(default_factory=list)
    requires_articles: bool = False
    requires_resizer: bool = False
    requires_mug_layout: bool = False
    manual_inputs: tuple[str, ...] = ()
    manual_sources: dict[str, str] = field(default_factory=dict)
    visited_nodes: tuple[str, ...] = ()
    visited_edges: tuple[tuple[str, str, str], ...] = ()
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "pdf_actions": [asdict(item) for item in self.pdf_actions],
            "final_actions": [asdict(item) for item in self.final_actions],
            "requires_articles": self.requires_articles,
            "requires_resizer": self.requires_resizer,
            "requires_mug_layout": self.requires_mug_layout,
            "manual_inputs": list(self.manual_inputs),
            "manual_sources": dict(self.manual_sources),
            "visited_nodes": list(self.visited_nodes),
            "visited_edges": [list(item) for item in self.visited_edges],
            "warnings": list(self.warnings),
            "errors": list(self.errors),
        }

    @classmethod
    def from_dict(cls, value: dict) -> "ExecutionPlan":
        return cls(
            pdf_actions=[PlannedAction(**item) for item in value.get("pdf_actions", ())],
            final_actions=[PlannedAction(**item) for item in value.get("final_actions", ())],
            requires_articles=bool(value.get("requires_articles")),
            requires_resizer=bool(value.get("requires_resizer")),
            requires_mug_layout=bool(value.get("requires_mug_layout")),
            manual_inputs=tuple(value.get("manual_inputs", ())),
            manual_sources=dict(value.get("manual_sources", {})),
            visited_nodes=tuple(value.get("visited_nodes", ())),
            visited_edges=tuple(tuple(item) for item in value.get("visited_edges", ())),
            warnings=list(value.get("warnings", ())),
            errors=list(value.get("errors", ())),
        )


def render_template(value: str, context: dict) -> tuple[str, list[str]]:
    unresolved: list[str] = []

    def replace(match: re.Match) -> str:
        key = match.group(1)
        resolved = context.get(key)
        if resolved in (None, ""):
            unresolved.append(key)
            return match.group(0)
        if isinstance(resolved, (list, tuple, set)):
            return ", ".join(str(item) for item in resolved)
        return str(resolved)

    return re.sub(r"\{([a-zA-Z0-9_]+)\}", replace, str(value or "")), unresolved


def folder_base_path(config: dict) -> str:
    """Return the active folder base while preserving legacy path-only configs."""
    mode = str(config.get("path_mode", ""))
    path = str(config.get("path", ""))
    if mode == "working":
        working_path = str(config.get("working_path", ""))
        if working_path.startswith("{working}"):
            return working_path
        return path if path.startswith("{working}") else "{working}"
    if mode == "custom":
        return path or str(config.get("custom_path", ""))
    return path


def evaluate_rule_group(group: dict, context: dict) -> bool:
    results = []
    for rule in group.get("rules", ()):
        actual = context.get(str(rule.get("field", "")), "")
        expected = str(rule.get("value", ""))
        operator = str(rule.get("operator", "contains"))
        values = actual if isinstance(actual, (list, tuple, set)) else [actual]
        actual_text = " ".join(str(item) for item in values)
        left, right = actual_text.casefold(), expected.casefold()
        if not expected.strip():
            results.append(False)
            continue
        try:
            if operator == "equals":
                matched = any(str(item).casefold() == right for item in values)
            elif operator == "not_contains":
                matched = right not in left
            elif operator == "starts_with":
                matched = left.startswith(right)
            elif operator == "regex":
                matched = bool(re.search(expected, actual_text, re.IGNORECASE))
            elif operator == "less_than":
                matched = float(actual) < float(expected)
            elif operator == "greater_than":
                matched = float(actual) > float(expected)
            else:
                matched = right in left
        except (ValueError, TypeError, re.error):
            matched = False
        results.append(matched)
    if not results:
        return False
    return all(results) if group.get("mode", "all") == "all" else any(results)


class PipelineExecutor:
    def plan(self, profile: dict, context: dict) -> ExecutionPlan:
        result = ExecutionPlan()
        nodes = {
            value[0]: {"key": value[0], "type": value[1], "config": copy.deepcopy(value[4] if len(value) > 4 else {})}
            for value in profile.get("nodes", ())
        }
        outgoing: dict[str, list[tuple[str, str]]] = {}
        for source, port, target in profile.get("edges", ()):
            outgoing.setdefault(source, []).append((port, target))
        if "entry" not in nodes:
            result.errors.append("В профиле отсутствует входной узел")
            return result
        for source, edges in outgoing.items():
            if source not in nodes:
                result.errors.append(f"Исходный узел {source} не найден")
            for _port, target in edges:
                if target not in nodes:
                    result.errors.append(f"Узел {target} не найден")
        reachable: set[str] = set()
        pending = ["entry"]
        while pending:
            node_key = pending.pop()
            if node_key in reachable or node_key not in nodes:
                continue
            reachable.add(node_key)
            pending.extend(target for _port, target in outgoing.get(node_key, ()))
        for node_key in nodes.keys() - reachable:
            result.errors.append(f"Узел {node_key} не подключен к входу")

        visiting: set[str] = set()
        visited: set[str] = set()

        def validate_cycles(node_key: str) -> None:
            if node_key in visiting:
                result.errors.append(f"Обнаружен цикл у узла {node_key}")
                return
            if node_key in visited or node_key not in nodes:
                return
            visiting.add(node_key)
            for _port, target in outgoing.get(node_key, ()):
                validate_cycles(target)
            visiting.remove(node_key)
            visited.add(node_key)

        for node_key in nodes:
            validate_cycles(node_key)
        for node_key, node in nodes.items():
            node_type, config = node["type"], node["config"]
            edges = outgoing.get(node_key, ())
            connected = {port for port, _target in edges}
            if node_type == "marketplace":
                expected = {"WB", "Ozon", "Не определено"}
            elif node_type == "classifier":
                expected = {str(item.get("id")) for item in config.get("categories", ())} | {"Не определено"}
            elif node_type in {"condition", "except"}:
                expected = {str(item.get("id")) for item in config.get("groups", ())} | {"Остальное"}
            else:
                expected = set()
            if expected - connected:
                result.errors.append(f"Не все выходы узла {node_key} подключены")
            if node_type == "folder":
                if not folder_base_path(config).strip():
                    result.errors.append(f"У папки {node_key} не задан основной путь")
                if config.get("storage", "Локально") != "Локально":
                    result.errors.append(f"У папки {node_key} требуется выбрать локальное хранилище")
            for port in connected:
                targets = [nodes.get(target) for edge_port, target in edges if edge_port == port]
                if len(targets) > 1 and any(
                    target and target["type"] == "folder" and target["config"].get("action") == "Переместить"
                    for target in targets
                ):
                    result.errors.append("Перемещение нельзя использовать в параллельной ветке")
        manual_sources: dict[str, str] = {}
        normalized_manual_paths: set[Path] = set()
        visited_nodes: list[str] = []
        visited_edges: list[tuple[str, str, str]] = []

        def rendered_path(config: dict) -> str:
            base, missing_base = render_template(folder_base_path(config), current_context)
            template_value = config.get("template_segments", config.get("template", ""))
            if isinstance(template_value, (list, tuple)):
                template_value = "".join(
                    f"{{{item.get('value', '')}}}" if item.get("type") == "variable" else str(item.get("value", ""))
                    for item in template_value if isinstance(item, dict)
                )
            suffix, missing_suffix = render_template(str(template_value or ""), current_context)
            for key in (*missing_base, *missing_suffix):
                message = f"Не разрешена переменная пути: {key}"
                result.warnings.append(message)
                result.errors.append(message)
            absolute = base.startswith("/")
            combined = "/".join(part.strip("/") for part in (base, suffix) if part).strip("/")
            return f"/{combined}" if absolute else combined

        def walk(
            node_key: str,
            ancestry: tuple[str, ...],
            artifact_kind: str,
            branch_context: dict,
            artifact_source: str = "",
        ) -> None:
            nonlocal current_context
            if node_key in ancestry:
                result.errors.append(f"Обнаружен цикл у узла {node_key}")
                return
            node = nodes.get(node_key)
            if node is None:
                result.errors.append(f"Узел {node_key} не найден")
                return
            current_context = branch_context
            visited_nodes.append(node_key)
            node_type, config = node["type"], node["config"]
            if node_type == "articles":
                result.requires_articles = True
                artifact_kind = "prints"
            elif node_type == "resizer":
                result.requires_resizer = True
                artifact_kind = "resized"
            elif node_type == "mug_layout":
                result.requires_mug_layout = True
                artifact_kind = "mug_layout"
                artifact_source = node_key
            elif node_type == "manual":
                manual_path, missing = render_template(str(config.get("input_path", "")), current_context)
                path_value = Path(manual_path).expanduser()
                if path_value.is_absolute():
                    normalized = path_value.resolve()
                    if normalized in normalized_manual_paths:
                        result.errors.append("Два узла ручной работы разрешились в одну папку")
                    normalized_manual_paths.add(normalized)
                manual_sources[node_key] = manual_path
                if manual_path and not Path(manual_path).expanduser().is_absolute():
                    result.errors.append("Путь ручной работы должен быть абсолютным")
                for key in missing:
                    message = f"Не разрешена переменная пути: {key}"
                    result.warnings.append(message)
                    result.errors.append(message)
                artifact_kind = "manual_layout"
                artifact_source = node_key
            elif node_type == "tag":
                tags = list(dict.fromkeys([*current_context.get("tags", ()), *config.get("tags", ())]))
                current_context = {**current_context, "tags": tags, "tag": ", ".join(tags)}
            elif node_type == "folder":
                action = PlannedAction(
                    stage="pdf" if artifact_kind == "pdf" else "final",
                    artifact_kind=artifact_kind,
                    storage=str(config.get("storage", "Локально")),
                    action=str(config.get("action", "Копировать")),
                    path=rendered_path(config),
                    node_key=node_key,
                    source_node=artifact_source,
                )
                (result.pdf_actions if artifact_kind == "pdf" else result.final_actions).append(action)
                if action.storage == "Локально" and action.path and not Path(action.path).expanduser().is_absolute():
                    result.errors.append(f"Локальный путь папки {node_key} должен быть абсолютным")

            edges = outgoing.get(node_key, ())
            if node_type == "marketplace":
                market = str(current_context.get("marketplace", ""))
                allowed = {"WB" if market.upper() == "WB" else "Ozon" if market.casefold() == "ozon" else "Не определено"}
            elif node_type == "except":
                searchable = " ".join(str(value) for value in current_context.values()).casefold()
                matched = {
                    group.get("id") for group in config.get("groups", ())
                    if any(str(word).strip().casefold() in searchable for word in group.get("keywords", ()) if str(word).strip())
                }
                allowed = matched or {"Остальное"}
            elif node_type in {"classifier", "condition"}:
                key = "categories" if node_type == "classifier" else "groups"
                matched = [item for item in config.get(key, ()) if evaluate_rule_group(item, current_context)]
                if config.get("match_mode") == "first":
                    matched = matched[:1]
                allowed = {item.get("id") for item in matched} or {"Не определено" if node_type == "classifier" else "Остальное"}
                if node_type == "classifier":
                    current_context = {**current_context, "category": ", ".join(str(item.get("name", "")) for item in matched)}
            else:
                allowed = {port for port, _target in edges}
            selected = [(port, target) for port, target in edges if port in allowed]
            if edges and not selected:
                result.warnings.append(f"Для узла {node_key} не найден подходящий выход")
            child_context = copy.deepcopy(current_context)
            for port, target in selected:
                visited_edges.append((node_key, port, target))
                walk(target, ancestry + (node_key,), artifact_kind, copy.deepcopy(child_context), artifact_source)

        current_context = dict(context)
        walk("entry", (), "pdf", dict(context))
        result.manual_sources = {key: value for key, value in manual_sources.items() if value}
        result.manual_inputs = tuple(result.manual_sources.values())
        routed_manual_nodes = {action.source_node for action in result.final_actions if action.artifact_kind == "manual_layout"}
        for node_key in result.manual_sources.keys() - routed_manual_nodes:
            result.errors.append(f"Узел ручной работы {node_key} не имеет конечного назначения")
        if result.requires_mug_layout and not any(
            action.artifact_kind == "mug_layout" for action in result.final_actions
        ):
            result.errors.append("Узел автораскладки кружек не имеет конечного назначения")
        result.visited_nodes = tuple(dict.fromkeys(visited_nodes))
        result.visited_edges = tuple(dict.fromkeys(visited_edges))
        result.warnings = list(dict.fromkeys(result.warnings))
        result.errors = list(dict.fromkeys(result.errors))
        return result
