import unittest

from auditor.documents import MAX_PART_TEXT, Document
from auditor.rules import run_rules
from tests.test_rules import budget_row


class RuleInputTests(unittest.TestCase):
    def test_unrepresentable_sum_reference_requires_manual_review(self):
        long_row = "9" * (MAX_PART_TEXT // 2)
        rows = [
            budget_row(1, {"A": "Работа", "B": "Цена", "C": "Количество", "D": "Сумма"}),
            budget_row(2, {"A": "Сборка", "B": 4, "C": 3, "D": 12}),
            budget_row(3, {"A": "Итого", "D": (f"=SUM(D2:D{long_row})", "12")}),
        ]
        result = run_rules({"budget": Document("budget", "Смета.xlsx", rows)})
        checks = result["coverage"]["by_code"]
        self.assertEqual(checks["budget_product"], {"passed": 1})
        self.assertEqual(checks["budget_total"], {"manual": 1})
