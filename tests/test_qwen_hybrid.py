import json
import unittest
from unittest.mock import patch

from auditor.agent import (
    TOOLS,
    AuditInterrupted,
    Qwen,
    SemanticAuditTools,
    qwen_endpoint,
    run_audit,
)
from auditor.documents import Document, Fragment
from auditor.rules import run_rules


def calls(*items):
    return {
        "tool_calls": [
            {
                "id": str(index),
                "function": {"name": name, "arguments": json.dumps(args)},
            }
            for index, (name, args) in enumerate(items)
        ]
    }


def documents(
    requirement="Приложить паспорт калибровки датчика.", report="Сумма: 15000 руб."
):
    return {
        "specification": Document(
            "specification",
            "spec.docx",
            [
                Fragment("specification:1", "Абзац 1", requirement),
            ],
        ),
        "report": Document(
            "report",
            "report.pdf",
            [
                Fragment("report:1:1", "Страница 1", report, page=1),
            ],
            pages=1,
        ),
    }


def compare(verdict, source_quote, quote=None):
    item = {
        "source": "specification:1",
        "source_quote": source_quote,
        "verdict": verdict,
        "explanation": "Проверка требования.",
        "evidence": [],
    }
    if quote:
        item.update(evidence=["report:1:1"], evidence_quote=quote)
    return "compare", {"items": [item]}


def xlsx_documents():
    docs = documents("Проверить уплотнение.")
    docs["application"] = Document(
        "application",
        "request.docx",
        [Fragment("application:1", "Абзац 1", "Общие положения:")],
    )
    for role in ("budget", "report"):
        price = Fragment(f"{role}:1:B1", "B1", "150", number="150")
        total = Fragment(f"{role}:2:B2", "B2", "=B1", formula="=B1")
        rows = [
            Fragment(f"{role}:1", "Строка 1", "Стоимость 150", cells=[price]),
            Fragment(f"{role}:2", "Строка 2", "Итого =B1", cells=[total]),
        ]
        docs[role] = Document(role, f"{role}.xlsx", rows)
    return docs


