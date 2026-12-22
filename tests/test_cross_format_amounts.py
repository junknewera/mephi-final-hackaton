import unittest

from auditor.documents import Document, Fragment
from auditor.rules import run_rules
from auditor.rules_fields import amount, contract_reference


def document(role, *texts):
    return Document(
        role,
        role,
        [
            Fragment(f"{role}:{i}", f"абзац {i}", text)
            for i, text in enumerate(texts, 1)
        ],
    )


def table(*rows, suffix="docx"):
    header = ("Работа", "Сумма", "Количество", "Цена")
    fragments = []
    for i, values in enumerate((header, *rows), 1):
        ref = f"budget:item{i}"
        cells = [
            Fragment(f"{ref}:{col}{i}", f"ячейка {col}{i}", str(value))
            for col, value in zip("ABCD", values)
            if value is not None
        ]
        fragments.append(Fragment(ref, f"таблица 1, строка {i}", "", cells=cells))
    return Document("budget", f"Расчёт.{suffix}", fragments)


class AmountTests(unittest.TestCase):
    def test_partial_payment_qualifies_the_amount_instead_of_starting_a_new_field(self):
        for text in (
            "Итого: 100 руб. (частичная оплата)",
            "Итоговая сумма 813 рублей 05 копеек (аванс)",
            "Всего 52 рубля, предоплата",
            "Общая сумма 350 рублей (за этап)",
            "Итого 100 руб. (аванс по договору на 500 руб.)",
            "Всего 72 руб. 65 коп. (предоплата за услуги стоимостью 320 рублей)",
        ):
            with self.subTest(text=text):
                result = run_rules(
                    {
                        "application": document(
                            "application", "Цена договора: 100 руб."
                        ),
                        "report": document("report", text),
                    }
                )
                self.assertEqual(
                    result["coverage"]["by_code"]["report_total"], {"not_applicable": 1}
                )

    def test_tabular_contract_fields_preserve_label_value_pairs(self):
        for row in (
            "Номер договора: 77\tЦена договора: 100 руб.",
            "Номер договора:\t77\tЦена договора:\t100 руб.",
            "Цена договора\t100 руб.\tНомер договора\t77",
            "Договор № 77\tСумма договора\t100 руб.",
        ):
            with self.subTest(row=row):
                application = document("application", row)
                self.assertEqual(contract_reference(application).value, "77")
                result = run_rules(
                    {
                        "application": application,
                        "report": document("report", "Итого: 125 руб."),
                    }
                )
                (calc,) = [
                    c for c in result["calculations"] if c["code"] == "report_total"
                ]
                self.assertEqual(calc["delta"], "25.00")
                self.assertEqual(calc["sources"], ["application:1", "report:1"])

    def test_workbook_row_keeps_independent_fields_and_adjacent_values(self):
        for values in (
            ("Номер договора: К-34", "Цена договора: 820 руб."),
            ("Номер договора", "К-34", "Сумма договора", "820"),
            ("Стоимость договора: 820 рублей", "Номер договора: К-34"),
        ):
            with self.subTest(values=values):
                application = document("application", " ".join(values))
                row = application.fragments[0]
                row.cells = [
                    Fragment(f"{row.id}:{col}1", f"{col}1", text)
                    for col, text in zip("ABCD", values)
                ]
                self.assertEqual(contract_reference(application).value, "к-34")
                result = run_rules(
                    {
                        "application": application,
                        "report": document("report", "Итого 825,50 руб."),
                    }
                )
                (calc,) = [
                    c for c in result["calculations"] if c["code"] == "report_total"
                ]
                self.assertEqual(calc["delta"], "5.50")
                self.assertEqual(calc["sources"], [row.id, "report:1"])

    def test_tabular_currency_and_ambiguous_values_stay_manual(self):
        for row in (
            "Номер договора:\tК-18\tЦена договора:\t63\tВалюта договора:\tUSD",
            "Цена договора:\t180 руб.\tСумма договора:\t192 руб.",
        ):
            with self.subTest(row=row):
                field = amount(document("application", row), application=True)
                self.assertFalse(field)
                self.assertFalse(field.absent)

    def test_kopecks_are_part_of_the_amount(self):
        for text, expected in (
            ("Итого по отчёту: 100 руб. 75 коп.", "100.75"),
            ("Стоимость всех работ составила 4 581 рубль 2 копейки.", "4581.02"),
            ("Итого: 9 рублей\n05 копеек", "9.05"),
            ("Согласована общая сумма 37 руб. 00 коп.", "37.00"),
        ):
            with self.subTest(text=text):
                self.assertEqual(str(amount(document("report", text)).value), expected)

    def test_kopecks_preserved_in_contract_and_report_comparison(self):
        result = run_rules(
            {
                "application": document(
                    "application", "Цена договора: 815 рублей 08 копеек"
                ),
                "report": document("report", "Всего 815 руб. 9 коп."),
            }
        )
        (calc,) = [c for c in result["calculations"] if c["code"] == "report_total"]
        self.assertEqual(calc["delta"], "0.01")
        self.assertEqual(calc["sources"], ["application:1", "report:1"])

    def test_invalid_or_alternative_kopecks_do_not_confirm_a_total(self):
        for text in (
            "Итого 420 рублей 190 копеек",
            "Итого 420 рублей 9,5 копейки",
            "Общая сумма 420,35 руб. 19 коп.",
            "Всего 420 рублей 19 копеек или 450 рублей",
            "Итого 420 руб., или 450 руб., в том числе аванс 25 руб.",
            "Итого 420 руб. 19 коп.\nИтого 420 руб. 20 коп.",
        ):
            with self.subTest(text=text):
                field = amount(document("report", text))
                self.assertFalse(field)
                self.assertFalse(field.absent)

    def test_advance_does_not_hide_independent_total(self):
        for text in (
            "Итого по отчёту 864 руб. 17 коп., в том числе аванс 125 руб.",
            "Аванс 75 рублей, общая стоимость работ составила 864,17 руб.",
            "Внесена предоплата 38 ₽; итог по отчёту 864,17 ₽.",
            "Указаны аванс 47 рублей и общая стоимость 864,17 руб.",
            "Всего 864,17 рублей (из них аванс 400 рублей).",
            "Итого 864,17 рублей, аванс составил 25 руб.",
            "Итого по отчёту 864,17 руб. (предоплата: 150 руб.)",
            "Аванс на общую сумму 285 рублей, итоговая стоимость всех услуг 864,17 руб.",
        ):
            with self.subTest(text=text):
                field = amount(document("report", text))
                self.assertEqual(str(field.value), "864.17")
                self.assertEqual(field.refs, ("report:1",))

    def test_cost_of_one_job_or_partial_payment_is_not_a_total(self):
        for text in (
            "По работе «Сборка» общая стоимость составила 825 руб.",
            "Работа «Печать». Общая стоимость 825 рублей.",
            "Стоимость работы на сумму 825 рублей.",
            "Одна из работ выполнена на общую сумму 825 рублей.",
            "Работа № 6 выполнена на общую сумму 825 рублей.",
            "Работа по отделке выполнена на сумму 825 руб.",
            "Итого: 825 руб. за одну работу.",
            "Аванс на общую сумму 825 руб. 40 коп.",
            "Общая сумма 825 руб. авансом",
            "По позиции согласована общая стоимость 825 рублей, включая аванс.",
            "Итого 825 руб. 40 коп. за час",
        ):
            with self.subTest(text=text):
                self.assertTrue(amount(document("report", text)).absent)


