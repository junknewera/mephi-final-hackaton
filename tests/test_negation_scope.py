"""Scope of a negative predicate when the report also states completion."""

import unittest

from auditor.qwen_claims import clauses
from auditor.qwen_support import ledger, support_issue
from tests.test_semantic_conflicts import STRATEGIES, audit


class NegationScopeTests(unittest.TestCase):
    def check_result(self, source, rows, expected, *, selected=None):
        ids = selected or tuple(range(1, len(rows) + 1))
        for strategy in STRATEGIES:
            with self.subTest(source=source, rows=rows, strategy=strategy):
                entry = audit(source, rows, strategy, ids)
                self.assertEqual(entry["verdict"], expected)
                if expected == "covered":
                    self.assertCountEqual(
                        entry["evidence_quotes"], [rows[i - 1] for i in ids]
                    )

    def test_completed_inspection_and_negative_finding(self):
        for text in (
            "Редуктор проверен, но трещин не найдено.",
            "Редуктор проверен, но трещин не нашли.",
            "Редуктор проверен, однако не обнаружено трещин.",
            "Проверка редуктора выполнена, но люфтов не выявлено.",
            "Редуктор проверен, но на редукторе трещин не обнаружено.",
            "Редуктор проверен, в редукторе не найдено стружки.",
            "Трещин не обнаружено, но редуктор проверен.",
        ):
            self.check_result("Проверить редуктор.", [text], "covered")

    def test_finding_is_still_negative_evidence_for_its_own_task(self):
        text = "Редуктор проверен, но утечка не выявлена."
        facts = {1: clauses(text, True)}
        for source, expected in (
            ("Проверить редуктор.", ([1], [])),
            ("Выявить утечку.", ([], [1])),
        ):
            with self.subTest(source=source):
                (row,) = ledger(source, [1], facts, semantic=True)
                self.assertEqual((row.positive, row.negative), expected)

    def test_no_inferred_completion_or_loss_of_denial(self):
        for text in (
            "Трещин на редукторе не обнаружено.",
            "Редуктор не проверен, но трещин не найдено.",
            "Редуктор проверен, но проверка не завершена.",
            "Редуктор проверен, но он не проверен под нагрузкой.",
            "Редуктор проверен, но не полностью.",
            "Редуктор проверен, однако результат не подтверждён.",
            "Редуктор проверен, но выполнение не подтверждено.",
            "Редуктор проверен, но реально не проверен.",
            "Редуктор проверен, но окончание не подтверждено.",
            "Редуктор проверен, но не было проведено испытаний.",
        ):
            self.check_result("Проверить редуктор.", [text], "manual")

    def test_absence_is_a_second_installation_on_the_named_owner(self):
        source = "Установить консоль без плафона."
        good = "Консоль установлена."
        for detail in (
            "На консоли плафон не установлен.",
            "На консоли плафон не был установлен.",
            "Плафон на консоли не установлен.",
            "Плафон не установлен на консоли.",
        ):
            for rows in ([good, detail], [detail, good], [good + " " + detail]):
                self.check_result(source, rows, "covered")
        self.check_result(
            source, ["Консоль установлена, но плафон не установлен."], "covered"
        )
        self.check_result(
            source, ["Консоль установлена, а плафон не установлен."], "covered"
        )

    def test_postposed_patient_in_the_semantic_proof(self):
        # Formal task_scope is a separate veto upstream of the final decision.
        source = "Установить консоль без плафона."
        good = "Консоль установлена."
        for detail in (
            "На консоль не был установлен плафон.",
            "На консоли не установлен плафон.",
        ):
            for rows in ([good, detail], [detail, good], [good + " " + detail]):
                facts = {i: clauses(row, True) for i, row in enumerate(rows, 1)}
                for reverse in (False, True):
                    with self.subTest(rows=rows, reverse=reverse):
                        self.assertEqual(
                            support_issue(source, list(facts), facts, reverse=reverse),
                            ("", []),
                        )

    def test_the_location_is_not_the_denied_subject(self):
        self.check_result(
            "Проверить редуктор № 80.",
            ["Редуктор № 80 проверен, но на редукторе № 80 трещин не найдено."],
            "covered",
        )
        self.check_result(
            "Установить консоль.",
            ["Консоль установлена, но на консоли плафон не установлен."],
            "covered",
        )
        self.check_result(
            "Установить консоль с плафоном.",
            ["Консоль установлена с плафоном.", "На стойке плафон не установлен."],
            "covered",
            selected=(1,),
        )

    def test_matching_exclusion_survives_a_second_reference(self):
        source = "Установить щит № 48 без кожуха."
        good = "Щит № 48 установлен без кожуха."
        detail = "На щите № 48 кожух не установлен."
        for rows in ([good, detail], [detail, good]):
            self.check_result(source, rows, "covered", selected=(rows.index(good) + 1,))
        self.check_result(
            source,
            ["Щит № 48 установлен.", "На щите № 49 кожух не установлен."],
            "manual",
        )

    def test_exclusion_requires_the_correct_patient_and_result(self):
        source = "Установить консоль без плафона."
        for detail in (
            "Консоль без плафона не установлена.",
            "На плафоне консоль не установлена.",
            "Плафон на стойке не установлен.",
            "На консоли держатель плафона не установлен.",
            "На консоли плафон не проверен.",
            "На консоли плафон не будет установлен.",
            "На консоли плафон не установлен?",
            "На консоли не установлены два плафона.",
            "На консоли плафон № 17 не установлен.",
            "На консоли плафон установлен.",
        ):
            self.check_result(source, ["Консоль установлена.", detail], "manual")
        self.check_result(source, ["На консоли плафон не установлен."], "manual")
        for text in (
            "Консоль установлена без плафона, но она не установлена.",
            "Консоль установлена, но два плафона не установлены.",
            "Консоль установлена, но плафон не установлен?",
            "Консоль установлена, но плафон установлен.",
        ):
            self.check_result(source, [text], "manual")
        for detail in (
            "Консоль не установлена.",
            "Плафон установлен на консоли.",
            "Консоль без плафона не установлена.",
        ):
            self.check_result(
                source,
                ["Консоль установлена без плафона.", detail],
                "manual",
                selected=(1,),
            )
        self.check_result(
            source,
            ["Консоль установлена без плафона.", "На консоли плафон установлен."],
            "manual",
            selected=(1,),
        )

    def test_required_component_remains_required(self):
        for rows in (
            ["Консоль установлена, но плафон не установлен."],
            ["Консоль установлена.", "На консоли плафон не установлен."],
            ["Консоль установлена, но на консоли плафон не установлен."],
            ["Консоль установлена с плафоном.", "Плафон не установлен."],
        ):
            self.check_result("Установить консоль с плафоном.", rows, "manual")
