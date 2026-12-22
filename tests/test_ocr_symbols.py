from unittest import TestCase
from unittest.mock import Mock, patch

from auditor.documents import Document
from auditor.grid_recovery import Reading, _number
from auditor.ocr_grid import _confirmed_number, _digits, read_grid
from auditor.rules import Result, check_budget


def _image(symbols, scale=1, paper=255):
    # Синтетические ядра. Порядок и типы символов проверяются без OCR.
    shapes = {
        "1": (3, 17, 5),
        "8": (2, 17, 9),
        ",": (15, 20, 2),
        ".": (16, 17, 1),
        "'": (3, 7, 2),
        "-": (9, 11, 6),
        "_": (16, 17, 6),
        "+": (4, 16, 11),
    }
    width = (4 + sum(shapes[c][2] + 2 for c in symbols)) * scale
    data = bytearray([paper]) * (width * 23 * scale)
    left = 2 * scale
    for symbol in symbols:
        top, bottom, size = shapes[symbol]
        for y in range(top * scale, bottom * scale):
            for x in range(size * scale):
                if symbol != "+" or y // scale in (9, 10) or x // scale in (5, 6):
                    data[y * width + left + x] = 0
        left += (size + 2) * scale
    return b"P5\n%d %d\n255\n" % (width, 23 * scale) + data


class SymbolGeometryTest(TestCase):
    def test_equal_counts_cannot_hide_a_mark_on_either_scale(self):
        readings = [Reading("11111", 98)] * 2
        for wrong in ("11,11", "11.11", "-1111", "+1111"):
            for index in (0, 1):
                with self.subTest(wrong=wrong, index=index):
                    images = [_image("11111"), _image("11111", 2)]
                    images[index] = _image(wrong, index + 1)
                    self.assertFalse(_number(readings, images, "11111"))

    def test_separator_must_be_low_and_at_the_read_position(self):
        for wrong in ("11111", "1,111", "111.1", "11'11", "11-11", "11_11"):
            for scale in (1, 2):
                with self.subTest(wrong=wrong, scale=scale):
                    self.assertFalse(_digits(_image(wrong, scale), "11,11"))

    def test_real_number_shapes_and_grouping(self):
        for text, glyphs in (
            ("1", "1"),
            ("8181", "8181"),
            ("1,8", "1,8"),
            ("81.18", "81.18"),
            ("1 818,1", "1818,1"),
        ):
            with self.subTest(text=text):
                images = [_image(glyphs, 1, 195), _image(glyphs, 2)]
                self.assertTrue(_number([Reading(text, 96)] * 2, images, text))

    def test_confirmation_cannot_override_a_mark(self):
        record = "5\t1\t1\t1\t1\t1\t1\t1\t36\t20\t98\t11111"
        confirm = Mock(return_value=True)
        for wrong in ("-1111", "11,11", "11.11"):
            with self.subTest(wrong=wrong):
                self.assertFalse(
                    _confirmed_number(
                        {(1, 1): _image(wrong)},
                        {(1, 1): record},
                        1,
                        "11111",
                        None,
                        confirm,
                    )
                )
        confirm.assert_not_called()

    def test_integer_confirmation_still_allows_two_touching_digits(self):
        image = bytearray(_image("11111"))
        start = image.index(b"255\n") + 4
        image[start + 10 * 39 + 7 : start + 10 * 39 + 9] = bytes(2)
        record = "5\t1\t1\t1\t1\t1\t1\t1\t36\t20\t98\t11111"
        confirm = Mock(return_value=True)
        self.assertFalse(_digits(bytes(image), "11111"))
        self.assertTrue(
            _confirmed_number(
                {(1, 1): bytes(image)}, {(1, 1): record}, 1, "11111", None, confirm
            )
        )
        confirm.assert_called_once()


