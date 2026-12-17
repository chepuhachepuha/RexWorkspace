from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from rex_workspace.google_sheets import (
    SERVICE, Workbook, grid_range, service_requests, sheet_requests, spreadsheet_id_from,
)
from rex_workspace.order_counts import CountSheet, address, coordinates, entered, load_supplies, addition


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
