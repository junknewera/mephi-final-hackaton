"""A local counterexample can reopen a context vote, never prove a verdict."""

import json
import unittest
from unittest.mock import Mock

from auditor.agent import run_audit
from tests.test_qwen_cycle import (
    classification,
    documents,
    item,
    message,
    proof_reply,
    semantic,
)


class ContextGuardTests(unittest.TestCase):
    def run_votes(self, source, report, strategy, *extra):
        model = Mock(
            model="local",
            max_steps=2 + len(extra),
            side_effect=[classification(""), classification(""), *extra],
        )
        result = run_audit(
            documents([source], report), model, lambda _: None, strategy=strategy
        )
        calls = [call.args[0] for call in model.call_args_list]
        for request in calls[:2]:
            self.assertEqual(json.loads(request[1]["content"]), {"t1": source})
        return result, [request.stage for request in calls]

    def test_positive_excerpt_does_not_override_a_denied_context(self):
        source = "Прибор автоматически измеряет температуру воздуха."
        positive = "Прибор автоматически измерил температуру воздуха."
        denial = "Прибор не измеряет температуру воздуха."
        for strategy in ("reverse", "checklist"):
            for report in ([positive, denial], [denial, positive]):
                with self.subTest(strategy=strategy, report=report):
                    ref = report.index(positive) + 1
                    result, _ = self.run_votes(
                        source,
                        report,
                        strategy,
                        message(item(1, ref)),
                        proof_reply("supported", ref),
                    )
                    (row,) = semantic(result)
                    self.assertEqual(row["verdict"], "manual")
                    self.assertNotEqual(row["assessment"], "supported")

    def test_denial_reopens_the_normal_workflow(self):
        for source, denial in (
            (
                "Прибор измеряет температуру воздуха.",
                "Температура воздуха прибором не измеряется.",
            ),
            (
                "Пульт включает подсветку экрана.",
                "Подсветка экрана с пульта не включается.",
            ),
            (
                "Локатор определяет координаты судна.",
                "Определение координат судна локатором не реализовано.",
            ),
            (
                "Терминал печатает посадочные талоны.",
                "Посадочные талоны терминал не печатает.",
            ),
            (
                "Сервис предоставляет доступ к реестру.",
                "Доступ к реестру сервисом не предоставлен.",
            ),
            (
                "Бортовой прибор измеряет температуру воздуха.",
                "Прибор не измеряет температуру воздуха.",
            ),
            (
                "Терминал № 27 печатает посадочные талоны.",
                "Терминал № 27 не печатает посадочные талоны.",
            ),
        ):
            for strategy in ("reverse", "checklist"):
                for rows in ([denial, "Прочее."], ["Прочее.", denial]):
                    with self.subTest(source=source, strategy=strategy, rows=rows):
                        index = rows.index(denial) + 1
                        result, stages = self.run_votes(
                            source,
                            rows,
                            strategy,
                            message(item(1, index, verdict="manual")),
                            proof_reply("contradicted", index),
                        )
                        self.assertEqual(
                            stages,
                            [
                                "classification",
                                "classification",
                                "compare",
                                "verification",
                            ],
                        )
                        self.assertEqual(result["execution"]["status"], "complete")
                        (row,) = semantic(result)
                        self.assertEqual(row["verdict"], "manual")
                        self.assertEqual(row["evidence"], [f"report:{index}"])
                        self.assertEqual(row["evidence_quotes"], [denial])

    def test_retrieval_cannot_close_a_task_or_claim_to_have_read_it(self):
        source = "Система сохраняет маршрут поездки."
        rows = ["Маршрут поездки в системе не сохранён."]
        for strategy in ("reverse", "checklist"):
            result, _ = self.run_votes(source, rows, strategy)
            self.assertFalse(semantic(result))
            self.assertEqual(
                result["coverage"]["semantic"]["unreviewed"], ["specification:1"]
            )
            scope = result["execution"]["report_coverage"]
            self.assertEqual((scope["presented"], scope["checked"]), (0, 0))
            result, _ = self.run_votes(
                source,
                rows,
                strategy,
                message(item(1, verdict="context")),
                proof_reply("context"),
            )
            (row,) = semantic(result)
            self.assertEqual(row["verdict"], "manual")
            self.assertEqual(row["assessment"], "insufficient")
            self.assertFalse(row["evidence"])

    def test_an_unrelated_negative_does_not_cancel_background(self):
        source = "Прибор измеряет температуру воздуха."
        for report in (
            [source, "Журнал измерений не получен."],
            [source + " Данные о температуре воздуха не опубликованы."],
            ["Прибор измеряет температуру воздуха, но не измеряет давление."],
            ["Прибор не измеряет влажность воздуха."],
            ["Датчик не измеряет температуру воздуха."],
            ["Прибор не записывает температуру воздуха."],
            ["Прибор не измеряет давление.", "Температуру воздуха не указали."],
            ["Прибор для измерения температуры воздуха не упакован."],
            [],
        ):
            with self.subTest(report=report):
                result, calls = self.run_votes(source, report, "checklist")
                self.assertEqual(len(calls), 2)
                self.assertEqual(semantic(result)[0]["verdict"], "context")
                self.assertEqual(result["execution"]["report_coverage"]["read"], 0)

    def test_owner_number_and_full_noun_outweigh_search_prefixes(self):
        for source, report in (
            (
                "Терминал № 27 печатает посадочные талоны.",
                "Терминал № 72 не печатает посадочные талоны.",
            ),
            (
                "Система отображает температуру теплообменника.",
                "Система не отображает температуру теплоотвода.",
            ),
            (
                "Пульт включает подсветку экрана.",
                "Пульт не выключает подсветку экрана.",
            ),
            (
                "Архив содержит схему переходов.",
                "Архив содержит схему переходов и не содержит смету.",
            ),
        ):
            with self.subTest(report=report):
                result, _ = self.run_votes(source, [report], "reverse")
                self.assertEqual(semantic(result)[0]["verdict"], "context")