class PageLabelTest(TestCase):
    def grid(self, source, *, partial=True, incomplete=False):
        labels = (
            ("Работа", "Количество", "Цена часа", "Сумма"),
            ("Покраска", "60", "100", "6000"),
            ("Монтаж", "2", "" if incomplete else "100", "200"),
            ("Итого", "", "", "6200"),
        )
        cells, local = {}, {}
        for i, row in enumerate(labels, 1):
            for j, text in enumerate(row, 1):
                box = (100 * j, 40 * i, 100 * j + 95, 40 * i + 35)
                cells[i, j] = (box, text.encode())
                for scale in (0, 1):
                    local[scale, (i, j)] = text
        large = {k: (tuple(2 * x for x in box), v) for k, (box, v) in cells.items()}
        layer, tsv = [], []
        for (i, j), text in source.items():
            layer.append(text)
            for n, word in enumerate(text.split()):
                x, y = 100 * j + 2 + n * 20, 40 * i + 2
                tsv.append(
                    f"5\t1\t1\t1\t{len(layer)}\t{n + 1}\t{x}\t{y}\t18\t15\t95\t{word}"
                )
        with (
            patch("auditor.ocr_grid._grid", return_value=large),
            patch("auditor.ocr_grid._single_line", return_value=True),
            patch("auditor.ocr_grid._read_cells", return_value=local),
            patch("auditor.ocr_grid._read_field", side_effect=lambda _, s, **kw: s),
        ):
            return read_grid(
                b"P5\n500 200\n",
                "\n".join(layer),
                "\n".join(tsv),
                1,
                None,
                None,
                lambda: b"P5\n1000 400\n",
                cells=cells,
                partial=partial,
            )

    def audit(self, rows):
        doc = Document("budget", "Сетка", rows, raster_pages={1})
        result = Result({"budget": doc})
        check_budget(result, doc)
        return result

    def test_scoped_total_cannot_be_shortened(self):
        source = {(4, 1): "Итого по разделу"}
        self.assertFalse(self.grid(source, partial=False))
        rows = self.grid(source)
        result = self.audit(rows)
        self.assertEqual(result.checks["budget_total"], {"manual": 1})
        self.assertEqual(result.checks["budget_product"], {"passed": 2})
        self.assertEqual([f["code"] for f in result.findings], ["budget_total"])
        self.assertEqual(rows[-1].cells[0].text, source[4, 1])
        self.assertTrue(all(c.disputed and c.number is None for c in rows[-1].cells))

    def test_conflicting_header_invalidates_every_product(self):
        for column, text in (
            (2, "Количество минут"),
            (2, "Количество часов"),
            (3, "Цена минуты"),
            (4, "Сумма с НДС"),
            (1, "Работа со скидкой"),
        ):
            for partial in (True, False):
                with self.subTest(text=text, partial=partial):
                    self.assertFalse(
                        self.grid(
                            {(1, column): text}, partial=partial, incomplete=partial
                        )
                    )

    def test_body_conflict_is_local_in_partial_mode(self):
        result = self.audit(self.grid({(2, 1): "Скидка"}))
        self.assertEqual(len(result.calculations), 1)
        self.assertEqual(result.calculations[0]["computed"], "200.00")
        self.assertEqual(result.checks["budget_total"], {"manual": 1})

    def test_missing_page_words_do_not_invalidate_reliable_rows(self):
        for source in ({}, {(1, 3): "Цена", (4, 1): "ИТОГО:"}):
            result = self.audit(self.grid(source, incomplete=True))
            self.assertEqual(len(result.calculations), 1)
            self.assertEqual(result.calculations[0]["computed"], "6000.00")

    def test_scope_word_in_blank_cell_cannot_disappear(self):
        self.assertFalse(self.grid({(4, 1): "Итого", (4, 2): "по разделу"}))

    def test_agreeing_labels_keep_the_total(self):
        result = self.audit(self.grid({(1, 3): "ЦЕНА ЧАСА", (4, 1): "Итого:"}))
        self.assertEqual(result.checks["budget_total"]["passed"], 1)

    def test_mixed_script_retry_never_swallows_a_qualifier(self):
        self.assertTrue(self.grid({(1, 4): "Сyмм4"}))
        self.assertFalse(self.grid({(1, 4): "Сyмм4 аванса"}))
