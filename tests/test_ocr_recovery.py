"""Row isolation, source coordinates, and the optional second reader."""

import unittest
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from auditor.documents import Document
from auditor.ocr_grid import (
    _confirmed_number,
    _read_cells,
    _rows,
    read_embedded,
    verifier_for,
)
from auditor.rules import Result, check_budget
from tests.test_ocr_layout import tsv


def table(*, partial=True, header=None):
    rows = (
        header or ("Работа", "Цена", "Часы", "Сумма"),
        ("Огранка", "310", "5", "1600"),
        ("Мойка", "175", "", "350"),
        ("Всего", "", "", "1950"),
    )
    fields = {(i, j): s for i, row in enumerate(rows, 1) for j, s in enumerate(row, 1)}
    boxes = {
        k: ((x * 100, y * 50, x * 100 + 80, y * 50 + 35), b"")
        for k in fields
        for y, x in [k]
    }
    return _rows(fields, boxes, {}, 1, partial=partial)


class RecoveryTests(unittest.TestCase):
    def test_partial_row_never_enters_total(self):
        rows = table()
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(c.disputed and c.number is None for c in rows[2].cells))
        doc = Document(
            "budget", "Скан", rows, raster_pages={1}, unverified_raster_pages={1}
        )
        result = Result({"budget": doc})
        check_budget(result, doc)
        self.assertEqual(result.checks["budget_total"], {"manual": 1})
        self.assertEqual(len(result.calculations), 1)
        self.assertEqual(result.calculations[0]["claimed"], "1600.00")
        self.assertFalse(result.calculations[0]["matches"])
        self.assertIn("пикс.", rows[1].cells[-1].location)
        self.assertFalse(table(partial=False))

    def test_conflicting_columns_stop_table(self):
        self.assertFalse(table(header=("Работа", "Цена", "Цена", "Сумма")))

    def test_missing_crop_keeps_following_cell_id(self):
        first = tsv((((12, "113"),),))
        last = tsv((((12, "417"),),)).replace("5\t1\t", "5\t3\t")
        run = Mock(return_value=first + "\n" + last)
        with TemporaryDirectory() as work:
            images = dict.fromkeys(("A", "B", "C"), b"")
            self.assertEqual(_read_cells(images, run, work), {})
            self.assertEqual(
                _read_cells(images, run, work, allow_missing=True),
                {"A": first, "B": "", "C": last},
            )
            run.return_value = last.replace("5\t3\t", "5\t4\t")
            self.assertFalse(_read_cells(images, run, work, allow_missing=True))

    def test_numeric_disagreement_never_repaired(self):
        key = (2, 3)
        confirm = Mock(return_value=True)
        for word in ("43", "-42", "4.2", "+42"):
            record = tsv((((12, word),),))
            self.assertFalse(
                _confirmed_number(
                    {(1, key): b""}, {(1, key): record}, key, "42", None, confirm
                )
            )
        confirm.assert_not_called()

    def test_second_reader_may_only_confirm(self):
        model = Mock()
        with patch.dict(
            "sys.modules", {"auditor.ocr_reader": SimpleNamespace(read_number=model)}
        ):
            confirm = verifier_for("local.onnx")
            for answer, expected in [
                (("75", 0.99), True),
                (("75", 0.60), False),
                (("76", 0.999), False),
                (("075", 0.98), False),
                (("", 0), False),
            ]:
                model.return_value = answer
                self.assertEqual(confirm(b"", "75"), expected)
            model.side_effect = OSError()
            with self.assertLogs("auditor.ocr_grid", level="WARNING"):
                self.assertFalse(confirm(b"", "75"))

    def test_outer_scale_blocks_partial_products(self):
        with (
            patch("auditor.ocr_grid.grid_cells", return_value={1: True}),
            patch("auditor.ocr_grid.read_grid") as recover,
        ):
            normal = tsv((((0, "Таблица"),),))
            self.assertFalse(
                read_embedded(
                    b"",
                    1,
                    "Суммы в тысячах рублей",
                    normal,
                    Mock(),
                    None,
                    Mock(),
                    lambda: normal,
                    None,
                )
            )
            recover.assert_not_called()
