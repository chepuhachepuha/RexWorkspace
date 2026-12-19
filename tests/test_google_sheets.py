from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from rex_workspace.google_sheets import (
    SERVICE, Workbook, grid_range, service_requests, sheet_requests, spreadsheet_id_from,
)
from rex_workspace.order_counts import CountSheet, address, coordinates, entered, load_supplies, addition, assign_shift


def sheet():
    props = dict(title="17.12", sheetId=0, index=0, gridProperties=dict(
        rowCount=1000, columnCount=28, frozenRowCount=1, frozenColumnCount=6,
    ))
    rows = [{"values": [{} for _ in range(28)]} for _ in range(30)]
    for name, value in {"G1": "Утро", "M1": "Вечер", "A25": "Никита", "I29": "=G25+1"}.items():
        row, col = coordinates(name)
        rows[row]["values"][col] = {"userEnteredValue": entered(value)}
    return dict(properties=props, data=[{"rowData": rows}], merges=[grid_range(0, [24, 6, 25, 9])])


def supply(name, qty):
    return dict(name=name, number=name, shop="Никита", market="WB", shift="Утро", counts={"Футболки": qty})


def rule(model, col, keyword="", caption="", total=False):
    return model.bind(28 if total else 24, col, id=str(col), market="WB", shop="" if total else "Никита",
                      category="Футболки", keyword=keyword, label=caption, kind="Обычные", shift="Утро", total=total)


