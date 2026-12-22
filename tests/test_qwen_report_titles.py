"""Report titles count towards coverage but provide no evidence."""

import json
import unittest
from unittest.mock import Mock

from auditor.agent import run_audit
from tests.test_qwen_checklist import REPORT, SOURCE, audit
from tests.test_qwen_cycle import (
    classification,
    documents,
    item,
    message,
    proof_reply,
    semantic,
)


class ReportTitleTests(unittest.TestCase):
    def check_proof(self, strategy, rows, status, expected, refs, *, proposal="manual"):
        ids = tuple(range(1, len(rows) + 1))
        model = Mock(
            model="local",
            max_steps=3,
            side_effect=[
                classification("Проверить приёмник"),
                message(
                    item(
                        1,
                        *ids,
                        verdict="conflict" if status == "contradicted" else proposal,
                    )
                ),
                proof_reply(status, *ids),
            ],
        )
        result = run_audit(
            documents(["Проверить приёмник."], rows),
            model,
            lambda _: None,
            strategy=strategy,
        )
        self.assertEqual(result["execution"]["status"], "complete")
        self.assertEqual(result["execution"]["report_coverage"]["checked"], len(rows))
        (decision,) = semantic(result)
        self.assertEqual(decision["assessment"], expected)
        self.assertEqual(decision["evidence"], [f"report:{i}" for i in refs])
        self.assertEqual(decision["evidence_quotes"], [rows[i - 1] for i in refs])
        if not refs:
            self.assertEqual(decision["verdict"], "manual")
            self.assertNotIn("противореч", decision["explanation"].lower())

    def test_title_alone_cannot_support_or_contradict(self):
        for heading in (
            "ОТЧЁТ",
            "Итоговый отчёт.",
            "Отчёт о выполненных работах",
            "Отчет о выполнении работ",
            "Отчёт по выполненным работам",
            "Отчёт о проделанной работе",
            "Результаты работ:",
            "Перечень задач",
            "Выполненные работы:",
        ):
            for status in ("supported", "contradicted", "insufficient"):
                for strategy in ("reverse", "checklist"):
                    with self.subTest(
                        heading=heading, strategy=strategy, status=status
                    ):
                        self.check_proof(
                            strategy, [heading], status, "insufficient", []
                        )

    def test_mixed_citations_keep_real_result_and_original_id(self):
        for strategy in ("reverse", "checklist"):
            for status, body in (
                ("supported", "Приёмник проверен."),
                ("contradicted", "Приёмник не проверен."),
            ):
                for rows in ([body, "Отчёт"], ["Выполненные работы:", body]):
                    with self.subTest(strategy=strategy, rows=rows):
                        self.check_proof(
                            strategy, rows, status, status, [rows.index(body) + 1]
                        )

    def test_generic_report_complements_keep_no_evidence_in_either_case(self):
        for heading in (
            "Отчёт по выполненным задачам",
            "Отчёт по оказанным услугам",
            "Отчёт по выполнению работ",
            "Итоговый отчёт об исполнении поручений",
            "Отчёт о завершении задания",
            "Отчёт по проведённой работе",
            "Отчёт о выполненных работах и оказанных услугах",
        ):
            for strategy in ("reverse", "checklist"):
                with self.subTest(heading=heading, strategy=strategy):
                    self.check_proof(
                        strategy,
                        [heading],
                        "supported",
                        "insufficient",
                        [],
                        proposal="covered",
                    )
                    self.check_proof(
                        strategy,
                        [heading, "Приёмник проверен."],
                        "supported",
                        "supported",
                        [2],
                    )

    def test_checklist_uses_only_substantive_rows_after_verification(self):
        rows = ["Отчёт", *REPORT[1:]]
        result, calls = audit(SOURCE, rows, ids=(1, 2, 3))
        self.assertEqual(calls[-1].stage, "checklist")
        self.assertEqual(
            json.loads(calls[-1][1]["content"])["report"],
            {"r2": rows[1], "r3": rows[2]},
        )
        self.assertEqual(semantic(result)[0]["verdict"], "covered")
        self.assertEqual(semantic(result)[0]["evidence_quotes"], rows[1:])
        self.assertEqual(result["execution"]["report_coverage"]["checked"], 3)

    def test_content_and_requisites_are_not_titles(self):
        for text in (
            "Выполненные работы: приёмник не проверен.",
            "Отчёт о выполненных работах. Приёмник не проверен.",
            "Отчёт № 81 от 17.04.2025.",
            "Отчёт не предоставлен.",
            "Итоговый отчёт подписан экспертом.",
            "Результаты работ по заявке № 23:",
            "Отчёт о проверке приёмника:",
            "Отчёт по выполнению работ передан заказчику.",
            "Отчёт по оказанным услугам № 45.",
            "Отчёт о невыполнении задания.",
            "Отчёт об отменённых услугах.",
            "Отчёт об исполнении поручения направлен.",
            "Отчёт по выполненным задачам: приёмник не проверен.",
            "Работы выполнены.",
            "Отчёт о выполненных работах\nПриёмник не проверен.",
        ):
            for strategy in ("reverse", "checklist"):
                with self.subTest(text=text, strategy=strategy):
                    expected = (
                        "contradicted" if "не проверен" in text else "insufficient"
                    )
                    self.check_proof(strategy, [text], "insufficient", expected, [1])