class BudgetTests(unittest.TestCase):
    first = ("Переплёт", "39,50", 2, "19,75")
    second = ("Печать", "16,80", 4, "4,20")

    def test_hours_are_checked_once_alongside_money(self):
        for hours, status in ((6, "passed"), (7, "failed")):
            with self.subTest(hours=hours):
                budget = table(self.first, self.second, ("Итого", "56,30", hours))
                budget.fragments[0].cells[2].text = "Часы"
                checks = run_rules({"budget": budget})["coverage"]["by_code"]
                self.assertEqual(checks["budget_hours"], {status: 1})
                self.assertEqual(checks["budget_total"], {"passed": 1})

    def test_ocr_sources_reduce_confidence_for_table_calculations(self):
        for source in ("native", "row", "cell", "both"):
            with self.subTest(source=source):
                budget = table(("Раскрой", 42, 3, 12), ("Итого", 36), suffix="pdf")
                row = budget.fragments[1]
                row.ocr = source in ("row", "both")
                row.cells[1].ocr = source in ("cell", "both")
                result = run_rules({"budget": budget})
                findings = {f["code"]: f for f in result["findings"]}
                for code in ("budget_product", "budget_total"):
                    finding = findings[code]
                    self.assertIn(row.cells[1].id, finding["sources"])
                    self.assertEqual(
                        finding["confidence"],
                        "high" if source == "native" else "medium",
                    )

    def test_no_total_compares_all_rows_with_each_available_document(self):
        for role, label, code in (
            ("report", "Итого", "report_total"),
            ("application", "Стоимость договора", "contract_total"),
        ):
            for value, delta in (("56,30", "0.00"), ("56,23", "-0.07")):
                with self.subTest(role=role, value=value):
                    result = run_rules(
                        {
                            "budget": table(self.second, self.first, suffix="pdf"),
                            role: document(role, f"{label}: {value} руб."),
                        }
                    )
                    (calc,) = [c for c in result["calculations"] if c["code"] == code]
                    self.assertEqual(calc["operation"], "sum")
                    self.assertEqual(calc["operands"], ["16.80", "39.50"])
                    self.assertEqual(calc["delta"], delta)
                    self.assertEqual(calc["matches"], value == "56,30")
                    self.assertEqual(
                        calc["sources"],
                        ["budget:item2:B2", "budget:item3:B3", f"{role}:1"],
                    )

    def test_no_total_keeps_both_checks_and_merges_same_difference(self):
        result = run_rules(
            {
                "budget": table(self.first, self.second),
                "application": document("application", "Сумма договора: 57 руб."),
                "report": document("report", "Итого: 57 рублей"),
            }
        )
        checks = result["coverage"]["by_code"]
        self.assertEqual(checks["contract_total"], {"failed": 1})
        self.assertEqual(checks["report_total"], {"passed": 1})
        self.assertEqual(checks["budget_report_total"], {"failed": 1})
        (finding,) = [f for f in result["findings"] if f["type"] == "amount"]
        self.assertEqual(
            set(finding["sources"]),
            {"budget:item2:B2", "budget:item3:B3", "application:1", "report:1"},
        )

    def test_no_partial_sum_or_replacement_for_unreadable_total(self):
        for row in (
            ("Печать", None, 4, "4,20"),
            ("Печать", 17, None, "4,20"),
            ("Печать", 17, 4, "4,20"),
            ("Скидка", 3),
            ("Итого", "неразборчиво"),
        ):
            with self.subTest(row=row):
                result = run_rules(
                    {
                        "budget": table(self.first, row),
                        "application": document(
                            "application", "Сумма договора: 39,50 руб."
                        ),
                        "report": document("report", "Итого 39,50 руб."),
                    }
                )
                checks = result["coverage"]["by_code"]
                self.assertEqual(checks["report_total"], {"passed": 1})
                for code in ("contract_total", "budget_report_total"):
                    self.assertEqual(checks[code], {"manual": 1})
                    self.assertFalse(
                        any(c["code"] == code for c in result["calculations"])
                    )

    def test_calculation_messages_are_format_neutral(self):
        for suffix in ("pdf", "docx"):
            for rows in ((), (self.first, ("Итого", 41))):
                with self.subTest(suffix=suffix, rows=rows):
                    result = run_rules(
                        {
                            "budget": table(*rows, suffix=suffix),
                            "application": document(
                                "application", "Цена договора: 39,50"
                            ),
                            "report": document("report", "Итого: 40 руб."),
                        }
                    )
                    self.assertNotIn("XLSX", str(result))
                    self.assertIn("калькуляци", str(result).lower())