class GoogleSheetsTests(unittest.TestCase):
    def setUp(self):
        self.model = CountSheet(sheet(), {})
        self.model.rules.append(rule(self.model, 6))
        self.model.supplies.update(a=supply("Никита", 28), b=supply("Вторая", 15))

    def test_merge_filled_cells_keeps_top_left_formula(self):
        for other, rect in (("D3", [2, 2, 3, 4]), ("C4", [2, 2, 4, 3])):
            with self.subTest(other=other):
                model = CountSheet(sheet(), {})
                model.cells[2, 2] = {"userEnteredValue": entered("=1+2")}
                model.cells[coordinates(other)] = {"userEnteredValue": entered(8)}
                model.manual[other] = 12
                model.calculate()
                model.edit_merge(rect, [], True)
                model.calculate()
                self.assertEqual(model.raw("C3"), "=1+2")
                self.assertEqual(model.changes(), {other: None})
                clear, merge = sheet_requests(model)
                self.assertEqual(clear["updateCells"]["rows"][0]["values"][0]["userEnteredValue"], entered(None))
                self.assertEqual(merge["mergeCells"]["range"], grid_range(0, rect))

    def test_merge_keeps_left_supply_and_preserves_bindings(self):
        model = self.model
        model.rules.append(rule(model, 9, "дети", "Дети"))
        model.supplies["b"]["name"] = "Дети"
        rules = deepcopy(model.rules)
        self.assertEqual(model.calculate().values["J25"], "Дети 15")
        rect = [24, 6, 25, 10]
        model.edit_merge(rect, list(model.merges), True)
        result = model.calculate()
        self.assertFalse(result.issues)
        self.assertEqual(result.values, {"G25": 28, "J25": None})
        self.assertEqual(model.rules, rules)
        model.edit_merge(rect, [rect], False)
        self.assertEqual(model.calculate().values, {"G25": 28, "J25": "Дети 15"})

    def test_parse_google_spreadsheet_link(self):
        self.assertEqual(spreadsheet_id_from("https://docs.google.com/spreadsheets/u/0/d/ABC_123/edit#gid=0"), "ABC_123")
        with self.assertRaises(ValueError):
            spreadsheet_id_from("https://example.test/spreadsheets/d/ABC_123/edit")
        self.assertEqual(address(*coordinates("AA101")), "AA101")

    def test_per_supply_exceptions_totals_and_repeat(self):
        model = self.model
        model.rules.extend([rule(model, 9, "дети", "Дети"), rule(model, 7, total=True)])
        model.supplies.update(c=supply("ДЕТИ", 12), d=supply("Никита дети", 8))
        result = model.calculate()
        self.assertEqual(result.values, {"G25": "=28+15", "J25": '="Дети "&(12+8)', "H29": "=28+15+12+8"})
        self.assertEqual(result.display["J25"], "Дети 20")
        self.assertEqual(len(result.owners["G25"]), 2)
        self.assertFalse(result.issues)
        model.day["ledger"] = result.ledger
        for key, value in result.values.items():
            model.cells[coordinates(key)] = {"userEnteredValue": entered(value)}
        model.calculate()
        self.assertEqual(sheet_requests(model), [])
        model.supplies.clear()
        model.calculate()
        self.assertEqual(model.changes(), {"G25": None, "J25": None, "H29": None})
        self.assertEqual(model.raw("I29"), "=G25+1")

    def test_multiple_categories_share_store_and_total_with_keyword_exception(self):
        model = self.model
        names = ["Футболки", "Кружки"]
        model.rules[0]["categories"] = names
        model.rules.extend([dict(rule(model, 7, total=True), categories=names),
                            dict(rule(model, 9, "хамелеон"), category="Кружки")])
        model.supplies["a"]["counts"]["Кружки"] = 2
        model.supplies["b"].update(name="Кружки хамелеон", counts={"Кружки": 4})
        result = CountSheet(sheet(), model.state).calculate()
        self.assertEqual(result.values, {"G25": "=28+2", "J25": 4, "H29": "=28+2+4"})
        self.assertFalse(result.issues)

    def test_night_column_and_merged_layout_require_explicit_assignment(self):
        data = sheet()
        data["data"][0]["rowData"][0]["values"][18] = {"userEnteredValue": entered("Ночь")}
        model = CountSheet(data, {})
        self.assertEqual(model.shifts["Ночь"], 18)
        model.rules.append(rule(model, 6))
        model.supplies["a"] = dict(supply("Никита", 2), shift="Ночь")
        self.assertIn("a", model.calculate().issues)
        model.rules.append(dict(rule(model, 18), shift="Ночь"))
        self.assertEqual(model.calculate().values, {"S25": 2})
        model.merges.append([24, 18, 25, 24])
        self.assertIn("a", model.calculate().issues)
        self.assertFalse(model.preview.values)

    def test_chameleon_waits_for_its_own_cell(self):
        model = self.model
        model.supplies["a"].update(name="Кружки", counts={"Кружки": 4})
        model.supplies["b"].update(name="Кружки ХАМЕЛЕОН", counts={"Кружки": 2})
        model.rules[:] = [dict(rule(model, 6), category="Кружки")]
        self.assertEqual(model.calculate().values, {"G25": 4})
        self.assertIn("b", model.preview.issues)
        model.rules[0]["keyword"] = "кружки"
        model.rules.append(dict(rule(model, 9, "хамелеон"), category="Кружки", shift="Вечер"))
        self.assertEqual(model.calculate().values, {"G25": 4})
        model.rules[1]["shift"] = "Утро"
        self.assertEqual(model.calculate().values, {"G25": 4, "J25": 2})
        self.assertFalse(model.preview.issues)

    def test_detach_and_reassign_only_one_supply_after_save(self):
        model = self.model
        model.rules.append(rule(model, 7, total=True))
        result = model.calculate()
        model.day["ledger"] = result.ledger
        for key, value in result.values.items():
            model.cells[coordinates(key)] = {"userEnteredValue": entered(value)}
        model.detach("a")
        self.assertEqual(model.calculate().values, {"G25": 15, "H29": 15})
        self.assertIn("a", model.preview.issues)
        model.day["choices"]["a"]["Футболки"] = rule(model, 9)
        restored = CountSheet(sheet(), model.state)
        self.assertEqual(restored.calculate().values, {"J25": 28, "G25": 15, "H29": "=28+15"})
        self.assertFalse(restored.preview.issues)
        self.assertEqual(len(restored.rules), 2)

    def test_mugs_and_chameleon_fill_separately_after_opening_another_day(self):
        model = self.model
        model.rules[:] = [dict(rule(model, 6), category="Кружки"),
                          dict(rule(model, 9, "хамелеон", "Хамелеон"), category="Кружки")]
        model.set_color((24, 6), "#ff0000")
        model.set_color((24, 9), "#0000ff")
        next_day = sheet()
        next_day["properties"].update(sheetId=12, title="18.12")
        next_day["data"][0]["rowData"].insert(24, {})
        for merge in next_day["merges"]:
            merge["startRowIndex"] += 1
            merge["endRowIndex"] += 1
        loaded = CountSheet(next_day, model.state)
        self.assertFalse(loaded.calculate().fills)
        for name, count in (("Кружки", 4), ("Кружки ХАМЕЛЕОН", 2), ("Хамелеон 18.12", 3)):
            loaded.supplies[name] = dict(supply(name, count), counts={"Кружки": count})
        preview = loaded.calculate()
        self.assertEqual(preview.values, {"G26": 4, "J26": '="Хамелеон "&(2+3)'})
        self.assertEqual(set(preview.fills), {"G26", "H26", "I26", "J26"})
        self.assertEqual(preview.fills["G26"]["rgbColor"]["red"], 1)
        self.assertEqual(preview.fills["J26"]["rgbColor"]["blue"], 1)
        self.assertFalse(preview.issues)
        fills = [r["repeatCell"] for r in sheet_requests(loaded) if "repeatCell" in r]
        self.assertEqual(len(fills), 4)
        self.assertTrue(all("userEnteredValue" not in r["fields"] for r in fills))

    def test_remove_supply_restores_original_background(self):
        model = self.model
        original = {"themeColor": "ACCENT1"}
        model.cells[24, 6] = {"userEnteredFormat": {"backgroundColorStyle": original}}
        model.set_color((24, 6), "#ff0000")
        preview = model.calculate()
        model.day.update(backgrounds=preview.backgrounds, ledger=preview.ledger)
        model.cells[24, 6] = {"userEnteredFormat": {"backgroundColorStyle": preview.fills["G25"]},
                              "userEnteredValue": entered(preview.values["G25"])}
        model.supplies.clear()
        self.assertEqual(model.calculate().fills["G25"], original)
        self.assertFalse(model.preview.backgrounds)

    def test_occupied_cell_and_changed_shift(self):
        model = self.model
        model.cells[24, 6] = {"userEnteredValue": entered(10)}
        self.assertIn("G25", model.calculate().conflicts)
        model.decisions["G25"] = "add"
        self.assertEqual(model.calculate().values["G25"], "=10+28+15")
        model.decisions["G25"] = "skip"
        self.assertFalse(model.calculate().values)
        model.supplies["a"]["shift"] = "Вечер"
        self.assertIn("a", model.calculate().issues)
        model.rules.append(dict(rule(model, 12), shift="Вечер", offset=0))
        self.assertEqual(model.calculate().values["M25"], 28)

    def test_template_placeholder_and_manual_one(self):
        source = sheet()
        source["data"][0]["rowData"][24]["values"][9] = {"userEnteredValue": entered(1)}
        model = CountSheet(source, {}, source=123)
        model.rules.append(rule(model, 9, "дети", "Дети"))
        model.supplies["first"] = supply("Дети", 1)
        preview = model.calculate()
        self.assertFalse(preview.conflicts)
        self.assertEqual(preview.values["J25"], "Дети 1")
        model.supplies["second"] = supply("Дети", 1)
        self.assertEqual(model.calculate().values["J25"], '="Дети "&(1+1)')
        for value in ('="Дети "&(1+1)', '=CONCATENATE("Дети ",1+1)', '=CONCATENATE("Дети ";1+1)'):
            self.assertEqual(addition(value, "Дети"), [1, 1])
        model.manual["J25"] = 1
        self.assertIn("J25", model.calculate().conflicts)
        model.manual.clear()
        model.day["ledger"] = preview.ledger
        model.cells[24, 9] = {"userEnteredValue": entered("Дети 1")}
        model.supplies.clear()
        self.assertEqual(model.calculate().values["J25"], 1)

    def test_comma_keywords_count_each_supply_once_and_filter_totals(self):
        model = self.model
        model.rules.extend([rule(model, 9, " Дети , , аниме, ДЕТИ, меняет цвет, "),
                            rule(model, 7, "аниме, зима", total=True)])
        model.supplies.update(c=supply("Дети АНИМЕ", 2), d=supply("Меняет  цвет", 3),
                              e=supply("Дети", 4), f=supply("Аниме", 5))
        result = model.calculate()
        self.assertEqual(result.values, {"G25": "=28+15", "J25": "=2+3+4+5", "H29": "=2+5"})
        self.assertFalse(result.issues)
        model.rules.append(rule(model, 10, "лето, аниме"))
        self.assertEqual(set(model.calculate().issues), {"c", "f"})

    def test_typo_in_second_keyword_confirms_only_its_total(self):
        model = self.model
        model.rules.extend([rule(model, 9, "дети, Хамелеон"), rule(model, 7, "хамелеон", total=True),
                            rule(model, 8, "дети", total=True)])
        model.supplies["a"]["name"] = "Заказ хамелион"
        result = model.calculate()
        self.assertEqual(result.suggestions["a", "Футболки"], ("хамелион", "Хамелеон"))
        self.assertEqual(result.values, {"G25": 15})
        model.day["choices"] = {"a": {"Футболки": "9"}}
        self.assertEqual(model.calculate().values, {"G25": 15, "J25": 28, "H29": 28})

    def test_misspelling_requires_choice_even_with_fallback(self):
        model = self.model
        model.rules.append(rule(model, 9, "хамелеон", "Хамелеон"))
        for word in ("хамелион", "хамлеон", "хамелеоон", "ХАМЕЛЕНО"):
            model.supplies["a"]["name"] = f"Магазин — {word} 01.01"
            preview = model.calculate()
            self.assertIn(("a", "Футболки"), preview.suggestions)
            self.assertEqual(preview.values, {"G25": 15})
        model.day["choices"] = {"a": {"Футболки": "9"}}
        self.assertEqual(model.calculate().values["J25"], "Хамелеон 28")
        model.day["choices"]["a"]["Футболки"] = "6"
        self.assertEqual(model.calculate().values, {"G25": "=28+15"})
        model.supplies["a"]["name"] = "Хамелеон"
        self.assertEqual(model.calculate().values["J25"], "Хамелеон 28")

    def test_single_suggestion_without_fallback_and_wrong_store(self):
        model = self.model
        model.rules[:] = [rule(model, 9, "дети", "Дети")]
        model.supplies["a"]["name"] = "Никита Дтеи"
        model.supplies["b"].update(shop="Другой", name="Никита Дтеи")
        preview = model.calculate()
        self.assertFalse(preview.values)
        self.assertEqual(set(preview.suggestions), {("a", "Футболки")})

    def test_ambiguous_keywords_and_moved_anchor(self):
        model = self.model
        model.rules.extend([rule(model, 9, "дети"), rule(model, 10, "аниме")])
        model.supplies["a"]["name"] = "Дети аниме"
        self.assertEqual(len(model.calculate().issues["a"][0][1]), 2)
        model.day["choices"] = {"a": {"Футболки": "9"}}
        self.assertEqual(model.calculate().values["J25"], 28)
        moved = sheet()
        moved["data"][0]["rowData"].insert(24, {})
        model = CountSheet(moved, model.state)
        self.assertEqual(model.target(model.rules[1]), "J26")
        self.assertIsNone(model.target(model.rules[0]))

    @patch("rex_workspace.order_counts.TriguClient")
    def test_mixed_shifts_in_one_import(self, client):
        client.return_value.get_supply_items.return_value = [{"category": "Балаклава", "quantity": 2}]
        names = ["Никита Озон вечер Балаклавы 1 18.12", "Никита Озон ВЕЧЕР Балаклавы (тепл) 2 18.12",
                 "Никита Озон утро Балаклавы (тепл) 1 19.12", "Заказ_(ночь)", "День-1", "Вечеринка"]
        items = [SimpleNamespace(name=name, shop="Никита Озон", marketplace="OZON", number=str(i))
                 for i, name in enumerate(names)]
        data = load_supplies(items, "Утро", set())
        self.assertEqual([row["shift"] for row in data.values()],
                         ["Вечер", "Вечер", "Утро", "Ночь", "День", "Утро"])
        self.assertEqual(data["ozon:5"]["shift_source"], "fallback")

    def test_shift_typos_conflicts_and_unavailable_shifts_wait_for_confirmation(self):
        model = self.model
        model.supplies.pop("b")
        for name, expected in (("вечре", "Вечер"), ("вчер", "Вечер"), ("вечир", "Вечер"),
                               ("вечеер", "Вечер"), ("утор", "Утро"), ("утро/вечер", ""),
                               ("день", ""), ("ночь", "")):
            with self.subTest(name=name):
                row = model.supplies["a"]
                row["name"] = "Никита " + name
                assign_shift(row, "Утро", model.shifts)
                self.assertEqual(row["shift_review"]["suggested"], expected)
                self.assertFalse(model.calculate().values)
                self.assertIn("a", model.preview.issues)

    def test_custom_shift_areas_persist_per_template_and_route_supplies(self):
        model = self.model
        name = model.add_shift("  Поздний   вечер ")
        self.assertEqual(name, model.add_shift("поздний вечер"))
        model.mark_shift([23, 6, 26, 11], name)
        self.assertEqual(model.target(model.rules[0]), "G25")
        self.assertEqual(model.rules[0]["shift"], name)
        model.mark_shift([24, 9, 25, 10], "Вечер")
        self.assertEqual(model.shift_at(24, 9), "Вечер")
        model.mark_shift([24, 9, 25, 10], "")
        self.assertEqual(model.shift_at(24, 9), "Утро")
        self.assertEqual(model.shift_at(24, 10), name)
        self.assertEqual(model.shift_at(23, 9), name)
        self.assertEqual(model.shift_at(25, 9), name)
        other = sheet()
        other["properties"]["sheetId"] = 42
        loaded = CountSheet(other, model.state)
        self.assertEqual(loaded.shift_at(24, 6), name)
        entry = supply("Никита ПОЗДНИЙ ВЕЧЕР 1", 5)
        assign_shift(entry, "Утро", loaded.shifts)
        self.assertEqual(entry["shift"], name)
        loaded.supplies["new"] = entry
        self.assertEqual(loaded.calculate().values, {"G25": 5})
        other["data"][0]["rowData"][0]["values"][18] = {"userEnteredValue": entered("День")}
        self.assertNotIn(name, CountSheet(other, model.state).shifts)

    def test_area_keeps_merged_cells_whole_and_blocks_wrong_shift_copy(self):
        model = self.model
        with self.assertRaises(ValueError):
            model.mark_shift([23, 7, 26, 10], "Вечер")
        self.assertFalse(model.shift_config["areas"])
        model.mark_shift([24, 12, 25, 13], model.add_shift("Резерв"))
        self.assertIsNone(model.target(model.rules[0], "Вечер"))
        self.assertIsNone(model.target(model.rules[0], "Резерв"))
        entry = supply("Никита резрев", 2)
        assign_shift(entry, "Утро", model.shifts)
        self.assertEqual(entry["shift_review"]["suggested"], "Резерв")
        self.assertEqual(sheet_requests(model), [])

    def test_move_template_bindings_keeps_totals_color_and_sheet_values(self):
        source = sheet()
        source["properties"]["title"] = "Пустышка без дня"
        model = CountSheet(source, {})
        model.rules.extend([rule(model, 6), rule(model, 9, "дети", "Дети"), rule(model, 7, total=True)])
        model.set_color((24, 6), "#ff0000", model.rules[0])
        model.set_color((24, 9), "#0000ff", model.rules[1])
        self.assertEqual(model.move_bindings([24, 6, 25, 10], 0, 1), {(24, 9), (24, 10)})
        self.assertEqual(model.color_at((24, 9)), "#ff0000")
        self.assertEqual(model.color_at((24, 10)), "#0000ff")
        self.assertEqual(model.move_bindings([24, 6, 25, 11], 0, -1), {(24, 6), (24, 9)})
        model.move_bindings([24, 6, 29, 10], 1, 0)
        model.calculate()
        self.assertEqual(sheet_requests(model), [])
        self.assertEqual(model.raw("I29"), "=G25+1")
        loaded = CountSheet(sheet(), model.state)
        loaded.supplies.update(a=supply("Обычные", 5), b=supply("Дети", 3))
        self.assertEqual(loaded.calculate().values, {"G26": 5, "J26": "Дети 3", "H30": "=5+3"})
        self.assertEqual(loaded.color_at((25, 6)), "#ff0000")

    def test_template_move_is_atomic_on_collisions_and_formula(self):
        source = sheet()
        source["properties"]["title"] = "пустышка (без дня)"
        model = CountSheet(source, {})
        model.rules.extend([rule(model, 6), rule(model, 9), rule(model, 7, total=True)])
        before = deepcopy(model.state)
        for rect in ([24, 6, 25, 9], [24, 6, 29, 10]):
            with self.assertRaises(ValueError):
                model.move_bindings(rect, 0, 1)
            self.assertEqual(before, model.state)
        with self.assertRaises(ValueError):
            CountSheet(sheet(), before).move_bindings([24, 6, 25, 9], -1, 0)

    def test_shift_copy_rebinds_to_destination_merge_and_skips_existing_categories(self):
        model = self.model
        model.rules.clear()
        model.supplies.clear()
        model.merges.append([9, 14, 10, 16])
        source = model.bind(9, 9, id="morning", shop="Кристабелл Озон", market="OZON",
                            shift="Утро", category="Лонгслив", categories=["Лонгслив", "Лонгсливы"],
                            total=False, kind="Обычные", keyword="", label="Лонги")
        model.rules.append(source)
        candidate, = model.missing_shift_rules(source)
        clone, destination = model.shift_copy(candidate)
        self.assertEqual((destination, clone["offset"], clone["size"]), ("O10:P10", 2, [1, 2]))
        self.assertNotEqual(clone["id"], source["id"])
        self.assertEqual(model.target(source), "J10")
        model.rules.append(clone)
        self.assertFalse(list(model.missing_shift_rules(source)))
        model.supplies["night"] = dict(supply("Кристабелл вечер", 4), shop=source["shop"],
                                       market="OZON", shift="Вечер", counts={"Лонгсливы": 4})
        self.assertEqual(model.calculate().values, {"O10": "Лонги 4"})
        clone.pop("categories")
        remaining, = model.missing_shift_rules(source)
        self.assertEqual(remaining["category"], "Лонгсливы")
        with self.assertRaises(ValueError):
            model.shift_copy(remaining)
        self.assertEqual(model.shift_copy(remaining, (9, 16))[1], "Q10")

    def test_legacy_draft_rechecks_unsaved_shifts_only(self):
        model = self.model
        model.rules.append(dict(rule(model, 12), shift="Вечер", offset=0))
        model.supplies["a"]["name"] = "Никита вечер"
        model.supplies["b"].update(name="Никита вечер", shift_source="manual")
        model.supplies["c"] = supply("Вечер", 4)
        model.day["choices"] = {"c": {"Футболки": "6"}}
        self.assertEqual(model.restore_draft_shifts(), 1)
        self.assertEqual(model.calculate().values, {"M25": 28, "G25": "=15+4"})
        self.assertEqual(model.restore_draft_shifts(), 0)

    @patch("rex_workspace.order_counts.TriguClient")
    def test_import_quantity_and_duplicates(self, client):
        client.return_value.get_supply_items.return_value = [
            {"category": "Кепки", "quantity": 3}, {"category": "Кепки", "quantity": 4},
        ]
        item = SimpleNamespace(name="Никита", shop="Никита", marketplace="WB", number="1")
        data = load_supplies([item, item], "Вечер", set())
        self.assertEqual(data["wb:1"]["counts"], {"Кепки": 7})
        self.assertFalse(load_supplies([item], "Вечер", set(data)))
        client.return_value.get_supply_items.assert_called_once_with("1")

    def test_atomic_new_day_and_protected_state(self):
        model = self.model
        model.source = 8
        model.merges = [[24, 6, 25, 8]]
        self.assertTrue(model.calculate().issues)
        model.rules[0] = rule(model, 6)
        model.calculate()
        requests = sheet_requests(model)
        self.assertEqual([next(iter(r)) for r in requests], ["duplicateSheet", "unmergeCells", "updateCells", "mergeCells"])
        self.assertEqual(requests[0]["duplicateSheet"]["sourceSheetId"], 8)
        metadata = service_requests(None, model.state)
        self.assertTrue(metadata[0]["addSheet"]["properties"]["hidden"])
        self.assertEqual(metadata[0]["addSheet"]["properties"]["title"], SERVICE)
        service = metadata[0]["addSheet"]["properties"]
        revision = model.state["revision"]
        self.assertEqual(service_requests(service, model.state)[0]["deleteNamedRange"]["namedRangeId"], revision)

    def test_remote_edits_prevent_write(self):
        model = self.model
        model.calculate()
        remote = deepcopy(model.sheet)
        remote["data"][0]["rowData"][24]["values"][6] = {"userEnteredValue": entered(55)}
        book = Workbook(Mock(), "fake")
        book.catalog = Mock(return_value=([remote["properties"]], None))
        book.read = Mock(return_value=([], None, remote, {}))
        with self.assertRaisesRegex(ValueError, "G25"):
            book.save(model, None, "edit")
        book.session.post.assert_not_called()

    def test_read_write_shared_workbook_and_retry(self):
        model = self.model
        model.calculate()
        session = Mock()
        book = Workbook(session, "test")
        tabs = [{"properties": model.sheet["properties"]}]
        session.get.return_value.json.side_effect = [
            {"sheets": tabs}, {"sheets": [model.sheet]},
        ]
        session.post.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            book.save(deepcopy(model), None, "first")
        requests = session.post.call_args.kwargs["json"]["requests"]
        service = requests[1]["addSheet"]["properties"]
        rows = requests[-1]["updateCells"]["rows"]
        for row in rows:
            cell = row["values"][0]
            cell["formattedValue"] = str(next(iter(cell["userEnteredValue"].values())))
        tabs = {"sheets": [*tabs, {"properties": service}]}
        data = {"sheets": [model.sheet, {"properties": service, "data": [{"rowData": rows}]}]}
        session.get.return_value.json.side_effect = [tabs, data, tabs, data, tabs, data]
        visible, _, _, state = book.save(deepcopy(model), None, "first")
        self.assertEqual(len(visible), 1)
        self.assertEqual(state["days"]["0"]["supplies"], model.supplies)
        self.assertEqual(state["days"]["0"]["ledger"]["G25"]["value"], "=28+15")
        with self.assertRaisesRegex(ValueError, "Другой компьютер"):
            book.save(deepcopy(model), None, "another")
        session.post.assert_called_once()
