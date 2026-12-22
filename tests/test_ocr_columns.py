import unittest
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from auditor.documents import Document
from auditor.ocr_columns import _preamble, read_columns
from auditor.ocr_grid import _rules
from auditor.rules import Result, check_budget
from tests.test_ocr_layout import tsv

TITLE = ((24, "Работа"), (240, "Тариф"), (390, "Часы"), (510, "Сумма"))
ROWS = (
    ((24, "Ведомость"),),
    TITLE,
    ((24, "Покраска"), (240, "560"), (390, "2"), (510, "1120")),
    ((24, "Подготовка"), (240, "120"), (390, "4"), (510, "400")),
    ((24, "Итого"), (510, "1520")),
    ((24, "Проверил"), (290, "Иванов")),
)


def run_scan(rows=ROWS, *, change=None, extra=False):
    secondary = tsv(rows)
    # First OCR pass reads the right column after the rest of the table.
    right = []
    left = []
    pixels = bytearray([255]) * (640 * 320)
    for record in secondary.splitlines():
        bits = record.split("\t")
        x, y = map(int, bits[6:8])
        pixels[y * 640 + x] = 0
        if x == 510:
            bits[2] = "2"
            right.append("\t".join(bits))
        else:
            left.append(record)
    if extra:
        for x in range(330, 343):
            pixels[100 * 640 + x] = 0
    original = "\n".join(left + right)
    if change:
        original = original.replace(*change)
    layer = " ".join(s.split("\t")[-1] for s in original.splitlines())
    with TemporaryDirectory() as work:
        found = read_columns(
            b"P5\n640 320\n255\n" + pixels,
            2,
            layer,
            original,
            Mock(return_value=secondary),
            work,
        )
    doc = Document("budget", "Скан", found, raster_pages={2})
    result = Result({"budget": doc})
    check_budget(result, doc)
    return found, result


class ScanColumns(unittest.TestCase):
    def test_period_in_preamble_does_not_hide_unrelated_numbers(self):
        for text in (
            "Срок с 01.04.2025 по 20.05.2025",
            "Выезд 29 февраля 2024 г.",
            "2027-02-14 - 2027-03-01",
        ):
            self.assertEqual(_preamble(text), 0)
            self.assertEqual(_preamble(text + " 350 700"), 1)
            self.assertEqual(_preamble(text + " 35 70"), 2)
        self.assertGreater(_preamble("29 февраля 2023 г."), 0)
        self.assertGreater(_preamble("32.13.2024"), 0)

    def test_column_order_and_pixel_references(self):
        rows, result = run_scan()
        self.assertEqual(result.checks["budget_product"], {"passed": 1, "failed": 1})
        self.assertEqual(result.checks["budget_total"], {"passed": 1})
        self.assertEqual(result.calculations[1]["computed"], "480.00")
        self.assertEqual(result.calculations[1]["claimed"], "400.00")
        self.assertEqual(
            result.calculations[1]["sources"],
            ["budget:p2:r4:C4", "budget:p2:r4:B4", "budget:p2:r4:D4"],
        )
        self.assertTrue(
            all(
                c.ocr and c.page == 2 and "пикс." in c.location
                for row in rows
                for c in row.cells
            )
        )

    def test_conflict_or_low_confidence_blocks_only_affected_row_and_total(self):
        for change in (
            ("\t1120", "\t1128"),
            ("\t1120", "\t-1120"),
            ("\t91\t1120", "\t57\t1120"),
        ):
            with self.subTest(change=change):
                _, result = run_scan(change=change)
                self.assertEqual(
                    [x["claimed"] for x in result.calculations], ["400.00"]
                )
                self.assertEqual(result.checks["budget_total"], {"manual": 1})

    def test_unexplained_ink(self):
        _, result = run_scan(extra=True)
        self.assertNotIn("1120.00", [x["claimed"] for x in result.calculations])
        self.assertEqual(result.checks["budget_total"], {"manual": 1})

    def test_extra_financial_information_cannot_be_removed(self):
        for rows in (
            ROWS[:-1] + (((24, "НДС"), (510, "175")),),
            (((24, "Валюта"), (230, "USD")),) + ROWS[1:],
            ROWS[:2] + (TITLE,) + ROWS[2:],
            ROWS[:1] + (ROWS[2],) + ROWS[1:],
            ROWS[:-2],
        ):
            with self.subTest(rows=rows):
                self.assertFalse(run_scan(rows)[1].calculations)

    def test_no_retry_with_divergent_layer(self):
        model = Mock()
        self.assertFalse(
            read_columns(
                b"", 1, "1 2 3 4", tsv(ROWS).replace("1\t1\t3", "1\t2\t3"), model, None
            )
        )
        model.assert_not_called()

    def test_border_is_not_an_internal_separator(self):
        def lines(edges):
            gray = [bytes([255]) * 100] * 10
            for edge in edges:
                gray.extend([bytes([edge]) * 100, *([bytes([255]) * 100] * 10)])
            return _rules(gray, (0, 100), 255, True)

        self.assertEqual(len(lines([0, 0, 0, 0, 220])), 5)
        for edges in ([0, 0, 210, 0, 0], [210, 0, 0, 0, 220], [0, 0, 0, 0, 254]):
            self.assertFalse(lines(edges))
