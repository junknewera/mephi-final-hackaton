import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from examples.benchmark.evaluate import (
    CODES,
    classify_findings,
    compare_codes,
    read_expected,
    score,
)

EXPECTED = Path(__file__).resolve().parents[1] / "examples/benchmark/expected.json"


class BenchmarkTests(unittest.TestCase):
    def test_false_positive_and_false_negative_use_pack_and_code(self):
        rows = [
            compare_codes({"photo_date"}, set(), set(), set()),
            compare_codes(set(), set(), {"photo_date"}, set()),
            compare_codes({"act_total"}, set(), {"act_total"}, set()),
        ]
        self.assertEqual(rows[1]["fp"], ["photo_date"])
        self.assertEqual(rows[0]["fn"], ["photo_date"])
        self.assertEqual(
            score(rows),
            {"tp": 1, "fp": 1, "fn": 1, "precision": 0.5, "recall": 0.5, "f1": 0.5},
        )

    def test_manual_does_not_count_as_error_and_cannot_mask_a_miss(self):
        errors, manual = classify_findings(
            {
                "execution": {"source": "rules"},
                "findings": [
                    {"type": "manual", "code": "photo_date", "source": "report:1:2"},
                    {
                        "type": "manual",
                        "code": "payment_total",
                        "source": "payment:1:3",
                    },
                    {"type": "amount", "code": "act_total"},
                    {"type": "amount", "code": "act_total"},
                ],
            }
        )
        row = compare_codes(
            {"photo_date", "act_total"}, {"payment_total"}, errors, manual
        )
        self.assertEqual(row["tp"], ["act_total"])
        self.assertEqual(row["fn"], ["photo_date"])
        self.assertEqual(row["manual_extra"], ["photo_date"])
        self.assertEqual(row["manual_missing"], [])

    def test_source_and_machine_code_are_required(self):
        for result in (
            {"execution": {"source": "reference"}, "findings": []},
            {"execution": {"source": "rules"}, "findings": [{"type": "amount"}]},
        ):
            with self.subTest(result=result), self.assertRaises(ValueError):
                classify_findings(result)

    def test_unknown_type_cannot_count_as_confirmed_error(self):
        result = {
            "execution": {"source": "rules"},
            "findings": [
                {"type": "typo", "code": "photo_date"},
                {"type": "typo", "code": "budget_product"},
            ],
        }
        with self.assertRaisesRegex(ValueError, "type.*typo"):
            classify_findings(result)

    def test_unknown_codes_and_incompatible_types_are_rejected(self):
        for finding, field in (
            ({"type": "amount", "code": "budget_sum"}, "code"),
            ({"type": "manual", "code": "photo_data"}, "code"),
            ({"type": "conflict", "code": "budget_product"}, "type"),
        ):
            result = {"execution": {"source": "rules"}, "findings": [finding]}
            with (
                self.subTest(finding=finding),
                self.assertRaisesRegex(ValueError, field),
            ):
                classify_findings(result)

    def test_all_confirmed_types_and_manual_are_recognized(self):
        errors, manual = classify_findings(
            {
                "execution": {"source": "rules"},
                "findings": [
                    {"type": "amount", "code": "budget_product"},
                    {"type": "conflict", "code": "photo_date"},
                    {"type": "missing", "code": "missing_act"},
                    {"type": "manual", "code": "missing_invoice"},
                ],
            }
        )
        self.assertEqual(errors, {"budget_product", "photo_date", "missing_act"})
        self.assertEqual(manual, {"missing_invoice"})

    def test_reference_covers_all_error_codes_and_rejects_bad_labels(self):
        truth = read_expected(EXPECTED)
        self.assertEqual(len(truth), 14)
        self.assertEqual(
            {code for pack in truth.values() for code in pack["errors"]}, CODES
        )
        with TemporaryDirectory() as workdir:
            path = Path(workdir) / "expected.json"
            for codes, manual in (
                (["photo_data"], []),
                (["photo_date", "photo_date"], []),
                (["photo_date"], ["photo_date"]),
            ):
                with self.subTest(codes=codes, manual=manual):
                    path.write_text(
                        json.dumps(
                            {
                                "01": {
                                    "description": "Проверка",
                                    "errors": codes,
                                    "manual": manual,
                                }
                            }
                        ),
                        encoding="utf-8",
                    )
                    with self.assertRaises(ValueError):
                        read_expected(path)
            path.write_text('{"01": {}, "01": {}}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "повтор"):
                read_expected(path)

    def test_perfect_and_empty_denominators(self):
        self.assertEqual(
            score([compare_codes({"photo_date"}, set(), {"photo_date"}, set())])["f1"],
            1,
        )
        self.assertIsNone(
            score([compare_codes(set(), set(), set(), set())])["precision"]
        )

    def test_findings_outside_original_labels_are_not_filtered(self):
        actual, manual = classify_findings(
            {
                "execution": {"source": "rules"},
                "findings": [
                    {"code": "task_missing", "type": "missing"},
                    {"code": "budget_report_total", "type": "amount"},
                    {"code": "task_hours", "type": "manual"},
                ],
            }
        )
        row = compare_codes(set(), set(), actual, manual)
        self.assertEqual(row["fp"], ["budget_report_total", "task_missing"])
        self.assertEqual(row["manual_extra"], ["task_hours"])


if __name__ == "__main__":
    unittest.main()
