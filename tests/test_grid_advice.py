from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from auditor.grid_advice import Advice
from auditor.grid_native import native_decimal, separator_token
from auditor.grid_recovery import Reading
from tests.test_grid_decimal import _crop


class TestAdvice(TestCase):
    def decision(self, caption="Итого", other=None, headers=None):
        vote = {"roles": ["name", "quantity", "price", "amount"], "footer": "total"}
        return Advice.accept(
            [vote, other or vote],
            headers or ["Наименование", "Количество", "Цена", "Сумма"],
            1,
            4,
            caption,
            ["Монтаж", "Доставка"],
        )

    def test_partial_or_unclear_scope(self):
        self.assertTrue(self.decision().scope)
        for label in [
            "Итого за исключением доставки",
            "Итого по доставке",
            "Предоплата",
            "Итого без сборки",
            "Итого по разделу",
            "Итого за этап 2",
            "Итого за подготовку выставки",
            "Общая стоимость работ по организации конференции",
        ]:
            with self.subTest(label=label):
                self.assertFalse(self.decision(label).scope)
        self.assertFalse(
            self.decision(
                other={
                    "roles": ["name", "quantity", "price", "amount"],
                    "footer": "unknown",
                }
            ).scope
        )

    def test_contradictory_evidence(self):
        self.assertIsNone(
            self.decision(
                other={
                    "roles": ["name", "price", "quantity", "amount"],
                    "footer": "total",
                }
            )
        )
        self.assertIsNone(
            self.decision(headers=["Наименование", "Код", "Цена", "Сумма"])
        )
        self.assertIsNone(
            self.decision(headers=["Наименование", "Минут", "Цена за час", "Сумма"])
        )

    def test_separator_requires_exact_visual_location(self):
        def read(mark):
            return separator_token(
                [("1111", 1, 37, 3, 17, 93), mark], (0, 0, 42, 22), _crop(1), "11.11"
            )

        self.assertEqual(read(("х", 18, 20, 15, 20, 20)), "1111")
        for other in [
            ("х", 20, 22, 15, 20, 20),
            ("х", 18, 20, 15, 20, 80),
            ("х", 38, 41, 15, 20, 20),
            ("7", 18, 20, 15, 20, 10),
            ("=", 18, 20, 15, 20, 10),
        ]:
            self.assertIsNone(read(other))

    def test_all_three_images_must_agree_on_digits(self):
        read = Mock()
        self.enterContext(
            patch.dict(
                "sys.modules",
                {"auditor.ocr_reader": SimpleNamespace(read_symbols=read)},
            )
        )
        pair = (Reading("11,11", 92), Reading("11,11", 93))

        def evaluate(small="1111", native=None):
            return native_decimal(
                pair,
                (_crop(1), _crop(2)),
                small,
                "11,11",
                native or _crop(3),
                pair,
                "model",
            )

        valid = [(ch, 0.6 if ch == "," else 0.99) for ch in "11,11"]
        read.return_value = valid
        self.assertEqual(evaluate(), "11,11")
        self.assertEqual(read.call_count, 3)
        self.assertIsNone(evaluate("1112"))
        self.assertIsNone(evaluate(native=_crop(3, "11 11")))
        for last in [("1", 0.70), ("2", 0.99)]:
            read.side_effect = [valid, valid, [*valid[:-1], last]]
            self.assertIsNone(evaluate())
