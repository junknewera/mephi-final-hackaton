import json
import unittest
from unittest.mock import Mock, patch

from auditor.agent import SemanticAuditTools, run_audit
from auditor.qwen_cycle import MAX_REFS
from auditor.qwen_reader import ReportReader
from auditor.rules import Result
from tests.test_qwen_cycle import (
    classification,
    documents,
    item,
    message,
    proof_reply,
    semantic,
)


def manual_sources(result):
    return [
        f["sources"] for f in result["findings"] if f["code"] == "semantic_requirement"
    ]


class RuleSourcesTests(unittest.TestCase):
    def test_split_conflict_is_visible_only_in_the_final_finding(self):
        source = "Задание № 43. Выдать доступ к каталогу только для чтения."
        report = [
            "Задание № 43. Выдан доступ к каталогу только для чтения.",
            "Выдано право",
            "на редактирование.",
        ]
        docs = documents([source], report)
        pack = ReportReader.pack

        def selected_only(reader, sources, queries, required, verify, fits):
            return pack(
                reader, sources, [] if verify else queries, required, verify, fits
            )

        for strategy in ("reverse", "checklist"):
            with (
                self.subTest(strategy=strategy),
                patch.object(ReportReader, "pack", selected_only),
            ):
                replies = [
                    classification(source),
                    message(item(1, 1)),
                    proof_reply("supported", 1),
                ]
                model = Mock(model="stub", max_steps=len(replies), side_effect=replies)
                result = run_audit(docs, model, lambda _: None, strategy=strategy)
                self.assertEqual(result["execution"]["status"], "complete")
                request = json.loads(model.call_args.args[0][-1]["content"])
                self.assertEqual(request["report"], {"r1": report[0]})
                (decision,) = semantic(result)
                self.assertEqual(decision["verdict"], "manual")
                self.assertEqual(decision["evidence"], ["report:1"])
                self.assertEqual(decision["evidence_quotes"], report[:1])
                self.assertEqual(
                    manual_sources(result),
                    [["specification:1", "report:1", "report:2", "report:3"]],
                )

    def test_invalid_vote_cannot_borrow_its_first_link_from_rules(self):
        source = "Проверить насос."
        docs = documents([source], ["Насос проверен.", "Насос не проверен."])
        replies = [classification(source), message(item(1, 1)), {"content": "{}"}]
        model = Mock(model="stub", max_steps=len(replies), side_effect=replies)
        result = run_audit(docs, model, lambda _: None, strategy="checklist")
        self.assertEqual(result["execution"]["status"], "partial")
        self.assertEqual(manual_sources(result), [["specification:1"]])

    def test_same_reason_keeps_direct_conflicts_separate_from_search_scope(self):
        docs = documents(["Насос", "Клапан", "Фильтр"], ["Пуск", "Сбой", "Брак", "Акт"])
        rules = Result(docs)
        a, b, c = (part.id for part in docs["specification"].fragments)
        start, failure, defect, act = (part.id for part in docs["report"].fragments)
        rules.conflict("task_scope", "", [a, b, start, failure], "")
        rules.conflict("task_scope", "", [b, defect], "")
        rules.conflict("task_extra", "", [act, a, b, c], "")
        for code, verdict, source in (
            ("task_attachment", "missing", a),
            ("task_scope", "manual", b),
        ):
            rules.compare(code, verdict, "", [source, act])
            rules.finding(code, verdict, "", [source, act], "")
        tools = SemanticAuditTools(docs, rules.finish())
        for source in (a, b):
            tools.save_decision(source, "covered", "insufficient", "Сверить", [start])
        tools.save_decision(c, "covered", "supported", "", [start])
        result = tools.result({})
        self.assertEqual(
            manual_sources(result), [[a, start, failure], [b, start, defect]]
        )
        self.assertEqual(semantic(result)[2]["evidence"], [start])
        self.assertEqual(result["coverage"]["semantic"]["manual"], 2)

    def test_multiple_conflicts_share_the_reference_limit_without_changing_rules(self):
        docs = documents(["Проверить показания."], ["Замер"] * (MAX_REFS + 2))
        source = "specification:1"
        refs = [part.id for part in docs["report"].fragments]
        rules = Result(docs)
        rules.conflict("task_scope", "", [source, *refs[:2]], "")
        rules.conflict("task_scope", "", [source, *refs[1:]], "")
        tools = SemanticAuditTools(docs, rules.finish())
        tools.save_decision(source, "covered", "insufficient", "", refs[:1])
        result = tools.result({})
        self.assertEqual(manual_sources(result), [[source, *refs[:MAX_REFS]]])
        self.assertEqual(result["findings"][1]["sources"], [source, *refs[1:]])
