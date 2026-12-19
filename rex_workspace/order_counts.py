"""Per-sheet draft, relative cell bindings and deterministic Trigu totals."""
import re
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass, field
from uuid import uuid4

from .articles.core.trigu_api import TriguClient

SHIFTS = ("Утро", "День", "Вечер", "Ночь")
TEMPLATES = ("пустышка", "пустышка (без дня)")


def normalize(value):
    return " ".join(str(value or "").casefold().split())


def template_name(title):
    name = normalize(title)
    return TEMPLATES[1] if name == "пустышка без дня" else name


def mug_exception(category, title):
    return "хамелеон" if normalize(category) == "кружки" and "хамелеон" in normalize(title) else ""


def keyword_map(text):
    """Map normalized alternatives to their first spelling in the editor."""
    phrases = {}
    for part in text.split(","):
        if part.strip():
            phrases.setdefault(normalize(part), part.strip())
    return phrases


def rule_categories(rule):
    return rule.get("categories") or [rule["category"]]


def with_categories(rule, categories):
    updated = dict(rule, category=categories[0])
    if len(categories) > 1:
        updated["categories"] = categories
    else:
        updated.pop("categories", None)
    return updated


def similar_spelling(word, keyword):
    """Allow one typo, including an adjacent transposition, or two in long words."""
    if len(keyword) < 4 or len(word) < 3:
        return False
    limit = 2 if len(keyword) >= 8 else 1
    if abs(len(word) - len(keyword)) > limit:
        return False
    previous = list(range(len(keyword) + 1))
    older = None
    for i, char in enumerate(word, 1):
        current = [i]
        for j, target in enumerate(keyword, 1):
            cost = min(previous[j] + 1, current[-1] + 1, previous[j-1] + (char != target))
            if i > 1 and j > 1 and char == keyword[j-2] and word[i-2] == target:
                cost = min(cost, older[j-2] + 1)
            current.append(cost)
        older, previous = previous, current
    return previous[-1] <= limit


def possible_phrase(name, keyword):
    terms = re.findall(r"[^\W_]+", normalize(keyword))
    words = re.findall(r"[^\W_]+", normalize(name))
    if not terms:
        return ""
    for index in range(len(words) - len(terms) + 1):
        phrase = words[index:index+len(terms)]
        if all(a == b or similar_spelling(a, b) for a, b in zip(phrase, terms)):
            return " ".join(phrase)
    return ""


def address(row, col):
    letters = ""
    col += 1
    while col:
        col, digit = divmod(col - 1, 26)
        letters = chr(65 + digit) + letters
    return letters + str(row + 1)


def coordinates(name):
    match = re.fullmatch(r"([A-Z]+)(\d+)", name)
    column = 0
    for letter in match[1]:
        column = column * 26 + ord(letter) - 64
    return int(match[2]) - 1, column - 1


def supply_key(supply):
    return normalize(supply.marketplace) + ":" + normalize(supply.number)


def assign_shift(supply, fallback, available):
    """Prefer an explicit name marker. Never silently apply a fuzzy match."""
    title = normalize(supply["name"])
    names = dict.fromkeys([*available, *SHIFTS])
    # Prefer the complete shift name, e.g. "Вечер 2" over "Вечер".
    matches = []
    for shift in sorted(names, key=len, reverse=True):
        end = r"(?![^\W_])" if shift[-1].isdigit() else r"(?![^\W\d_])"
        pattern = r"(?<![^\W\d_])" + re.escape(normalize(shift)) + end
        for hit in re.finditer(pattern, title):
            if not any(a <= hit.start() and hit.end() <= b for a, b, _ in matches):
                matches.append((*hit.span(), shift))
    exact = list(dict.fromkeys(shift for _, _, shift in matches))
    supply.pop("shift_review", None)
    if len(exact) == 1 and exact[0] in available:
        supply.update(shift=exact[0], shift_source="name")
        return
    if exact:
        reason = ("В названии несколько смен: " + ", ".join(exact) if len(exact) > 1
                  else f"На листе нет смены «{exact[0]}».")
        suggested = ""
    else:
        near = [(found, shift) for shift in names if (found := possible_phrase(title, shift))]
        if not near and fallback in available:
            supply.update(shift=fallback, shift_source="fallback")
            return
        suggested = near[0][1] if len({shift for _, shift in near}) == 1 else ""
        reason = (f"В названии «{near[0][0]}». Вы имели в виду «{suggested}»?"
                  if suggested else "Уточните смену поставки.")
        if suggested and suggested not in available:
            reason += " На листе такой смены нет."
            suggested = ""
    supply.update(shift="", shift_source="pending", shift_review=dict(reason=reason, suggested=suggested))


