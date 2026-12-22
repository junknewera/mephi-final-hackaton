from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from auditor.grid_decimal import confirm_decimal
from auditor.grid_recovery import Reading


def _crop(scale, glyphs="11,11"):
    width, height = (8 * len(glyphs) + 2) * scale, 22 * scale
    data = bytearray([255]) * (width * height)
    # Верх, низ и ширина тёмного ядра. Контуры проверяет настоящий _digits.
    boxes = {
        "1": (3, 17, 4),
        ",": (15, 20, 2),
        "'": (3, 8, 2),
        "-": (10, 12, 5),
        "_": (16, 17, 5),
        ".": (16, 17, 1),
        " ": (0, 0, 0),
    }
    for i, glyph in enumerate(glyphs):
        top, bottom, size = boxes[glyph]
        for y in range(top * scale, bottom * scale):
            start = y * width + (8 * i + 2) * scale
            data[start : start + size * scale] = bytes(size * scale)
    return b"P5\n%d %d\n255\n" % (width, height) + data


class TestDecimal(TestCase):
    def setUp(self):
        self.pair = (Reading("11,11", 91), Reading("11,11", 93))
        self.crops = (_crop(1), _crop(2))
        self.read = Mock(return_value=("11,11", 0.99))
        reader = SimpleNamespace(read_number=self.read)
        self.enterContext(patch.dict("sys.modules", {"auditor.ocr_reader": reader}))

    def test_only_missing_comma_with_optional_detached_token(self):
        for observed in ("1111", "1111 ,"):
            self.read.reset_mock()
            self.assertEqual(
                confirm_decimal(self.pair, self.crops, observed, "model"), "11,11"
            )
            self.assertEqual(
                self.read.call_args_list, [call("model", crop) for crop in self.crops]
            )

    def test_preserves_original_grouping(self):
        pair = (Reading("1111,1", 89), Reading("1 111,1", 96))
        crops = (_crop(1, "1111,1"), _crop(2, "1111,1"))
        self.read.return_value = ("1111.1", 0.97)
        self.assertEqual(confirm_decimal(pair, crops, "1 1111", "model"), "1 111,1")

    def test_rejects_other_page_readings(self):
        for observed in (
            "", "11,11", "11.11", "1,111", "1112", "111", "11111", "1111,",
            "1111 , ,", "1111 .", "11 11", "-1111", "1111 ₽", "1I11",
        ):
            with self.subTest(observed=observed):
                self.assertIsNone(confirm_decimal(self.pair, self.crops, observed, "m"))
        self.read.assert_not_called()

    def test_both_cell_readings_must_be_confident_and_use_a_comma(self):
        for bad in (
            Reading("11.11", 99), Reading("1111", 99), Reading("11,12", 99),
            Reading("1,111", 99), Reading("-11,11", 99), Reading("11,11", 79),
            Reading("11,11", 101), Reading("11,11", float("nan")),
        ):
            with self.subTest(bad=bad):
                pair = (self.pair[0], bad)
                self.assertIsNone(confirm_decimal(pair, self.crops, "1111", "m"))
        self.read.assert_not_called()

    def test_each_crop_needs_a_low_mark_at_the_right_position(self):
        for glyphs in ("11 11", "11111", "1,111", "11'11", "11-11", "11_11", "11,11,"):
            for i in (0, 1):
                with self.subTest(glyphs=glyphs, i=i):
                    crops = list(self.crops)
                    crops[i] = _crop(i + 1, glyphs)
                    self.assertIsNone(confirm_decimal(self.pair, crops, "1111", "m"))
        for bad in (_crop(1, "11.11"), b"", self.crops[0][:-1]):
            crops = (bad, self.crops[1])
            self.assertIsNone(confirm_decimal(self.pair, crops, "1111", "m"))
        self.read.assert_not_called()

    def test_independent_ocr_must_confirm_both(self):
        good = ("11,11", 0.99)
        for bad in (
            ("1111", 0.99), ("11,12", 0.99), ("11,11", 0.94),
            ("11,11", 1.1), ("11,11", float("nan")), OSError("model missing"),
        ):
            with self.subTest(bad=bad):
                self.read.side_effect = [good, bad]
                self.assertIsNone(confirm_decimal(self.pair, self.crops, "1111", "m"))

    def test_missing_inputs(self):
        self.assertIsNone(confirm_decimal(self.pair, self.crops, "1111", None))
        self.assertIsNone(confirm_decimal(self.pair[:1], self.crops, "1111", "m"))
        self.assertIsNone(confirm_decimal(self.pair, self.crops[:1], "1111", "m"))
        self.read.assert_not_called()
