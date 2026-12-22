import unittest
from unittest.mock import patch

from auditor.grid_semantics import corroborate


class SemanticConstraintTest(unittest.TestCase):
    @patch.dict("os.environ", {"AUDIT_GRID_ENCODER": "test"})
    @patch("auditor.grid_semantics._prefers", return_value=True)
    def test_numeric_disagreement_and_modifier_veto(self, ranker):
        for quantity, rate in [
            ("Часы", "Ставка за минуту, руб."),
            ("Количество", "Цена за 100 единиц"),
            ("Объём, м", "Руб./кг"),
            ("Количество", "Ставка со скидкой"),
            ("Код", "Цена"),
            ("Сумма", "Цена"),
            ("Часы", "Цена за смену"),
        ]:
            with self.subTest(quantity=quantity, rate=rate):
                self.assertIsNone(
                    corroborate(["Наименование", quantity, "Сумма", rate], 0, 2)
                )
        ranker.assert_not_called()

    @patch.dict("os.environ", {"AUDIT_GRID_ENCODER": "test"})
    @patch("auditor.grid_semantics._prefers")
    def test_common_unit_still_requires_a_semantic_vote(self, ranker):
        labels = ["Число вызовов", "Стоимость", "За вызов, руб.", "Услуга"]
        ranker.return_value = False
        self.assertIsNone(corroborate(labels, 3, 1))
        ranker.return_value = True
        self.assertEqual(
            corroborate(labels, 3, 1), ("quantity", "amount", "price", "name")
        )
        ranker.assert_called_with("test", labels[0], labels[2])

    @patch.dict("os.environ", {"AUDIT_GRID_ENCODER": ""})
    def test_optional_path(self):
        self.assertIsNone(
            corroborate(["Работа", "Количество", "Тариф", "Стоимость"], 0, 3)
        )