def load_supplies(selected, shift, existing, available=SHIFTS):
    client = TriguClient()
    result = {}
    for supply in selected:
        key = supply_key(supply)
        if key in existing or key in result:
            continue
        counts = Counter()
        for item in client.get_supply_items(supply.number):
            quantity = str(item.get("quantity", 1)).strip()
            if not re.fullmatch(r"[1-9]\d*", quantity):
                raise ValueError(f"{supply.name} — проверьте количество в Trigu.")
            counts[str(item.get("category") or "").strip() or "Без категории"] += int(quantity)
        if not counts:
            raise ValueError(f"Поставка {supply.number} пуста.")
        result[key] = dict(name=supply.name or supply.number, number=supply.number,
                           shop=supply.shop, market=supply.marketplace, counts=dict(counts))
        assign_shift(result[key], shift, available)
    return result


def intersects(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def entered(value):
    if value is None or value == "":
        return {}
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, (int, float)):
        return {"numberValue": value}
    if value.startswith("="):
        return {"formulaValue": value}
    return {"stringValue": value}


def scalar(cell):
    return next(iter(cell.get("userEnteredValue", {}).values()), None)


def parse_input(text):
    if re.fullmatch(r"-?(0|[1-9]\d*)([.,]\d+)?", text):
        return float(text.replace(",", ".")) if "." in text or "," in text else int(text)
    return text or None


@dataclass
class Preview:
    values: dict = field(default_factory=dict)
    display: dict = field(default_factory=dict)
    owners: dict = field(default_factory=lambda: defaultdict(list))
    issues: dict = field(default_factory=lambda: defaultdict(list))
    suggestions: dict = field(default_factory=dict)
    market_conflicts: dict = field(default_factory=dict)
    conflicts: dict = field(default_factory=dict)
    ledger: dict = field(default_factory=dict)
    fills: dict = field(default_factory=dict)
    backgrounds: dict = field(default_factory=dict)