class DeadlineTests(unittest.TestCase):
    def deadlines(self, tasks, plan, facts):
        result = run_rules(
            {
                "application": document("application", *tasks),
                "specification": document("specification", *plan),
                "report": document("report", *facts),
            }
        )
        return [c for c in result["comparisons"] if c["code"] == "task_deadline"]

    def test_single_work_execution_in_prose(self):
        for task, plan, fact, verdict in (
            (
                "Задача: Проверка клапана",
                "Завершить проверку клапана к 1 марта 2032 года.",
                "Работа выполнена 29.02.2032.",
                "covered",
            ),
            (
                "Задание: Монтаж панели",
                "Выполнить монтаж панели до 2031-12-31.",
                "Работы завершены 01.01.2032.",
                "conflict",
            ),
            (
                "Задача: Сборка",
                "Завершить сборку не позднее 24.12.2030.",
                "Работа выполнена 24 декабря 2030 года.",
                "covered",
            ),
            (
                "Задача: Сборка",
                "Завершить сборку к 24.12.2030.",
                "Работа будет выполнена 25.12.2030.",
                "manual",
            ),
            (
                "Задача: Сборка",
                "Завершить сборку к 24.12.2030.",
                "Отчёт сдан 26.12.2030.",
                "manual",
            ),
        ):
            with self.subTest(plan=plan, fact=fact):
                (item,) = self.deadlines([task], [plan], [fact])
                self.assertEqual(item["verdict"], verdict)
                self.assertEqual(item["source"], "specification:1")
                self.assertEqual(item["evidence"], ["report:1"])

    def test_multiple_tasks_do_not_hide_one_report_deadline(self):
        for tasks in (
            ["Задача: Сборка", "Задача: Покраска"],
            ["Задача № 43: Покраска", "Задание № 57: Монтаж"],
        ):
            with self.subTest(tasks=tasks):
                (item,) = self.deadlines(
                    tasks,
                    ["Общий срок сдачи отчёта: 13.09.2032."],
                    ["Работы выполнены 12.09.2032.", "Отчёт сдан 15.09.2032."],
                )
                self.assertEqual(item["verdict"], "conflict")
                self.assertEqual(item["evidence"], ["report:2"])

    def test_only_the_action_with_a_matching_deadline_is_compared(self):
        tasks = ["Задача № 54: Осмотр", "Задача № 68: Сборка"]
        for plan, facts, verdict in (
            (
                "Общий срок выполнения работ: 21.05.2031.",
                ["Отчёт сдан 23.05.2031.", "Работы завершены 19.05.2031."],
                "covered",
            ),
            (
                "Срок сдачи отчёта: 10.02.2034.",
                ["Срок выполнения работ: 08.02.2034.", "Отчёт сдан 11.02.2034."],
                "conflict",
            ),
        ):
            with self.subTest(plan=plan):
                (item,) = self.deadlines(tasks, [plan], facts)
                self.assertEqual(item["verdict"], verdict)
                self.assertEqual(item["evidence"], ["report:2"])

    def test_no_assignment_of_anonymous_completion_to_one_of_several_jobs(self):
        for tasks, plan, facts in (
            (
                ["Задача: Сборка", "Задача: Покраска"],
                ["Завершить сборку к 14.06.2033."],
                ["Работа выполнена 17.06.2033."],
            ),
            (
                ["Задача № 22: Сборка", "Задача № 31: Покраска"],
                ["Завершить покраску к 28.09.2032."],
                ["Работа выполнена 25.09.2032."],
            ),
            (
                [],
                ["Завершить сборку к 14.06.2033.", "Завершить покраску к 19.06.2033."],
                ["Работы выполнены 17.06.2033."],
            ),
            (
                [],
                ["Завершить сборку к 14.06.2033."],
                ["Работа выполнена 13.06.2033.", "Работа выполнена 15.06.2033."],
            ),
            (
                [],
                ["Завершить сборку к 14.06.2033."],
                ["Задача: Окраска двери. Работа выполнена 15.06.2033."],
            ),
        ):
            with self.subTest(tasks=tasks, plan=plan, facts=facts):
                (item,) = self.deadlines(tasks, plan, facts)
                self.assertEqual(item["verdict"], "manual")

    def test_unnumbered_task_does_not_hide_submission_date(self):
        for task in ("Задача: Проверить крепления", "Техническое задание: Сборка", ""):
            for actual, verdict in (
                ("Дата фактической сдачи отчёта: 2032-04-15", "covered"),
                ("Отчёт передан 17 апреля 2032 года.", "conflict"),
                ("Работы выполнены 19.04.2032.", "manual"),
                ("Отчёт сдан 14.04.2032 или 18.04.2032.", "manual"),
                ("Акт сдан 16.04.2032.", "manual"),
            ):
                with self.subTest(task=task, actual=actual):
                    (comparison,) = self.deadlines(
                        [task], ["Срок сдачи отчёта: 15.04.2032"], [actual]
                    )
                    self.assertEqual(comparison["verdict"], verdict)
                    self.assertEqual(comparison["source"], "specification:1")
                    self.assertEqual(comparison["evidence"], ["report:1"])

    def test_work_deadline_is_not_a_submission_deadline(self):
        result = run_rules(
            {
                "application": document(
                    "application", "Задача: Сборка", "Срок выполнения работ: 23.05.2031"
                ),
                "report": document("report", "Отчёт сдан 26.05.2031."),
            }
        )
        self.assertEqual(result["coverage"]["by_code"]["task_deadline"], {"manual": 1})
