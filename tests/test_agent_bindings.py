"""Trace attribution for synthetic classification, comparison and proof turns."""

import json
import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch

from auditor.agent import run_audit
from auditor.qwen_cycle import Cycle
from tests.test_qwen_checklist import audit, reply
from tests.test_qwen_cycle import (
    classification,
    documents,
    item,
    message,
    proof_reply,
    semantic,
)
from tests.test_qwen_tables import sheet

STRATEGIES = ("reverse", "checklist")


def execute(strategy, docs, *replies):
    model = Mock(model="local", max_steps=len(replies), side_effect=replies)
    return run_audit(docs, model, lambda _: None, Mock(), strategy=strategy)


def events(result, action):
    return [e for e in result["execution"]["trace"] if e["action"] == action]


class BindingTests(unittest.TestCase):
    def test_only_confirmed_context_has_ids_in_checklist(self):
        docs = documents(
            ["Техническое задание", "Проверить датчик.", "Общие положения."],
            ["Датчик проверен."],
        )
        for strategy in STRATEGIES:
            with self.subTest(strategy=strategy):
                result = execute(
                    strategy,
                    docs,
                    classification("Заголовок", "", ""),
                    reply({"t1": {"kind": "task", "obligation": "Заголовок"}}),
                    reply({"t2": {"kind": "context", "obligation": ""}}),
                )
                first, partial, retry = events(result, "classify")
                if strategy == "reverse":
                    self.assertTrue(
                        all("context_sources" not in e for e in (first, partial, retry))
                    )
                    continue
                self.assertEqual(first["context_sources"], [])
                self.assertEqual(partial["status"], "partial")
                self.assertEqual(partial["context_sources"], ["specification:1"])
                self.assertEqual(retry["context_sources"], ["specification:3"])
                for event in (first, partial, retry):
                    self.assertEqual(len(event["context_sources"]), event["context"])
                self.assertEqual(
                    [d["source"] for d in semantic(result)],
                    ["specification:1", "specification:3"],
                )

    def test_raw_proposals_are_ordered_scoped_and_free_of_model_text(self):
        docs = documents(
            ["Проверить насос.", "Закрыть шлюз."], ["Насос проверен.", "Шлюз закрыт."]
        )
        private = "Закрытый текст ответа"
        rows = [
            {
                **item(2, verdict="conflict"),
                "evidence": [
                    "report:2",
                    private,
                    "report:2",
                    {},
                    "report:1",
                    "report:99",
                ],
            },
            {**item(1, 2, 1), "explanation": private},
            item(2, 2, verdict="missing"),
            {**item(2, verdict="manual"), "evidence": private},
            {**item(2, 2), "source": private},
            item(2, 2, verdict=private),
            {"source": "specification:2", "verdict": "context"},
            json.dumps(item(1, 1)),
            None,
        ]
        for strategy in STRATEGIES:
            with self.subTest(strategy=strategy):
                result = execute(
                    strategy, docs, classification("А", "Б"), message(*rows)
                )
                (event,) = events(result, "compare")
                self.assertEqual(event["bindings"], [item(1, 2, 1)])
                self.assertEqual(event["status"], "partial")
                self.assertNotIn(private, json.dumps(result, ensure_ascii=False))
                if strategy == "reverse":
                    self.assertNotIn("raw_bindings", event)
                    continue
                self.assertEqual(
                    event["raw_bindings"],
                    [
                        item(2, 2, 1, verdict="conflict"),
                        item(1, 2, 1),
                        item(2, 2, verdict="missing"),
                        item(2, verdict="manual"),
                        item(2, verdict="context"),
                    ],
                )

    def test_first_rejected_vote_is_not_replaced_by_retry(self):
        docs = documents(["Проверить насос."], ["Насос проверен."])
        result = execute(
            "checklist",
            docs,
            classification("Проверка"),
            message(item(1, 77, verdict="conflict")),
            reply(item(1, 1)),
            proof_reply("supported", 1),
        )
        first, retry = events(result, "compare")
        self.assertEqual(first["raw_bindings"], [item(1, verdict="conflict")])
        self.assertEqual(first["bindings"], [])
        self.assertEqual(retry["raw_bindings"], [item(1, 1)])
        self.assertEqual(retry["bindings"], [item(1, 1)])
        self.assertEqual(semantic(result)[0]["verdict"], "covered")

    def test_proposals_cannot_borrow_a_real_id_from_another_page(self):
        docs = documents(["Испытать насос."], ["Насос испытан."] * 49)
        result = execute(
            "checklist", docs, classification("Испытать"), message(item(1, 49, 1))
        )
        (event,) = events(result, "compare")
        self.assertEqual(event["raw_bindings"], [item(1, 1)])
        self.assertEqual(event["bindings"], [])

    def test_classification_preserves_raw_kind_before_header_override(self):
        docs = documents(
            ["Техническое задание", "Проверить насос."], ["Насос проверен."]
        )
        for strategy in STRATEGIES:
            with self.subTest(strategy=strategy):
                result = execute(
                    strategy,
                    docs,
                    classification("Служебная подсказка"),
                    reply({"t2": {"kind": "task", "obligation": "Проверить"}}),
                    classification(""),
                )
                first, retry, confirm = events(result, "classify")
                self.assertEqual(first["status"], "partial")
                self.assertEqual(
                    first["bindings"],
                    [
                        {"source": "specification:1", "kind": "task"},
                        {"source": "specification:2", "kind": None},
                    ],
                )
                self.assertEqual(
                    retry["bindings"], [{"source": "specification:2", "kind": "task"}]
                )
                self.assertTrue(confirm["confirm"])
                self.assertEqual(
                    confirm["bindings"],
                    [{"source": "specification:1", "kind": "context"}],
                )
                self.assertNotIn(
                    "Служебная подсказка",
                    json.dumps(result["execution"], ensure_ascii=False),
                )

    def test_compare_keeps_per_source_order_and_only_accepted_rows(self):
        docs = documents(
            ["Установить насос.", "Проверить насос.", "Открыть затвор."],
            ["Насос установлен.", "Насос проверен.", "Затвор открыт."],
        )
        for strategy in STRATEGIES:
            for rows, expected in [
                (
                    [item(3, 1, verdict="manual"), item(1, 3, 2), item(2, 4)],
                    [item(1, 3, 2), item(3, 1, verdict="manual")],
                ),
                ([item(1, 1), item(1, 2)], []),
            ]:
                with self.subTest(strategy=strategy, rows=rows):
                    result = execute(
                        strategy, docs, classification("А", "Б", "В"), message(*rows)
                    )
                    (event,) = events(result, "compare")
                    self.assertEqual(event["status"], "partial")
                    self.assertEqual(event["bindings"], expected)
                    self.assertEqual(
                        event["sources"], [row["source"] for row in expected]
                    )

    def test_provisional_comparison_has_binding_but_no_final_decision(self):
        docs = documents(["Испытать насос."], ["Насос испытан."] * 49)
        for strategy in STRATEGIES:
            with self.subTest(strategy=strategy):
                result = execute(
                    strategy,
                    docs,
                    classification("Испытать"),
                    message(item(1, 1)),
                    TimeoutError(),
                )
                (event,) = events(result, "compare")
                self.assertTrue(event["provisional"])
                self.assertEqual(event["bindings"], [item(1, 1)])
                self.assertEqual(semantic(result), [])
                (request,) = events(result, "request")
                self.assertNotIn("bindings", request)

    def test_proof_keeps_report_order_before_local_counterevidence(self):
        docs = documents(
            ["Проверить насос."],
            ["Насос проверен.", "Насос не проверен.", "Контроль окончен."],
        )
        for strategy in STRATEGIES:
            with self.subTest(strategy=strategy):
                result = execute(
                    strategy,
                    docs,
                    classification("Проверить"),
                    message(item(1, 1)),
                    proof_reply("supported", 3, 1),
                )
                (proof,) = events(result, "verify")
                self.assertEqual(proof["proof_evidence"], ["report:1", "report:3"])
                self.assertIn("report:2", proof["evidence"])
                if strategy == "checklist":
                    self.assertEqual(proof["conflict_evidence"], [])
                else:
                    self.assertNotIn("conflict_evidence", proof)

    def test_proof_header_filter_depends_on_actual_inspection_path(self):
        docs = {
            "specification": sheet(
                "specification", ("Работа", "Часы"), ("Проверить весы", "3")
            ),
            "report": sheet("report", ("Часы", "Работа"), ("3", "Весы проверены")),
        }
        for strategy in STRATEGIES:
            for label, gap in [
                ("supported", ""),
                ("supported", "Пробел"),
                ("insufficient", ""),
            ]:
                with self.subTest(strategy=strategy, label=label, gap=gap):
                    result = execute(
                        strategy,
                        docs,
                        classification("", "Проверка"),
                        classification(""),
                        message(item(2, 2)),
                        proof_reply(label, 2, 1, gap=gap),
                    )
                    (proof,) = events(result, "verify")
                    all_ids = (
                        strategy == "checklist" and label == "supported" and not gap
                    )
                    self.assertEqual(
                        proof["proof_evidence"],
                        ["report:1", "report:2"] if all_ids else ["report:2"],
                    )

    def test_checklist_keeps_dispute_separate_and_filters_another_instance(self):
        result, _ = audit(
            "Отремонтировать кресло № 12.",
            [
                "Кресло № 12 отремонтировано.",
                "Кресло № 13 не отремонтировано.",
                "Кресло № 12 не отремонтировано.",
                "Сведений нет.",
            ],
            ids=(1,),
            candidate=item(1, 4, 2, 3, verdict="conflict"),
        )
        (proof,) = events(result, "verify")
        self.assertEqual(proof["proof_evidence"], ["report:1"])
        self.assertEqual(proof["conflict_evidence"], ["report:4", "report:3"])
        self.assertEqual(proof["evidence"], ["report:1", "report:4", "report:3"])
        result, _ = audit()
        proof, plan, checklist = events(result, "verify")
        self.assertEqual(proof["conflict_evidence"], [])
        for event in (plan, checklist):
            self.assertTrue(
                {"bindings", "proof_evidence", "conflict_evidence"}.isdisjoint(event)
            )

    def test_revoked_and_rejected_proofs_have_no_accepted_bindings(self):
        docs = documents(["Проверить насос."], ["Насос проверен."])
        for strategy in STRATEGIES:
            for ref, expected in [(1, "error"), (9, "rejected")]:
                with self.subTest(strategy=strategy, ref=ref):
                    with (
                        patch.object(Cycle, "advance", side_effect=TypeError)
                        if ref == 1
                        else nullcontext()
                    ):
                        result = execute(
                            strategy,
                            docs,
                            classification("Проверить"),
                            message(item(1, 1)),
                            proof_reply("supported", ref),
                        )
                    (proof,) = events(result, "verify")
                    self.assertEqual(proof["status"], expected)
                    self.assertTrue(
                        {
                            "bindings",
                            "proof_evidence",
                            "conflict_evidence",
                            "supported",
                        }.isdisjoint(proof)
                    )
                    self.assertNotIn(
                        "covered", [row["verdict"] for row in semantic(result)]
                    )