class CountSheet:
    def __init__(self, sheet, state, source=None):
        self.sheet = sheet
        self.has_background_snapshot = True
        self.source = source
        props = sheet["properties"]
        self.title = props["title"]
        self.id = props["sheetId"]
        self.grid = props["gridProperties"]
        self.cells = {}
        self.widths = {}
        self.heights = {}
        for data in sheet.get("data", []):
            top, left = data.get("startRow", 0), data.get("startColumn", 0)
            for index, row in enumerate(data.get("rowData", []), top):
                for col, cell in enumerate(row.get("values", []), left):
                    if cell:
                        self.cells[index, col] = cell
            for sizes, axis, offset in ((self.widths, "columnMetadata", left), (self.heights, "rowMetadata", top)):
                for index, item in enumerate(data.get(axis, []), offset):
                    if item.get("hiddenByUser") or item.get("hiddenByFilter"):
                        sizes[index] = 0
                    elif "pixelSize" in item:
                        sizes[index] = item["pixelSize"]
        self.original_merges = sorted([
            [item.get("startRowIndex", 0), item.get("startColumnIndex", 0),
             item["endRowIndex"], item["endColumnIndex"]] for item in sheet.get("merges", [])
        ])
        self.merges = deepcopy(self.original_merges)
        self.shift_headers = {}
        for (row, col), cell in sorted(self.cells.items()):
            if row == 0:
                name = str(scalar(cell) or "").strip().capitalize()
                if name in SHIFTS:
                    self.shift_headers[name] = col
        self.layout = TEMPLATES[0 if "День" in self.shift_headers else 1]
        self.template = template_name(self.title) in TEMPLATES
        self.state = deepcopy(state)
        self.shift_config = self.state.setdefault("shift_config", {}).setdefault(
            self.layout, {"names": [], "areas": []})
        self.rules = self.state.setdefault("rules", {}).setdefault(self.layout, [])
        self.colors = self.state.setdefault("colors", {}).setdefault(self.layout, [])
        self.day = self.state.setdefault("days", {}).setdefault(str(self.id), {})
        if source is not None and "template_inputs" not in self.day:
            self.day["template_inputs"] = {
                address(*point): scalar(cell) for point, cell in self.cells.items()
                if cell.get("userEnteredValue", {}).get("numberValue") == 1
            }
        self.supplies = self.day.setdefault("supplies", {})
        self.manual = {}
        self.decisions = {}
        self.shop_rows = defaultdict(list)
        self.labels = defaultdict(list)
        for row, col in self.cells:
            if col == 0 and self.anchor(row):
                self.shop_rows[self.anchor(row)].append(row)
            value = self.cells[row, col].get("userEnteredValue", {}).get("stringValue")
            if value:
                self.labels[normalize(value)].append((row, col))
        self.preview = Preview()

    @property
    def shifts(self):
        shifts = self.shift_headers.copy()
        for name in self.shift_config["names"]:
            shifts.setdefault(name, None)
        return shifts

    def marked_shift(self, row, col):
        for top, left, bottom, right, shift in self.shift_config["areas"]:
            if top <= row < bottom and left <= col < right:
                return shift
        return ""

    def shift_at(self, row, col):
        return self.marked_shift(row, col) or next(
            (s for s, start in self.shift_headers.items() if start <= col < start + 6), "")

    def add_shift(self, name):
        name = " ".join(name.split())
        if not any(c.isalpha() for c in name):
            raise ValueError("Укажите название смены с буквами.")
        for existing in (*self.shifts, *SHIFTS):
            if normalize(existing) == normalize(name):
                name = existing
                break
        if name not in self.shifts:
            self.shift_config["names"].append(name)
        return name

    def area_rules(self, rect):
        top, left, bottom, right = rect
        for rule in self.rules:
            point = self.target_point(rule)
            if point and top <= point[0] < bottom and left <= point[1] < right:
                yield rule, point

    def mark_shift(self, rect, shift):
        if shift and shift not in self.shifts:
            raise ValueError("Выберите существующую смену.")
        top, left, bottom, right = rect
        for a, b, c, d in self.merges:
            if intersects(rect, [a, b, c, d]) and not (top <= a and left <= b and bottom >= c and right >= d):
                raise ValueError("Выделите объединённые ячейки целиком.")
        # Subtract the selection so clearing a subrange cannot reveal a stale assignment.
        areas = []
        for area in self.shift_config["areas"]:
            if not intersects(rect, area):
                areas.append(area)
                continue
            a, b, c, d, old = area
            first, last = max(a, top), min(c, bottom)
            for part in ([a, b, first, d], [last, b, c, d],
                         [first, b, last, left], [first, right, last, d]):
                if part[0] < part[2] and part[1] < part[3]:
                    areas.append([*part, old])
        if shift:
            if shift not in self.shift_config["names"]:
                self.shift_config["names"].append(shift)
            areas.append([*rect, shift])
            for rule, point in self.area_rules(rect):
                if rule["shift"] != shift:
                    rule.update(shift=shift, col=point[1], offset=None)
        self.shift_config["areas"] = areas

    def span(self, row, col):
        for rect in self.merges:
            if rect[0] <= row < rect[2] and rect[1] <= col < rect[3]:
                return rect
        return [row, col, row + 1, col + 1]

    def raw(self, name):
        return scalar(self.cells.get(coordinates(name), {}))

    def edit_merge(self, rect, overlapping, merge):
        edits = self.day.setdefault("merge_edits", {})
        covered = {}
        for previous in overlapping:
            self.merges.remove(previous)
            origin = address(*previous[:2])
            edit = edits.pop(origin, {})
            if merge:
                covered.update(edit.get("covered", {}))
            else:
                edits[origin] = {"rect": self.span(*previous[:2])}
        if not merge:
            return

        top, left, bottom, right = rect
        for row in range(top, bottom):
            for col in range(left, right):
                if (row, col) == (top, left):
                    continue
                name = address(row, col)
                entries = self.preview.owners.get(name)
                if entries:
                    covered[name] = [[key, category] for key, category, _, _ in entries]
                if self.raw(name) is not None or name in self.preview.values or entries:
                    self.manual[name] = None
                    self.decisions.pop(name, None)
        self.merges.append(rect)
        edits[address(top, left)] = {"rect": rect, "covered": covered}

    def anchor(self, row):
        return normalize(scalar(self.cells.get((row, 0), {})))

    def target_point(self, rule, shift=None):
        shift = shift or rule["shift"]
        row, col = rule["row"], rule["col"]
        if rule["anchor"]:
            matches = self.shop_rows.get(rule["anchor"], ())
            if len(matches) != 1:
                return None
            row = matches[0]
        if rule.get("total_label"):
            positions = self.labels[rule["total_label"]]
            if len(positions) != 1:
                return None
            row, label_col = positions[0]
            col = label_col + rule["label_offset"]
        if rule.get("header"):
            headers = [c for r, c in self.cells if r == 0 and normalize(scalar(self.cells[r, c])) == rule["header"]]
            if len(headers) != 1:
                return None
            col = headers[0]
        if rule.get("offset") is not None:
            if shift not in self.shift_headers:
                return None
            col = self.shift_headers[shift] + rule["offset"]
        if not (0 <= row < self.grid["rowCount"] and 0 <= col < self.grid["columnCount"]):
            return None
        return row, col

    def target(self, rule, shift=None):
        point = self.target_point(rule, shift)
        if point is None:
            return None
        row, col = point
        marked = self.marked_shift(row, col)
        if "category" in rule and marked and marked != (shift or rule["shift"]):
            return None
        rect = self.span(row, col)
        if rect[:2] != [row, col]:
            return None
        name = address(row, col)
        edit = self.day.get("merge_edits", {}).get(name, {})
        if [rect[2]-row, rect[3]-col] != rule["size"] and edit.get("rect") != rect:
            return None
        return name

    def bind(self, row, col, **fields):
        rect = self.span(row, col)
        row, col = rect[:2]
        start = self.shift_headers.get(fields["shift"])
        relative = start is not None and start <= col < start + 6 and not fields["total"]
        header = normalize(scalar(self.cells.get((0, col), {})))
        if relative or fields["total"] or not (header.startswith("сорт") or header == "допы"):
            header = ""
        total_label = ""
        label_offset = 0
        if fields["total"]:
            for index in range(col-1, -1, -1):
                text = self.cells.get((row, index), {}).get("userEnteredValue", {}).get("stringValue")
                if text and len(self.labels[normalize(text)]) == 1:
                    total_label = normalize(text)
                    label_offset = col-index
                    break
        return dict(fields, row=row, col=col, size=[rect[2]-row, rect[3]-col],
                    anchor=self.anchor(row) if not fields["total"] else "",
                    total_label=total_label, label_offset=label_offset,
                    offset=col-start if relative else None, header=header)

    def shift_updates(self, source, previous=None):
        """Compare corresponding rules without transferring the source cell geometry."""
        before = previous or source
        fields = ("market", "shop", "kind", "keyword", "label", "total")
        source_names = set(map(normalize, rule_categories(before)))
        origin = self.target(source)
        if not origin:
            return
        color = self.color_at(coordinates(origin))
        for shift in self.shifts:
            if shift == source["shift"]:
                continue
            peers = []
            for rule in self.rules:
                if rule["shift"] != shift or rule["total"] != before["total"]:
                    continue
                if any(normalize(rule[k]) != normalize(before[k]) for k in ("market", "shop")):
                    continue
                if set(map(normalize, rule_categories(rule))) != source_names:
                    continue
                if rule["total"] and rule["kind"] != before["kind"]:
                    continue
                keywords = keyword_map(rule["keyword"]).keys()
                original = keyword_map(before["keyword"]).keys()
                if keywords == original or (keywords & original and rule["label"] == before["label"]):
                    peers.append(rule)
            targets = {self.target(r) for r in peers}
            if len(targets) != 1 or None in targets:
                continue
            address_name = targets.pop()
            updated = with_categories(dict(peers[0], **{k: source[k] for k in fields}), rule_categories(source))
            if len(peers) > 1 or updated != peers[0] or color != self.color_at(coordinates(address_name)):
                yield peers, updated, address_name

    def remove_bindings(self, ids):
        removed = {self.target_point(r) or (r["row"], r["col"]) for r in self.rules if r["id"] in ids}
        self.rules[:] = [r for r in self.rules if r["id"] not in ids]
        empty = removed.difference(self.template_bindings())
        self.colors[:] = [c for c in self.colors if (self.target_point(c) or (c["row"], c["col"])) not in empty]

    def missing_shift_rules(self, source):
        """Keep existing assignments, including partial coverage of a category group."""
        for shift in self.shifts:
            if shift == source["shift"]:
                continue
            occupied = set()
            for rule in self.rules:
                if rule["shift"] != shift or rule["total"] != source["total"]:
                    continue
                if any(normalize(rule[k]) != normalize(source[k]) for k in ("market", "shop")):
                    continue
                if keyword_map(rule["keyword"]).keys() != keyword_map(source["keyword"]).keys():
                    continue
                if source["total"] and rule["kind"] != source["kind"]:
                    continue
                occupied.update(map(normalize, rule_categories(rule)))
            missing = [c for c in rule_categories(source) if normalize(c) not in occupied]
            if missing:
                yield with_categories(dict(source, shift=shift, id=uuid4().hex), missing)

    def shift_copy(self, candidate, point=None):
        shift = candidate["shift"]
        if point is None:
            if candidate.get("offset") is None:
                raise ValueError("Нет смещения от заголовка смены.")
            point = self.target_point(candidate)
            if point is None:
                raise ValueError("Не удалось определить адрес по заголовку.")
        row, col, bottom, right = self.span(*point)
        name = address(row, col)
        marked = self.marked_shift(row, col)
        if marked and marked != shift:
            raise ValueError(f"{name} отмечена для смены «{marked}».")
        if str(self.manual.get(name, self.raw(name))).startswith("="):
            raise ValueError(f"В {name} находится формула.")
        if any(self.target_point(rule) == (row, col) for rule in self.rules):
            raise ValueError(f"В {name} уже есть привязка.")
        # Recompute size, anchor and offset from the actual destination merge.
        clone = self.bind(row, col, **{k: v for k, v in candidate.items() if k not in ("row", "col")})
        if self.target(clone) != name:
            raise ValueError(f"Не удалось определить строку магазина в {name}.")
        end = address(bottom-1, right-1)
        return clone, name if end == name else f"{name}:{end}"

    def set_color(self, point, color, binding=None):
        row, col = self.span(*point)[:2]
        name = address(row, col)
        self.colors[:] = [item for item in self.colors if self.target(item) != name]
        if not color:
            return
        if binding is None:
            shift = self.shift_at(row, col)
            binding = self.bind(row, col, shift=shift, total=not self.anchor(row))
        keys = ("row", "col", "shift", "anchor", "offset", "total_label", "label_offset", "header", "size")
        self.colors.append({**{k: binding.get(k) for k in keys}, "color": color})

    def color_at(self, point):
        name = address(*point)
        return next((item["color"] for item in self.colors if self.target(item) == name), "")

    def template_bindings(self):
        """Include stale bindings at their last known address for manual repair."""
        cells = defaultdict(list)
        if self.template:
            for rule in self.rules:
                point = self.target_point(rule) or (rule["row"], rule["col"])
                cells[point].append(rule)
        return cells

    def move_bindings(self, rect, dr, dc, points=None):
        if not self.template or abs(dr) + abs(dc) != 1:
            raise ValueError("Сдвиг доступен только на шаблоне.")
        cells = self.template_bindings()
        top, left, bottom, right = rect
        selected = {(r, c) for r, c in cells if top <= r < bottom and left <= c < right}
        if points is not None:
            selected.intersection_update(points)
        if not selected:
            raise ValueError("Выделите ячейки с привязками.")
        colors = {self.target_point(item) or (item["row"], item["col"]): item for item in self.colors}
        changes = []
        destinations = set()
        for row, col in sorted(selected):
            r, c = row + dr, col + dc
            # Step past a merge, keeping stale interior positions repairable by one column.
            a, b, end_row, end_col = self.span(row, col)
            if (row, col) == (a, b):
                if dr > 0:
                    r = end_row
                if dc > 0:
                    c = end_col
                if dr < 0 or dc < 0:
                    r, c = self.span(r, c)[:2]
            if not (0 <= r < self.grid["rowCount"] and 0 <= c < self.grid["columnCount"]):
                raise ValueError("Сдвиг выходит за границы листа.")
            name = address(r, c)
            if (r, c) in destinations:
                raise ValueError(f"В {name} попадут разные ячейки. Измените выделение.")
            if self.span(r, c)[:2] != [r, c]:
                raise ValueError(f"{name} внутри объединения. Сначала разделите ячейки или измените выделение.")
            if (r, c) not in selected and ((r, c) in cells or (r, c) in colors):
                raise ValueError(f"{name} уже настроена. Включите её в выделение или выберите другое место.")
            if str(self.manual.get(name, self.raw(name))).startswith("="):
                raise ValueError(f"В {name} есть формула. Выберите другое место.")
            for rule in cells[row, col]:
                updated = self.bind(r, c, **{k: v for k, v in rule.items() if k not in ("row", "col")})
                if self.target(updated) != name:
                    raise ValueError(f"Проверьте смену и строку магазина в {name}.")
                changes.append((rule, updated))
            if (row, col) in colors:
                color = colors[row, col]
                changes.append((color, {k: updated.get(k, v) for k, v in color.items()}))
            destinations.add((r, c))
        # Do not mutate the shared template until the entire move has been validated.
        for item, updated in changes:
            item.update(updated)
        return destinations

    def background(self, name):
        cell = self.cells.get(coordinates(name), {})
        style = cell.get("userEnteredFormat", {})
        if "backgroundColorStyle" in style:
            return style["backgroundColorStyle"]
        if "backgroundColor" in style:
            return {"rgbColor": style["backgroundColor"]}
        return None

    def fill_preview(self, result):
        previous = self.day.get("backgrounds", {})
        for item in self.colors:
            name = self.target(item)
            if not name:
                continue
            value = result.values.get(name, self.raw(name))
            if value in (None, "") or (value == 0 and name not in self.manual):
                continue
            if name in result.owners and name not in result.display:
                continue
            if name not in result.display and name not in self.manual and name not in previous:
                continue
            color = item["color"]
            rgb = {channel: int(color[i:i+2], 16)/255 for channel, i in
                   (("red", 1), ("green", 3), ("blue", 5))}
            top, left, bottom, right = self.span(*coordinates(name))
            for row in range(top, bottom):
                for col in range(left, right):
                    key = address(row, col)
                    result.fills[key] = {"rgbColor": rgb}
                    result.backgrounds[key] = previous.get(key, self.background(key))
        for name, original in previous.items():
            result.fills.setdefault(name, original)

    def detach(self, key):
        # A missing choice uses automatic matching. Null explicitly suspends it.
        self.day.setdefault("choices", {})[key] = dict.fromkeys(self.supplies[key]["counts"])

    def restore_draft_shifts(self):
        """Upgrade uncommitted imports made before per-supply shift detection."""
        saved = {entry[0] for record in self.day.get("ledger", {}).values() for entry in record["entries"]}
        changed = 0
        for key, supply in self.supplies.items():
            if "shift_source" in supply or key in saved or self.day.get("choices", {}).get(key):
                continue
            previous = supply["shift"]
            assign_shift(supply, previous, self.shifts)
            changed += supply["shift"] != previous
        return changed

    def matching_rules(self, supply, category):
        category = normalize(category)
        return [r for r in self.rules if category in map(normalize, rule_categories(r))
                and (not r["market"] or normalize(r["market"]) == normalize(supply["market"]))
                and (not r["shop"] or normalize(r["shop"]) == normalize(supply["shop"]))]

    def market_conflicts(self, supply, category):
        """Find explicit exceptions that would be hidden by a marketplace mismatch."""
        title = normalize(supply["name"])
        return [r for r in self.rules if not r["total"] and r["market"] and r["shop"]
                and r["shift"] == supply["shift"]
                and normalize(r["shop"]) == normalize(supply["shop"])
                and normalize(r["market"]) != normalize(supply["market"])
                and normalize(category) in map(normalize, rule_categories(r))
                and any(term in title for term in keyword_map(r["keyword"]))]

    def market_peers(self, rule):
        return [r for r in self.rules if not r["total"]
                and all(r[k] == rule[k] for k in ("market", "shop", "kind", "label"))
                and keyword_map(r["keyword"]).keys() == keyword_map(rule["keyword"]).keys()
                and set(rule_categories(r)) == set(rule_categories(rule))]

    def calculate(self):
        result = Preview()
        buckets = defaultdict(list)
        store_bindings = defaultdict(set)
        covered = {}
        for edit in self.day.get("merge_edits", {}).values():
            if edit["rect"] in self.merges:
                covered.update(edit.get("covered", {}))
        for key, supply in self.supplies.items():
            if supply.get("shift_review"):
                result.issues[key].append(("Смена", []))
                continue
            for category, qty in supply["counts"].items():
                picked = self.day.get("choices", {}).get(key, {}).get(category, "")
                if picked is None:
                    result.issues[key].append((category, []))
                    continue
                available = self.matching_rules(supply, category)
                candidates = [r for r in available if r["shift"] == supply["shift"]]
                stores = [r for r in candidates if not r["total"]]
                general = []
                title = normalize(supply["name"])
                exception = mug_exception(category, title)
                keywords = {}
                for r in stores:
                    phrases = keyword_map(r["keyword"])
                    if not phrases:
                        general.append(r)
                    if exception:
                        phrases.pop(normalize(category), None)
                    keywords[r["id"]] = phrases
                special = [r for r in stores if any(term in title for term in keywords[r["id"]])]
                matches = special or general
                confirmed = ""
                if isinstance(picked, dict):
                    # A one-off correction belongs only to this supply on this sheet.
                    matches = [picked]
                elif not special:
                    conflicts = self.market_conflicts(supply, category)
                    if conflicts and not any(r["id"] == picked for r in general):
                        result.market_conflicts[key, category] = conflicts
                        result.issues[key].append((category, general))
                        continue
                    near = []
                    suggestions = {}
                    for r in stores:
                        for term, spelling in keywords[r["id"]].items():
                            found = possible_phrase(title, term)
                            if found:
                                near.append(r)
                                suggestions[r["id"]] = (found, spelling)
                                break
                    if near:
                        matches = near + general
                        if not any(r["id"] == picked for r in matches):
                            result.suggestions[key, category] = suggestions[near[0]["id"]]
                            result.issues[key].append((category, matches))
                            continue
                        if picked in suggestions:
                            confirmed = normalize(suggestions[picked][1])
                    elif exception or any(not r["total"] and any(term in title for term in keyword_map(r["keyword"]))
                                          for r in available):
                        result.issues[key].append((category, []))
                        continue
                if isinstance(picked, str) and picked:
                    matches = [r for r in matches if r["id"] == picked] or matches
                if len(matches) != 1:
                    result.issues[key].append((category, matches))
                    continue
                rule = matches[0]
                targets = [rule]
                for total in candidates:
                    if not total["total"] or (total["kind"] and total["kind"] != rule["kind"]):
                        continue
                    terms = keyword_map(total["keyword"])
                    if not terms or confirmed in terms or any(term in title for term in terms):
                        targets.append(total)
                seen = set()
                for binding in targets:
                    name = self.target(binding)
                    if not name:
                        point = self.target_point(binding)
                        if point and [key, category] in covered.get(address(*point), ()):
                            continue
                        result.issues[key].append((category, [binding]))
                    elif name not in seen:
                        seen.add(name)
                        buckets[name].append((key, category, qty, binding["label"]))
                        if not binding["total"]:
                            scope = tuple(normalize(binding[k]) for k in ("market", "shop", "kind"))
                            group = frozenset(map(normalize, rule_categories(binding)))
                            store_bindings[name].add((scope, group, frozenset(keyword_map(binding["keyword"]))))
        prior = self.day.get("ledger", {})
        for name in sorted(set(buckets) | set(prior)):
            entries = buckets[name]
            old = self.raw(name)
            record = prior.get(name)
            owned = record and record["value"] == old
            base = record["base"] if owned else old
            if not entries:
                if owned and name not in self.manual:
                    result.values[name] = base
                continue
            result.owners[name] = entries
            labels = {entry[3] for entry in entries}
            if len(labels) > 1 or len(store_bindings[name]) > 1:
                for key, category, _, _ in entries:
                    result.issues[key].append((category, []))
                continue
            label = labels.pop()
            numbers = [entry[2] for entry in entries]
            action = self.decisions.get(name, record.get("action") if owned else None)
            if name in self.manual:
                base = self.manual[name]
                action = self.decisions.get(name)
            elif not owned and base == 1 and self.day.get("template_inputs", {}).get(name) == 1:
                action = "replace"
            if action == "skip" and (name in self.decisions or record.get("entries") == [list(e) for e in entries]):
                result.ledger[name] = dict(base=base, value=base, action="skip", entries=[list(e) for e in entries])
                continue
            if action == "skip":
                action = None
            shown = f"{label} {sum(numbers)}".strip()
            if base not in (None, "", 0) and not action:
                result.conflicts[name] = (base, shown, label)
            if action == "add":
                try:
                    prior_numbers = addition(base, label)
                    numbers = prior_numbers + numbers
                except ValueError:
                    result.conflicts[name] = (base, shown, label)
            expression = "+".join(map(str, numbers))
            display = f"{label} {sum(numbers)}".strip()
            if len(numbers) == 1:
                value = display if label else numbers[0]
            elif label:
                value = '="' + label.replace('"', '""') + ' "&(' + expression + ')'
            else:
                value = "=" + expression
            result.values[name] = value
            result.display[name] = display
            result.ledger[name] = dict(base=base, value=value, action=action or "replace",
                                       entries=[list(e) for e in entries])
        result.values = {**self.manual, **result.values}
        self.fill_preview(result)
        self.preview = result
        return result

    def changes(self):
        return {key: value for key, value in self.preview.values.items() if self.raw(key) != value}


def addition(base, label):
    text = str(base).strip()
    if text.startswith("="):
        expression = text[1:]
        if label:
            quoted = '"' + label.replace('"', '""') + ' "'
            for prefix in (quoted + '&(', 'CONCATENATE(' + quoted + ',', 'CONCATENATE(' + quoted + ';'):
                if expression.startswith(prefix) and expression.endswith(")"):
                    expression = expression[len(prefix):-1]
                    break
        if re.fullmatch(r"\d+(?:\+\d+)*", expression):
            return [int(n) for n in expression.split("+")]
    if label and text.startswith(label + " "):
        text = text[len(label):].strip()
    if re.fullmatch(r"\d+(\.0+)?", text):
        return [int(text.split(".")[0])]
    raise ValueError("Сложение доступно для количества с той же подписью или без неё.")
