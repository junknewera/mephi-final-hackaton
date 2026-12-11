import json
import unittest

from auditor.agent import AuditError, AuditTools, run_audit
from auditor.documents import Document, Fragment, parse_number


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.documents = {
            "application": Document(
                "application",
                "Заявка.docx",
                [
                    Fragment("application:1", "абзац 1", "Настроить сбор инцидентов"),
                ],
            ),
            "specification": Document(
                "specification",
                "ТЗ.docx",
                [
                    Fragment(
                        "specification:1", "абзац 1", "Приложить выгрузку журнала"
                    ),
                ],
            ),
            "budget": Document(
                "budget",
                "Смета.xlsx",
                [
                    Fragment(
                        "budget:1",
                        "лист «Работы», строка 2",
                        "Настройка",
                        cells=[
                            Fragment(
                                "budget:1:B2", "лист «Работы», B2", "12", number="12"
                            ),
                            Fragment(
                                "budget:1:C2",
                                "лист «Работы», C2",
                                "2000",
                                number="2000",
                            ),
                            Fragment(
                                "budget:1:D2",
                                "лист «Работы», D2",
                                "30000",
                                number="30000",
                            ),
                        ],
                    ),
                ],
            ),
            "report": Document(
                "report",
                "Отчёт.pdf",
                [
                    Fragment(
                        "report:1",
                        "стр. 1, абзац 1",
                        "Включена регистрация сбоев",
                        page=1,
                        ocr=True,
                    ),
                ],
                pages=1,
            ),
        }
        self.tools = AuditTools(self.documents)

    def test_exact_decimal(self):
        self.assertEqual(str(parse_number("2\u202f000,10")), "2000.10")
        self.assertEqual(str(parse_number("0,10") + parse_number("0,20")), "0.30")
        with self.assertRaises(ValueError):
            parse_number("NaN")

    def test_read_search_compare_and_recalculate(self):
        for role in self.documents:
            self.tools.call("read_document", {"document": role})
        search = self.tools.call(
            "search_document", {"document": "report", "queries": ["журнала"]}
        )
        self.assertEqual(search["matches"], [])
        self.tools.call(
            "compare",
            {
                "items": [
                    {
                        "source": "application:1",
                        "evidence": ["application:1", "report:1", "report:1"],
                        "verdict": "covered",
                        "explanation": "Обе формулировки описывают регистрацию инцидентов.",
                    },
                    {
                        "source": "specification:1",
                        "evidence": ["specification:1"],
                        "verdict": "missing",
                        "explanation": "Выгрузка не упомянута.",
                        "recommendation": "Приложить выгрузку.",
                        "severity": "medium",
                        "confidence": "high",
                    },
                ]
            },
        )
        self.tools.call(
            "calculate",
            {
                "items": [
                    {
                        "label": "Стоимость настройки",
                        "operation": "product",
                        "operands": [{"ref": "budget:1:B2"}, {"ref": "budget:1:C2"}],
                        "claimed": {"ref": "budget:1:D2"},
                    },
                ]
            },
        )
        result = self.tools.call("finish", {})
        self.assertEqual(result["comparisons"][0]["evidence"], ["report:1"])
        self.assertEqual(result["findings"][0]["sources"], ["specification:1"])
        self.assertEqual(result["coverage"]["calculations"], 1)
        self.assertEqual(result["findings"][0]["scope"]["pages"], 1)
        self.assertEqual(result["findings"][1]["calculation"]["delta"], "6000")
        self.assertEqual(result["findings"][1]["sources"][2], "budget:1:D2")

    def test_finish_requires_coverage(self):
        with self.assertRaisesRegex(ValueError, "чтение"):
            self.tools.call("finish", {})

    def test_decodes_json_only_at_structured_schema_fields(self):
        self.tools.call("read_document", {"document": "budget"})
        repairs = []
        item = {
            "label": "Стоимость",
            "operation": "product",
            "operands": json.dumps([{"ref": "budget:1:B2"}, {"ref": "budget:1:C2"}]),
            "claimed": json.dumps({"ref": "budget:1:D2"}),
        }
        result = self.tools.call("calculate", {"items": json.dumps([item])}, repairs)
        self.assertEqual(result["checks"][0]["delta"], "6000")
        self.assertEqual(len(repairs), 3)
        with self.assertRaisesRegex(ValueError, "arguments.items"):
            self.tools.call("calculate", {"items": "{}"})

    def test_extracts_whole_number_tokens_in_one_fragment(self):
        fragment = self.documents["report"].fragments[0]
        fragment.text = "Часы: 12. Ставка: 2 000. Сумма: 30 000."
        self.tools.call("read_document", {"document": "report"})
        result = self.tools.call(
            "calculate",
            {
                "items": [
                    {
                        "label": "Стоимость по отчёту",
                        "operation": "product",
                        "operands": [
                            {"ref": fragment.id, "literal": "12"},
                            {"ref": fragment.id, "literal": "2000"},
                        ],
                        "claimed": {"ref": fragment.id, "literal": "30 000"},
                    }
                ]
            },
        )
        self.assertEqual(result["checks"][0]["delta"], "6000")
        with self.assertRaises(ValueError):
            self.tools.number({"ref": fragment.id, "literal": "000"})
        with self.assertRaises(ValueError):
            self.tools.number({"ref": fragment.id, "literal": "29999"})
        result = self.tools.call(
            "calculate",
            {
                "items": [
                    {
                        "label": "Сравнение с собой",
                        "operation": "equal",
                        "operands": [{"ref": fragment.id, "literal": "30000"}],
                        "claimed": {"ref": fragment.id, "literal": "30 000"},
                    }
                ]
            },
        )
        self.assertEqual(result["recorded"], 0)
        self.assertIn("разные значения", result["rejected"][0]["error"])

    def test_comparison_rejects_unread_or_invented_source(self):
        result = self.tools.call(
            "compare",
            {
                "items": [
                    {
                        "source": "specification:99",
                        "verdict": "covered",
                        "explanation": "Есть.",
                        "evidence": ["report:1"],
                    },
                ]
            },
        )
        self.assertEqual(result["recorded"], 0)
        self.assertIn("specification:99", result["rejected"][0]["error"])

    def test_batch_keeps_valid_coverage_and_reports_rejected_field(self):
        for role in self.documents:
            self.tools.call("read_document", {"document": role})
        self.tools.call("search_document", {"document": "report", "queries": ["сбоев"]})
        result = self.tools.call(
            "compare",
            {
                "items": [
                    {
                        "source": "application:1",
                        "verdict": "covered",
                        "explanation": "Работа подтверждена.",
                        "evidence": ["report:1"],
                    },
                    {
                        "source": "specification:1",
                        "verdict": "covered",
                        "explanation": "Нет ссылки.",
                        "evidence": ["specification:1"],
                    },
                    {
                        "source": "specification:1",
                        "verdict": "conflict",
                        "explanation": "Нет независимого источника.",
                        "evidence": ["specification:1"],
                    },
                    {
                        "source": "specification:1",
                        "verdict": "duplicate",
                        "explanation": "Нет второй позиции.",
                        "evidence": ["specification:1"],
                    },
                ]
            },
        )
        self.assertEqual(result["recorded"], 1)
        self.assertEqual(
            [item["field"] for item in result["rejected"]], ["evidence"] * 3
        )
        self.assertEqual(result["remaining"], ["budget:1", "specification:1"])
        calc = {
            "label": "Стоимость",
            "operation": "product",
            "operands": [{"ref": "budget:1:B2"}, {"ref": "budget:1:C2"}],
            "claimed": {"ref": "budget:1:D2"},
        }
        result = self.tools.call(
            "calculate",
            {
                "items": [
                    calc,
                    {**calc, "operands": [{"literal": "12"}, {"ref": "budget:1:C2"}]},
                ]
            },
        )
        self.assertEqual(result["checks"][0]["delta"], "6000")
        self.assertEqual(
            result["rejected"][0]["field"], "arguments.items[1].operands[0]"
        )
        self.assertEqual(result["remaining"], ["specification:1"])

    def test_unavailable_model_cannot_return_report(self):
        def offline(_messages):
            raise AuditError("Qwen недоступна")

        with self.assertRaisesRegex(AuditError, "недоступна"):
            run_audit(self.documents, offline, lambda _step: None)

    def test_corrected_calculation_resolves_only_its_rejection(self):
        self.documents["report"].fragments[0].text = "Сумма: 30 000 руб."
        for role in self.documents:
            self.tools.call("read_document", {"document": role})
        self.tools.call("search_document", {"document": "report", "queries": ["сумма"]})
        self.tools.call(
            "compare",
            {
                "items": [
                    {
                        "source": ref,
                        "verdict": "covered",
                        "explanation": "Проверено.",
                        "evidence": ["report:1"],
                    }
                    for ref in ("application:1", "specification:1")
                ]
            },
        )
        product = {
            "label": "Стоимость",
            "operation": "product",
            "operands": [{"ref": "budget:1:B2"}, {"ref": "budget:1:C2"}],
            "claimed": {"ref": "budget:1:D2"},
        }
        equal = {
            "label": "Сверка с отчётом",
            "operation": "equal",
            "operands": [{"ref": "report:1", "literal": "31 000"}],
            "claimed": {"ref": "budget:1:D2"},
        }
        other = {**equal, "label": "Другая строка", "claimed": {"ref": "budget:1:D9"}}
        batch = self.tools.call("calculate", {"items": [product, equal, other]})
        retry = {
            **equal,
            "label": "Уточнённая сверка с отчётом",
            "retry_of": batch["rejected"][0]["retry_id"],
            "operands": [{"ref": "report:1", "literal": "30 000"}],
        }
        result = self.tools.call("calculate", {"items": [retry]})
        self.assertEqual(result["checks"][0]["delta"], "0")
        outcome = self.tools.call("finish", {})
        self.assertEqual(outcome["coverage"]["calculations"], 2)
        self.assertEqual(outcome["coverage"]["manual"], 1)
        self.assertIn("Другая строка", outcome["findings"][-1]["explanation"])

    def test_commutative_calculations_do_not_duplicate_findings(self):
        self.tools.call("read_document", {"document": "budget"})
        operands = [{"ref": "budget:1:B2"}, {"ref": "budget:1:C2"}]
        for operation in ("sum", "product"):
            item = {
                "label": "Стоимость",
                "operation": operation,
                "operands": operands,
                "claimed": {"ref": "budget:1:D2"},
            }
            self.tools.call(
                "calculate",
                {"items": [item, {**item, "operands": operands[::-1]}]},
            )
        self.assertEqual(
            [item["operation"] for item in self.tools.calculations], ["sum", "product"]
        )
        self.assertEqual(len(self.tools.findings), 2)

    def test_finish_reports_rejected_calculation_after_coverage(self):
        batches = iter(
            [
                [("read_document", {"document": role}) for role in self.documents],
                [
                    ("search_document", {"document": "report", "queries": ["сбоев"]}),
                    (
                        "compare",
                        {
                            "items": [
                                {
                                    "source": ref,
                                    "verdict": "covered",
                                    "explanation": "Есть подтверждение.",
                                    "evidence": ["report:1"],
                                }
                                for ref in ("application:1", "specification:1")
                            ]
                        },
                    ),
                ],
                [
                    (
                        "calculate",
                        {
                            "items": [
                                {
                                    "label": "Стоимость",
                                    "operation": "product",
                                    "operands": [
                                        {"ref": "budget:1:B2"},
                                        {"ref": "budget:1:C2"},
                                    ],
                                    "claimed": {"ref": "budget:1:D2"},
                                },
                                {
                                    "label": "Лишний операнд",
                                    "operation": "equal",
                                    "operands": [
                                        {"ref": "budget:1:B2"},
                                        {"ref": "budget:1:C2"},
                                    ],
                                    "claimed": {"ref": "budget:1:D2"},
                                },
                            ]
                        },
                    )
                ],
                [("finish", {})],
            ]
        )

        def native(calls):
            return {
                "tool_calls": [
                    {
                        "id": f"id-{index}",
                        "function": {"name": name, "arguments": json.dumps(args)},
                    }
                    for index, (name, args) in enumerate(calls)
                ]
            }

        def model(_messages):
            return native(next(batches))

        progress = []

        outcome = run_audit(self.documents, model, progress.append)
        self.assertEqual(outcome["execution"]["steps"], 4)
        self.assertEqual(outcome["coverage"]["calculations"], 1)
        self.assertEqual(outcome["findings"][0]["calculation"]["delta"], "6000")
        self.assertEqual(progress[-1]["last_tools"][0]["status"], "partial")
        self.assertEqual(outcome["coverage"]["manual"], 1)
        amount, manual = outcome["findings"]
        self.assertEqual(manual["type"], "manual")
        self.assertEqual(manual["sources"], amount["sources"])


if __name__ == "__main__":
    unittest.main()
