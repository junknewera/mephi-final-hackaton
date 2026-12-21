import unittest

from auditor.documents import Document, Fragment
from auditor.rules import Result, run_rules
from auditor.rules_attributes import check_attributes
from auditor.rules_tasks import check_tasks


def document(role, *parts):
    return Document(
        role,
        f"{role}.docx",
        [
            Fragment(f"{role}:{index}", f"Абзац {index}", text)
            for index, text in enumerate(parts, 1)
        ],
    )


class AttributesTests(unittest.TestCase):
    def deadline_verdicts(self, specification, report):
        result = run_rules(
            {
                "specification": document("specification", *specification),
                "report": document("report", *report),
            }
        )
        return result, [
            item
            for item in result["comparisons"]
            if item.get("code") == "task_deadline"
        ]

    def test_astra_work_completion_does_not_confirm_report_submission(self):
        for report, reference in (
            (("Работы выполнены 13.08.2027. Отчёт не сдан",), "report:1"),
            (("Работы выполнены 13.08.2027.", "Отчёт не сдан"), "report:2"),
        ):
            with self.subTest(report=report):
                result, deadlines = self.deadline_verdicts(
                    ("Срок сдачи отчёта: 14.08.2027",), report
                )
                self.assertEqual([item["verdict"] for item in deadlines], ["manual"])
                self.assertEqual(deadlines[0]["evidence"], [reference])
                self.assertEqual(
                    result["coverage"]["by_code"]["task_deadline"], {"manual": 1}
                )

    def test_legacy_task_preview_cannot_confirm_deadline_after_explicit_denial(self):
        result, deadlines = self.deadline_verdicts(
            ("Задача № 43: Проверка клапана.", "Срок сдачи отчёта: 14.08.2027."),
            (
                "Задача № 43: Проверка клапана.",
                "Дата выполнения: 13.08.2027.",
                "Отчёт не сдан.",
            ),
        )
        self.assertEqual([item["verdict"] for item in deadlines], ["manual"])
        self.assertEqual(result["coverage"]["by_code"]["task_deadline"], {"manual": 1})

    def test_quoted_deadline_and_dated_submission_do_not_override_denial(self):
        _, deadlines = self.deadline_verdicts(
            ("Срок сдачи отчёта: 14.08.2027.",),
            (
                "По плану срок сдачи отчёта: 14.08.2027.",
                "В журнале указано: отчёт сдан 13.08.2027.",
                "Фактически отчёт не был сдан.",
            ),
        )
        self.assertEqual([item["verdict"] for item in deadlines], ["manual"])
        self.assertEqual(deadlines[0]["evidence"], ["report:3", "report:2"])

    def test_action_and_object_contrasts(self):
        cases = (
            ("Срок сдачи отчёта: 14.08.2027.", "Отчёт сдан 13.08.2027.", "covered"),
            ("Срок сдачи отчёта: 14.08.2027.", "Отчёт сдан 16.08.2027.", "conflict"),
            ("Срок сдачи отчёта: 14.08.2027.", "Акт сдан 13.08.2027.", "manual"),
            (
                "Срок сдачи отчёта: 14.08.2027.",
                "Отчёт подготовлен 13.08.2027.",
                "manual",
            ),
            (
                "Срок сдачи отчёта: 14.08.2027.",
                "Работы выполнены 16.08.2027.",
                "manual",
            ),
            ("Срок сдачи отчёта: 14.08.2027.", "Отчёт сдан в августе.", "manual"),
            (
                "Срок сдачи отчёта: 14.08.2027.",
                "Отчёт будет сдан 13.08.2027.",
                "manual",
            ),
            ("Срок выполнения работ: 14.08.2027.", "Отчёт сдан 13.08.2027.", "manual"),
            ("Передать ведомость до 14.08.2027.", "Отчёт сдан 13.08.2027.", "manual"),
            (
                "Срок выполнения работ: 14.08.2027.",
                "Работы выполнены 13.08.2027. Отчёт не сдан.",
                "covered",
            ),
        )
        for plan, actual, verdict in cases:
            with self.subTest(plan=plan, actual=actual):
                _, deadlines = self.deadline_verdicts((plan,), (actual,))
                self.assertEqual([item["verdict"] for item in deadlines], [verdict])
                self.assertEqual(deadlines[0]["evidence"], ["report:1"])

    def examine(self, plan, report, *, application=(), existing=None):
        documents = {
            "specification": document("specification", *plan),
            "report": document("report", *report),
        }
        if application:
            documents["application"] = document("application", *application)
        result = Result(documents)
        if existing:
            result.conflict(*existing)
        check_attributes(result, documents)
        return result

    def test_inline_technical_assignment_number_with_requisites_nearby(self):
        result = self.examine(
            ("По заявке № 31 согласовали техническое задание № ЖД-217 на калибровку.",),
            ("К договору № 54 приложено подтверждение по заданию № ЖД-278.",),
        )
        self.assertEqual([item["code"] for item in result.findings], ["task_number"])
        finding = result.findings[0]
        self.assertEqual(finding["sources"], ["specification:1", "report:1"])
        self.assertIn("ЖД-217", finding["explanation"])
        self.assertIn("ЖД-278", finding["explanation"])

    def test_task_number_after_inline_label_without_number_sign(self):
        result = self.examine(
            ("В журнал внесён номер задачи: ОК-125.",),
            ("В сводке задание зарегистрировано под номером ОК-152.",),
        )
        self.assertEqual([item["code"] for item in result.findings], ["task_number"])

    def test_contract_and_application_are_not_task_numbers(self):
        result = self.examine(
            ("Работы по договору № 451 и заявке № 76.",),
            ("Акт по договору № 459 и заявке № 75.",),
        )
        self.assertEqual(result.comparisons, [])

    def test_number_lists_and_disagreeing_originals_do_not_produce_conflicts(self):
        for text in (
            "Результаты по задачам № 27 и № 28 отражены в приложении.",
            "Согласование по задаче № 27, 28 исполнителю направлено.",
            "Список включает задание № 27 и задание № 28.",
            "Подготовлены материалы по заданию № 27–29.",
        ):
            with self.subTest(text=text):
                result = self.examine(
                    (text,), ("Материалы направлены по задаче № 33.",)
                )
                self.assertEqual(result.comparisons, [])
        result = self.examine(
            ("Согласованы материалы по задаче № 27.",),
            ("Материалы направлены по задаче № 33.",),
            application=("К заявке приложено задание № 28.",),
        )
        self.assertEqual(result.comparisons, [])

    def test_labeled_deadline_and_actual_early_date_are_distinct(self):
        result = self.examine(
            (
                "Комиссия установила крайний срок передачи материалов — 19 октября 2032 года.",
            ),
            (
                "Материалы фактически переданы 16.10.2032.",
                "Срок передачи материалов по плану в отчёте указан как 22/10/2032.",
            ),
        )
        self.assertEqual([item["code"] for item in result.findings], ["task_deadline"])
        self.assertEqual(result.findings[0]["sources"], ["specification:1", "report:2"])
        self.assertIn("19.10.2032", result.findings[0]["explanation"])
        self.assertIn("22.10.2032", result.findings[0]["explanation"])
        self.assertEqual(
            [item["verdict"] for item in result.comparisons], ["conflict", "covered"]
        )

    def test_quoted_and_actual_dates_inside_one_report_sentence(self):
        result = self.examine(
            ("Сдать результат необходимо к 09.04.2031.",),
            (
                "В отчёте отмечено, что результат сдан 08.04.2031 при плановой дате сдачи результата 11 апреля 2031 года.",
            ),
        )
        self.assertEqual([item["type"] for item in result.findings], ["conflict"])
        self.assertEqual(result.findings[0]["sources"], ["specification:1", "report:1"])
        self.assertIn("11.04.2031", result.findings[0]["explanation"])

    def test_late_actual_date(self):
        result = self.examine(
            (
                "Подготовленные чертежи требовалось передать не позднее 2 июля 2033 года.",
            ),
            ("В работу внесли отметку: чертежи переданы 2033-07-04.",),
        )
        self.assertEqual([item["code"] for item in result.findings], ["task_deadline"])
        self.assertIn("фактически", result.findings[0]["explanation"].lower())

    def test_deadline_before_the_verb_with_a_fully_written_date(self):
        requirement = (
            "Не позднее шестого сентября две тысячи тридцать пятого года "
            "результат требовалось передать комиссии."
        )
        result = self.examine(
            (requirement,),
            ("Дата фактической передачи результата: 5.09.2035.",),
        )
        self.assertEqual(result.findings, [])
        self.assertEqual(result.comparisons[0]["verdict"], "covered")
        self.assertIn("06.09.2035", result.comparisons[0]["explanation"])

    def test_label_without_value_does_not_hide_an_inline_number(self):
        result = self.examine(
            ("В журнал внесено задание № ЖС-71 — обследование.",),
            ("Задание выполнено. По заданию № ЖС-77 подготовлена запись.",),
        )
        self.assertEqual([item["code"] for item in result.findings], ["task_number"])
        self.assertNotIn("ЖС-71-ОБСЛЕДОВАНИЕ", result.findings[0]["explanation"])

    def test_negated_actual_completion_does_not_create_a_late_finding(self):
        result = self.examine(
            ("Срок сдачи: 8.02.2036.",),
            ("Материал не был передан 10 февраля 2036 года.",),
        )
        self.assertEqual([item["verdict"] for item in result.comparisons], ["manual"])

    def test_wraps_keep_both_sides_of_the_evidence(self):
        result = self.examine(
            (
                "Для комиссии установлен срок сдачи:",
                "двадцать третьего\nноября 2034 года.",
            ),
            ("В отчёте первоначальный срок сдачи —", "25.\n11.2034."),
        )
        self.assertEqual(
            result.findings[0]["sources"],
            ["specification:1", "specification:2", "report:1", "report:2"],
        )
        self.assertIn("23.11.2034", result.findings[0]["explanation"])
        self.assertIn("25.11.2034", result.findings[0]["explanation"])

    def test_equivalent_dates_and_numbers_across_formats(self):
        result = self.examine(
            ("К техзаданию № НВ-316", "Срок сдачи: 8 февраля 2036 года."),
            ("По заданию\n№ НВ-\n316", "Плановая дата сдачи: 08.02.2036."),
        )
        self.assertEqual(result.findings, [])
        self.assertEqual(
            [(item["code"], item["verdict"]) for item in result.comparisons],
            [("task_number", "covered"), ("task_deadline", "covered")],
        )

    def test_ambiguous_dates_and_unrelated_date_labels(self):
        for text in (
            "Срок сдачи: 17.05.2031 или 18.05.2031.",
            "Срок сдачи: 17.05.2031 — 18.05.2031.",
            "Срок сдачи: 31.02.2031.",
        ):
            with self.subTest(text=text):
                result = self.examine((text,), ("Результат сдан 24.05.2031.",))
                self.assertEqual(
                    [item["verdict"] for item in result.comparisons], ["manual"]
                )
        unrelated = self.examine(
            ("Срок оплаты: 17.05.2031. Дата фото: 17.05.2031.",),
            ("Результат сдан 24.05.2031.",),
        )
        self.assertEqual(unrelated.comparisons, [])

    def test_same_existing_comparison_is_not_emitted_again(self):
        result = self.examine(
            ("Архив сдают по заданию № ЮВ-18.",),
            ("В отчёте указана задача № ЮВ-19.",),
            existing=(
                "task_number",
                "Номера различаются.",
                ["specification:1", "report:1"],
                "Сверить.",
            ),
        )
        check_attributes(result, result.documents)
        self.assertEqual(len(result.findings), 1)
        self.assertEqual(len(result.comparisons), 1)

    def test_existing_task_rules_and_attribute_rules_do_not_double_late_finding(self):
        documents = {
            "specification": document(
                "specification",
                "Задача № 407: Проверка герметичности коллектора.",
                "Срок выполнения: 19.03.2037.",
            ),
            "report": document(
                "report",
                "Задача № 407: Проверка герметичности коллектора.",
                "Дата выполнения: 21.03.2037.",
            ),
        }
        result = Result(documents)
        check_tasks(result, documents)
        existing = [item for item in result.findings if item["code"] == "task_deadline"]
        self.assertEqual(len(existing), 1)
        check_attributes(result, documents)
        self.assertEqual(
            [item for item in result.findings if item["code"] == "task_deadline"],
            existing,
        )


if __name__ == "__main__":
    unittest.main()