class HybridTests(unittest.TestCase):
    def test_numeric_report_rows_do_not_block_semantic_completion(self):
        docs = xlsx_documents()
        baseline = run_rules(docs)["coverage"]
        items = [
            {"source": "application:1", "verdict": "context"},
            {"source": "specification:1", "verdict": "manual"},
        ]
        result = self.run_script(docs, ("compare", {"items": items}), ("finish", {}))
        coverage = result["coverage"]
        self.assertEqual(
            coverage["semantic"],
            {
                "required": 2,
                "processed": 2,
                "reviewed": 1,
                "manual": 1,
                "unreviewed": [],
            },
        )
        self.assertEqual(result["execution"]["status"], "complete")
        for key in ("required", "reviewed", "unreviewed"):
            self.assertEqual(coverage[key], baseline[key])

    def test_xlsx_report_is_evidence_only_and_still_requires_read_and_search(self):
        docs = xlsx_documents()
        tools = SemanticAuditTools(docs, run_rules(docs))
        for role in ("application", "specification", "budget"):
            tools.call("read_document", {"document": role})
        search = {"document": "report", "queries": ["итого"]}
        with self.assertRaisesRegex(ValueError, "прочитай"):
            tools.call("search_document", search)
        tools.call("read_document", {"document": "report"})
        with self.assertRaisesRegex(ValueError, "поиск"):
            tools.call("finish", {})
        tools.call("search_document", search)
        result = tools.call(
            "compare",
            {
                "items": [
                    {"source": "report:1", "verdict": "manual"},
                    {"source": "report:2", "verdict": "manual"},
                    {
                        "source": "specification:1",
                        "verdict": "missing",
                        "evidence": ["report:1"],
                    },
                ]
            },
        )
        self.assertEqual(
            [item["field"] for item in result["rejected"]], ["source", "source"]
        )
        self.assertEqual(result["recorded"], 1)
        self.assertEqual(result["remaining"], ["application:1"])
        with self.assertRaisesRegex(ValueError, "application:1"):
            tools.call("finish", {})

    def test_compare_accepts_omitted_evidence_and_rejects_bad_items_individually(self):
        requirement = "Приложить паспорт калибровки датчика."
        docs = documents(requirement)
        docs["specification"].fragments.extend(
            Fragment(f"specification:{index}", f"Абзац {index}", requirement)
            for index in range(2, 8)
        )
        tools = SemanticAuditTools(docs, run_rules(docs))
        for role in docs:
            tools.call("read_document", {"document": role})
        tools.call("search_document", {"document": "report", "queries": ["паспорт"]})

        valid = [
            {
                "source": f"specification:{index}",
                "verdict": verdict,
                "source_quote": requirement,
            }
            for index, verdict in enumerate(("manual", "context", "missing") * 2, 1)
        ]
        pending = {**valid[-1], "source": "specification:7"}
        invalid = [
            {**pending, "evidence": "report:1:1"},
            {**pending, "verdict": "covered"},
            {**pending, "evidence": ["report:99:1"]},
            {**pending, "source": "budget:2"},
        ]
        result = tools.call("compare", {"items": [*valid, *invalid]})
        self.assertEqual(result["recorded"], 6)
        self.assertEqual([item["index"] for item in result["rejected"]], [6, 7, 8, 9])
        self.assertEqual(
            [item["field"] for item in result["rejected"]],
            ["arguments.items[6].evidence", "evidence", "evidence", "source"],
        )
        self.assertEqual(result["remaining"], ["specification:7"])
        self.assertEqual(result["read_report_ids"], ["report:1:1"])
        self.assertIn("массив строк", result["expected"]["evidence"].casefold())
        self.assertEqual(tools.call("compare", {"items": [pending]})["remaining"], [])
        tools.call("finish", {})

    def test_explicit_invalid_evidence_is_not_treated_as_omitted(self):
        docs = documents()
        tools = SemanticAuditTools(docs, run_rules(docs))
        tools.call("read_document", {"document": "specification"})
        item = {"source": "specification:1", "verdict": "manual"}
        result = tools.call(
            "compare",
            {
                "items": [
                    {**item, "evidence": None},
                    {**item, "evidence": ""},
                    {**item, "evidence": ["report:1:1"]},
                    {**item, "evidence": [], "verdict": "covered"},
                    {"verdict": "manual"},
                ]
            },
        )
        self.assertEqual(result["recorded"], 0)
        self.assertEqual(result["remaining"], ["specification:1"])
        self.assertEqual(result["read_report_ids"], [])
        self.assertEqual([item["index"] for item in result["rejected"]], list(range(5)))

    def run_script(self, docs, *actions):
        batches = iter(
            [
                calls(*(("read_document", {"document": role}) for role in docs)),
                calls(
                    ("search_document", {"document": "report", "queries": ["журнал"]}),
                    *actions,
                ),
            ]
        )
        return run_audit(docs, lambda _: next(batches), lambda _: None)

    def test_irrelevant_quote_cannot_confirm_attachment(self):
        docs = documents()
        requirement = docs["specification"].fragments[0].text
        outcome = self.run_script(
            docs,
            compare("covered", requirement, "Сумма: 15000 руб."),
            ("finish", {}),
        )
        self.assertFalse(
            any(item["verdict"] == "covered" for item in outcome["comparisons"])
        )
        self.assertTrue(any(item["type"] == "manual" for item in outcome["findings"]))

    def test_completion_must_belong_to_the_requested_action(self):
        examples = (
            (
                "Демонтаж стенда",
                "Выполнен монтаж стенда. Демонтаж стенда отложен.",
                "manual",
            ),
            ("Схема вентиляции", "Схема вентиляции готовится.", "manual"),
            (
                "Демонтаж стенда",
                "Демонтаж стенда выполнен. Монтаж стенда отложен.",
                "covered",
            ),
            ("Схема вентиляции", "Схема вентиляции готова.", "covered"),
            (
                "Схема вентиляции",
                "Схема вентиляции подготовлена без замечаний.",
                "manual",
            ),
        )
        for requirement, report, verdict in examples:
            with self.subTest(report=report):
                outcome = self.run_script(
                    documents(requirement, report),
                    compare("covered", requirement, report),
                    ("finish", {}),
                )
                (decision,) = [
                    item for item in outcome["comparisons"] if "code" not in item
                ]
                self.assertEqual(decision["verdict"], verdict)

    def test_completion_cannot_substitute_a_material_part_of_requirement(self):
        examples = (
            ("Заменить фильтр", "Заменитель фильтра готов."),
            (
                "Монтаж системы контроля доступа",
                "Демонтаж системы контроля доступа выполнен.",
            ),
            (
                "Проверка давления в основном контуре системы охлаждения.",
                "Проверка давления в резервном контуре системы охлаждения выполнена.",
            ),
            (
                "Задать температуру 18 градусов в северном помещении.",
                "Температура 18 градусов задана в северном помещении на 10 минут.",
            ),
            (
                "Испытать основной насос системы подачи воды при давлении 5 бар.",
                "Испытан основной насос системы подачи воды при давлении −5 бар.",
            ),
            (
                "Монтаж системы контроля доступа",
                "Монтаж системы контроля доступа выполнен. Нет, отложен.",
            ),
        )
        for requirement, proof in examples:
            with self.subTest(proof=proof):
                outcome = self.run_script(
                    documents(requirement, proof),
                    compare("covered", requirement, proof),
                    ("finish", {}),
                )
                (decision,) = [
                    item for item in outcome["comparisons"] if "code" not in item
                ]
                self.assertEqual(decision["verdict"], "manual")

    def test_model_missing_is_only_a_scoped_manual_review(self):
        for requirement, proof in (
            (
                "Предоставить доступ к системе.",
                "Пользователю выданы права входа в систему.",
            ),
            (
                "Передать исходные материалы.",
                "Получателю направлен комплект файлов проекта.",
            ),
        ):
            with self.subTest(requirement=requirement):
                outcome = self.run_script(
                    documents(requirement, proof),
                    compare("missing", requirement, proof),
                    ("finish", {}),
                )
                self.assertFalse(
                    any(item["type"] == "missing" for item in outcome["findings"])
                )
                (finding,) = [
                    item
                    for item in outcome["findings"]
                    if item["code"] == "semantic_requirement"
                ]
                self.assertEqual(finding["type"], "manual")
                self.assertEqual(finding["sources"], ["specification:1", "report:1:1"])
                self.assertEqual(
                    finding["scope"], {"document": "report", "pages": 1, "fragments": 1}
                )
                self.assertEqual(outcome["coverage"]["semantic"]["reviewed"], 0)
                self.assertEqual(outcome["coverage"]["semantic"]["processed"], 1)

    def test_incomplete_source_quotes_are_grouped_separately(self):
        requirement = "Подготовить схему вентиляции."
        docs = documents(requirement)
        docs["specification"].fragments.extend(
            Fragment(f"specification:{index}", f"Абзац {index}", requirement)
            for index in (2, 3)
        )
        entries = [
            {
                "source": f"specification:{index}",
                "verdict": "covered",
                "source_quote": quote,
                "evidence": ["report:1:1"],
            }
            for index, quote in enumerate(("Подготовить", "Вентиляция", requirement), 1)
        ]
        outcome = self.run_script(docs, ("compare", {"items": entries}), ("finish", {}))
        warnings = [
            item for item in outcome["findings"] if item["code"].startswith("semantic_")
        ]
        self.assertEqual(
            {item["code"]: item["sources"] for item in warnings},
            {
                "semantic_source_quote": ["specification:1", "specification:2"],
                "semantic_requirement": ["specification:3"],
            },
        )
        self.assertIn(
            "2",
            next(
                item["explanation"]
                for item in warnings
                if item["code"] == "semantic_source_quote"
            ),
        )
        self.assertEqual(
            sum(
                item["verdict"] == "manual"
                for item in outcome["comparisons"]
                if "code" not in item
            ),
            3,
        )
        self.assertEqual(outcome["coverage"]["semantic"]["manual"], 3)

    def test_bad_document_roles_do_not_lose_rules_report(self):
        schemas = {
            tool["function"]["name"]: tool["function"]["parameters"] for tool in TOOLS
        }
        self.assertNotIn(
            "act", schemas["read_document"]["properties"]["document"]["enum"]
        )
        self.assertEqual(
            schemas["search_document"]["properties"]["document"]["enum"], ["report"]
        )
        docs = documents()
        progress = []
        outcome = run_audit(
            docs,
            lambda _: calls(
                ("read_document", {"document": "act"}),
                ("read_document", {"document": "application"}),
                ("search_document", {"document": "act", "queries": ["а"]}),
                ("search_document", {"document": "budget", "queries": ["а"]}),
            ),
            progress.append,
        )
        self.assertEqual(outcome["execution"]["status"], "partial")
        self.assertEqual(outcome["findings"], run_rules(docs)["findings"])
        self.assertEqual(
            [tool["status"] for tool in progress[-1]["last_tools"]], ["rejected"] * 4
        )

    def test_footer_cannot_confirm_primary_document(self):
        requirement = "Приложить акт."
        docs = documents(requirement, "Лист 1")
        outcome = self.run_script(
            docs, compare("covered", requirement, "Лист 1"), ("finish", {})
        )
        self.assertFalse(
            any(item["verdict"] == "covered" for item in outcome["comparisons"])
        )
        self.assertTrue(any(item["type"] == "missing" for item in outcome["findings"]))

    def test_matching_quote_clears_previous_unsubstantiated_decision(self):
        requirement = "Подготовить схему вентиляции."
        proof = "Схема вентиляции подготовлена."
        docs = documents(requirement, proof)
        outcome = self.run_script(
            docs,
            compare("covered", requirement, "Фрагмент придуман."),
            compare("covered", requirement, proof),
            ("finish", {}),
        )
        (decision,) = [item for item in outcome["comparisons"] if "code" not in item]
        self.assertEqual(decision["verdict"], "covered")
        self.assertEqual(decision["evidence"], ["report:1:1"])
        self.assertEqual(decision["evidence_quote"], proof)
        self.assertFalse(
            any(item["code"] == "semantic_requirement" for item in outcome["findings"])
        )

    def test_annotation_substring_cannot_hide_denial_or_other_requirement(self):
        for requirement, report, quote in (
            (
                "Подготовить схему вентиляции.",
                "Схема вентиляции подготовлена не была.",
                "Схема вентиляции подготовлена",
            ),
            (
                "Подготовить схему вентиляции и ведомость дефектов.",
                "Схема вентиляции подготовлена.",
                "Схема вентиляции подготовлена.",
            ),
        ):
            with self.subTest(requirement=requirement):
                outcome = self.run_script(
                    documents(requirement, report),
                    compare("covered", requirement, quote),
                    ("finish", {}),
                )
                self.assertTrue(
                    any(
                        item["code"] == "semantic_requirement"
                        and item["type"] == "manual"
                        for item in outcome["findings"]
                    )
                )

    def test_absence_uses_readable_report_and_is_not_reported_twice(self):
        requirement = "Приложить выгрузку журнала событий."
        docs = documents(requirement, "Сумма: 15000 руб.")
        outcome = self.run_script(docs, compare("missing", requirement), ("finish", {}))
        missing = [
            finding for finding in outcome["findings"] if finding["type"] == "missing"
        ]
        self.assertEqual(
            [(item["code"], item["sources"]) for item in missing],
            [("task_attachment", ["specification:1", "report:1:1"])],
        )

    def test_number_conflict_survives_timeout_and_model_context(self):
        requirement = "Указать номер заявки ST-042."
        proof = "Номер заявки: ST-043."
        docs = documents(requirement, proof)
        docs["application"] = Document(
            "application",
            "request.docx",
            [
                Fragment("application:1", "Абзац 1", "Заявка № ST-042."),
            ],
        )
        batches = iter(
            [
                calls(*(("read_document", {"document": role}) for role in docs)),
                calls(
                    ("search_document", {"document": "report", "queries": ["ST-043"]}),
                    compare("context", requirement, proof),
                ),
            ]
        )

        def interrupted(_messages):
            batch = next(batches, None)
            if batch:
                return batch
            raise AuditInterrupted("Время ожидания истекло.")

        outcome = run_audit(docs, interrupted, lambda _: None)
        self.assertEqual(outcome["execution"]["status"], "partial")
        self.assertEqual(outcome["findings"], run_rules(docs)["findings"])
        conflict = next(
            item for item in outcome["findings"] if item["code"] == "application_ref"
        )
        self.assertEqual(conflict["type"], "conflict")
        self.assertEqual(set(conflict["sources"]), {"application:1", "report:1:1"})
        self.assertEqual(
            outcome["coverage"]["semantic"]["unreviewed"], ["application:1"]
        )

    def test_endpoint_only_accepts_local_addresses(self):
        for url in (
            "http://192.168.31.237:8080/v1",
            "http://localhost:80/v1",
            "http://[::1]:90/v1",
        ):
            self.assertIsNotNone(qwen_endpoint(url))
        for url in (
            "https://8.8.8.8/v1",
            "https://public.test/v1",
            "http://u@127.0.0.1/v1",
        ):
            self.assertIsNone(qwen_endpoint(url))
            with self.assertRaises(ValueError):
                Qwen(url)

    def test_repeated_bad_calls_stop_and_keep_rule_findings(self):
        docs = documents()
        finding = {
            "type": "conflict",
            "code": "photo_date",
            "sources": ["specification:1"],
        }
        baseline = {
            "coverage": {},
            "execution": {},
            "findings": [finding],
            "comparisons": [],
            "calculations": [],
        }
        with patch("auditor.rules.run_rules", return_value=baseline):
            outcome = run_audit(
                docs, lambda _: calls(("calculate", {})), lambda _: None
            )
        self.assertEqual(outcome["execution"]["status"], "partial")
        self.assertLess(outcome["execution"]["tool_calls"], 10)
        self.assertIn(finding, outcome["findings"])

    def test_coverage_finishes_without_retry_after_redundant_rejection(self):
        requirement = "Подготовить схему вентиляции."
        proof = "Схема вентиляции подготовлена."
        docs = documents(requirement, proof)
        rejected = ("compare", {"items": [{"source": "budget:999"}]})
        batches = iter(
            [
                calls(*(("read_document", {"document": role}) for role in docs)),
                calls(
                    ("search_document", {"document": "report", "queries": ["схема"]}),
                    compare("covered", requirement, proof),
                    rejected,
                ),
            ]
        )
        outcome = run_audit(
            docs, lambda _: next(batches, calls(rejected)), lambda _: None
        )
        self.assertEqual(outcome["execution"]["status"], "complete")
        self.assertEqual(outcome["execution"]["steps"], 2)
        self.assertEqual(outcome["coverage"]["semantic"]["unreviewed"], [])
        self.assertTrue(
            any(item["verdict"] == "covered" for item in outcome["comparisons"])
        )

    def test_zero_remaining_with_unread_fragments_is_partial(self):
        requirement = "Подготовить схему вентиляции."
        docs = documents(requirement, "Схема вентиляции подготовлена.")
        docs["budget"] = Document(
            "budget",
            "budget.xlsx",
            [Fragment("budget:1", "Строка 1", "Служебное примечание")],
        )
        batches = iter(
            [
                calls(
                    ("read_document", {"document": "specification"}),
                    ("read_document", {"document": "report"}),
                ),
                calls(
                    ("search_document", {"document": "report", "queries": ["схема"]}),
                    compare("manual", requirement),
                ),
            ]
        )
        outcome = run_audit(
            docs, lambda _: next(batches, calls(("finish", {}))), lambda _: None
        )
        self.assertEqual(outcome["coverage"]["semantic"]["unreviewed"], [])
        self.assertEqual(outcome["execution"]["status"], "partial")

    def test_structural_heading_is_context_but_work_is_not(self):
        for heading, verdict in (
            ("Общие положения:", "context"),
            ("Подготовить схему вентиляции:", "manual"),
        ):
            with self.subTest(heading=heading):
                outcome = self.run_script(
                    documents(heading), compare("context", heading), ("finish", {})
                )
                (decision,) = [
                    item for item in outcome["comparisons"] if "code" not in item
                ]
                self.assertEqual(decision["verdict"], verdict)

    def test_unverified_context_is_grouped_without_losing_sources(self):
        requirement = "Проверить уплотнение."
        docs = documents(requirement)
        docs["specification"].fragments.append(
            Fragment("specification:2", "Абзац 2", "Провести осмотр.")
        )
        first = compare("context", requirement)[1]["items"][0]
        second = {
            **first,
            "source": "specification:2",
            "source_quote": "Провести осмотр.",
        }
        outcome = self.run_script(
            docs, ("compare", {"items": [first, second]}), ("finish", {})
        )
        self.assertEqual(outcome["execution"]["status"], "complete")
        items = [
            item for item in outcome["findings"] if item["code"] == "semantic_context"
        ]
        self.assertEqual(
            [item["sources"] for item in items],
            [["specification:1", "specification:2"]],
        )
        self.assertEqual(
            [
                item["source"]
                for item in outcome["comparisons"]
                if item.get("context_review")
            ],
            ["specification:1", "specification:2"],
        )
