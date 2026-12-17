"""Per-sheet draft, relative cell bindings and deterministic Trigu totals."""
import re
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass, field

from .articles.core.trigu_api import TriguClient

SHIFTS = ("Утро", "День", "Вечер")
TEMPLATES = ("пустышка", "пустышка (без дня)")


def normalize(value):
    return " ".join(str(value or "").casefold().split())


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


def load_supplies(selected, shift, existing):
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
                           shop=supply.shop, market=supply.marketplace, shift=shift, counts=dict(counts))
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
        self.shifts = {}
        for (row, col), cell in sorted(self.cells.items()):
            if row == 0:
                name = str(scalar(cell) or "").strip().capitalize()
                if name in SHIFTS:
                    self.shifts[name] = col
        self.layout = TEMPLATES[0 if "День" in self.shifts else 1]
        self.template = normalize(self.title) in TEMPLATES
        self.state = deepcopy(state)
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

    def span(self, row, col):
        for rect in self.merges:
            if rect[0] <= row < rect[2] and rect[1] <= col < rect[3]:
                return rect
        return [row, col, row + 1, col + 1]

    def raw(self, name):
        return scalar(self.cells.get(coordinates(name), {}))

    def anchor(self, row):
        return normalize(scalar(self.cells.get((row, 0), {})))

    def target(self, rule, shift=None):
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
            if shift not in self.shifts:
                return None
            col = self.shifts[shift] + rule["offset"]
        if not (0 <= row < self.grid["rowCount"] and 0 <= col < self.grid["columnCount"]):
            return None
        rect = self.span(row, col)
        if rect[:2] != [row, col] or [rect[2]-row, rect[3]-col] != rule["size"]:
            return None
        return address(row, col)

    def bind(self, row, col, **fields):
        rect = self.span(row, col)
        row, col = rect[:2]
        start = self.shifts.get(fields["shift"])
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

    def set_color(self, point, color, binding=None):
        row, col = self.span(*point)[:2]
        name = address(row, col)
        self.colors[:] = [item for item in self.colors if self.target(item) != name]
        if not color:
            return
        if binding is None:
            shift = next((s for s, start in self.shifts.items() if start <= col < start + 6), "")
            binding = self.bind(row, col, shift=shift, total=not self.anchor(row))
        keys = ("row", "col", "shift", "anchor", "offset", "total_label", "label_offset", "header", "size")
        self.colors.append({**{k: binding.get(k) for k in keys}, "color": color})

    def color_at(self, point):
        name = address(*point)
        return next((item["color"] for item in self.colors if self.target(item) == name), "")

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

    def calculate(self):
        result = Preview()
        buckets = defaultdict(list)
        store_bindings = defaultdict(set)
        for key, supply in self.supplies.items():
            for category, qty in supply["counts"].items():
                candidates = [rule for rule in self.rules if
                              rule["shift"] == supply["shift"]
                              and normalize(rule["category"]) == normalize(category)
                              and (not rule["market"] or normalize(rule["market"]) == normalize(supply["market"]))
                              and (not rule["shop"] or normalize(rule["shop"]) == normalize(supply["shop"]))]
                stores = [r for r in candidates if not r["total"]]
                general = [r for r in stores if not r["keyword"]]
                title = normalize(supply["name"])
                special = [r for r in stores if r["keyword"] and normalize(r["keyword"]) in title]
                matches = special or general
                picked = self.day.get("choices", {}).get(key, {}).get(category)
                if not special:
                    near = [r for r in stores if r["keyword"] and possible_phrase(title, r["keyword"])]
                    if near:
                        matches = near + general
                        if not any(r["id"] == picked for r in matches):
                            result.suggestions[key, category] = near
                            result.issues[key].append((category, matches))
                            continue
                if picked:
                    matches = [r for r in matches if r["id"] == picked] or matches
                if len(matches) != 1:
                    result.issues[key].append((category, matches))
                    continue
                rule = matches[0]
                targets = [rule] + [r for r in candidates if r["total"] and
                                   (normalize(r["keyword"]) in title or
                                    normalize(r["keyword"]) == normalize(rule["keyword"])) and
                                   (not r["kind"] or r["kind"] == rule["kind"])]
                seen = set()
                for binding in targets:
                    name = self.target(binding)
                    if not name:
                        result.issues[key].append((category, [binding]))
                    elif name not in seen:
                        seen.add(name)
                        buckets[name].append((key, category, qty, binding["label"]))
                        if not binding["total"]:
                            store_bindings[name].add(tuple(normalize(binding[k]) for k in
                                                           ("market", "shop", "category", "keyword", "kind")))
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
