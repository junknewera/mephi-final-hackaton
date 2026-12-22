import unittest

from auditor.documents import Document, Fragment
from auditor.rules import Result, check_budget, run_rules
from auditor.rules_costs import check_costs


def narrative(role, *texts):
    return Document(
        role,
        role,
        [
            Fragment(f"{role}:{i}", f"пункт {i}", text)
            for i, text in enumerate(texts, 1)
        ],
    )


def estimate(*rows, header=("Наименование работ", "Часы", "Ставка, руб./ч", "Сумма, руб.")):
    parts = []
    for i, row in enumerate((header, *rows), 1):
        cells = [
            Fragment(f"budget:{i}:{col}{i}", f"лист «Свод», {col}{i}", str(value))
            for col, value in zip("ABCD", row, strict=True)
            if value is not None
        ]
        parts.append(
            Fragment(f"budget:{i}", f"лист «Свод», строка {i}", "", cells=cells)
        )
    return Document("budget", "Расчёт.xlsx", parts)


def audit(budget, **sources):
    docs = {
        "budget": budget,
        **{role: narrative(role, *texts) for role, texts in sources.items()},
    }
    result = Result(docs)
    check_costs(result, check_budget(result, budget), docs)
    return result.finish()


class CostFieldTests(unittest.TestCase):
    def setUp(self):
        self.budget = estimate(
            ("Промывка каналов и окраска корпуса", 5, 720, 3600),
            ("Проверка клапанов", 3, 480, 1440),
            ("Итого", 8, None, 5040),
        )

    def test_short_work_caption_needs_independent_hours_and_unique_row(self):
        long = ("Обогрев помещения перед приёмкой", 7, 1260, 8820)
        other = ("Осмотр ворот", 3, 560, 1680)
        for rows in ((long, other), (other, long)):
            budget = estimate(*rows)
            index = rows.index(long) + 2
            for rate in (1260, 1070, 560):
                first = f"7 часов обогрева по {rate} рублей за час"
                last = "3 ч осмотра ворот по 560 руб./ч"
                for parts in ((first, last), (last, first)):
                    with self.subTest(parts=parts, index=index):
                        result = audit(budget, application=[" и ".join(parts)])
                        checks = result["coverage"]["by_code"]
                        self.assertEqual(checks.get("task_hours"), {"passed": 2})
                        if rate == 1260:
                            self.assertFalse(result["findings"])
                            self.assertEqual(checks["task_rate"], {"passed": 2})
                        else:
                            (issue,) = result["findings"]
                            self.assertEqual(issue["code"], "task_rate")
                            self.assertEqual(issue["calculation"]["delta"], f"{7 * (1260 - rate)}.00")
                            self.assertIn(f"budget:{index}:C{index}", issue["sources"])
                            self.assertIn("application:1", issue["sources"])

    def test_short_work_ambiguity_quotes_pair_and_all_possible_titles(self):
        first = ("Лакировка двери", 6, 730, 4380)
        second = ("Лакировка рамы", 3, 550, 1650)
        last = ("Грунтование", 2, 360, 720)
        for rows in ((first, last, second), (second, last, first), (second, last)):
            for parts in (
                ("6 часов лакировки по 730 руб./ч", "2 часа грунтования по 360 руб./ч"),
                ("Грунтование 2 ч по 360 руб./ч", "Лакировка - 6 часов по 730 руб./ч"),
            ):
                with self.subTest(rows=rows, parts=parts):
                    result = audit(estimate(*rows), report=[" и ".join(parts)])
                    (issue,) = result["findings"]
                    self.assertEqual((issue["type"], issue["code"]), ("manual", "cost_binding"))
                    self.assertEqual(result["coverage"]["by_code"]["task_rate"], {"passed": 1})
                    for title, _, _, _ in rows:
                        self.assertEqual(title in issue["explanation"], title != last[0])
                    self.assertIn("730", issue["explanation"])
                    self.assertIn("6 ч", issue["explanation"])
                    self.assertNotIn("calculation", issue)
                    self.assertNotIn("budget:3:A3", issue["sources"])

    def test_date_or_word_after_a_tariff_starts_an_independent_sentence(self):
        budget = estimate(("Гравировка эмблем на металле", 6, 845, 5070), ("Наладка станка", 2, 635, 1270))
        for start in ("13 и 16 марта", "Позже", "25.11.2032"):
            for rate in (845, 815):
                with self.subTest(start=start, rate=rate):
                    report = f"На гравировку затрачено 6 часов по ставке {rate} руб./ч. {start} проведена наладка станка."
                    result = audit(budget, report=[report])
                    self.assertEqual(result["coverage"]["by_code"].get("task_hours"), {"passed": 1})
                    self.assertFalse(any(c["source"].startswith("budget:3:") for c in result["comparisons"]))
                    if rate == 845:
                        self.assertFalse(result["findings"])
                        self.assertEqual(result["coverage"]["by_code"]["task_rate"], {"passed": 1})
                    else:
                        (issue,) = result["findings"]
                        self.assertEqual(issue["calculation"]["delta"], "180.00")
                        self.assertIn("budget:2:C2", issue["sources"])

    def test_unmatched_tariff_is_traced_without_charging_it_to_another_job(self):
        matched = "3 ч проверки клапанов по 480 руб./ч"
        other = "6 часов испытаний проводки по 720 руб./ч"
        for texts in ((matched, other), (other, matched), (other + " и " + matched,)):
            with self.subTest(texts=texts):
                result = audit(self.budget, report=texts)
                self.assertEqual(result["coverage"]["by_code"]["task_hours"], {"passed": 1})
                self.assertEqual(result["coverage"]["by_code"]["task_rate"], {"passed": 1})
                (unbound,) = [c for c in result["comparisons"] if c["code"] == "cost_binding"]
                self.assertEqual(unbound["verdict"], "manual")
                self.assertIn("6 часов", unbound["explanation"])
                self.assertIn("720", unbound["explanation"])
                self.assertNotIn("budget:", unbound["source"])
                self.assertFalse(result["findings"])

    def test_line_break_before_a_left_caption_and_inside_a_caption(self):
        long = ("Обмер помещения по периметру", 9, 430, 3870)
        other = ("Подготовка плана", 2, 310, 620)
        first = "Обмер - 9 ч по 460 рублей в час"
        second = "Подготовка плана - 2 ч по 310 руб./ч"
        for parts in ((first, second), (second, first)):
            for text in ("\n".join(parts), " и ".join(parts).replace("плана", "\nплана")):
                with self.subTest(text=text):
                    result = audit(estimate(long, other), report=[text])
                    self.assertEqual(result["coverage"]["by_code"].get("task_hours"), {"passed": 2})
                    (issue,) = result["findings"]
                    self.assertEqual(issue["code"], "task_rate")
                    self.assertEqual(issue["calculation"]["delta"], "-270.00")

    def test_document_wide_amount_with_a_predicate_is_not_a_line_price(self):
        partial = "За одну операцию к оплате предъявлено 610 рублей."
        for pattern in (
            "Итоговая стоимость оказанных услуг по договору составила {} руб.",
            "После сдачи итоговая сумма работ по заявке составила {} рублей.",
            "За весь объём выполненных работ к оплате предъявлено {} руб.",
            "К оплате за весь объём работ предъявлено {} рублей.",
        ):
            for value, status in (("5 040", "passed"), ("5 120,75", "failed")):
                total = pattern.format(value)
                for order in ((partial, total), (total, partial)):
                    with self.subTest(order=order):
                        result = run_rules({"budget": self.budget, "report": narrative("report", *order)})
                        self.assertEqual(result["coverage"]["by_code"]["report_total"], {status: 1})
                        (calc,) = [c for c in result["calculations"] if c["code"] == "report_total"]
                        self.assertEqual(calc["computed"], "5040.00")
                        self.assertEqual(calc["delta"], "0.00" if status == "passed" else "80.75")
                        self.assertEqual(calc["sources"], ["budget:4:D4", f"report:{order.index(total) + 1}"])
        for text in (
            partial, "Полная стоимость одной операции составила 5 020 рублей.",
            "Итоговая стоимость работ по этапу составила 5 120 руб.",
            "К оплате за часть выполненных работ предъявлено 3 110 руб.",
            "За весь объём работ к оплате предъявлено 680 руб./ч.",
            "За весь объём работ к оплате предъявлено 680 руб. в час.",
            "За весь объём работ к оплате предъявлено 680 руб. за операцию.",
            "За весь объём работ к оплате предъявлено 680 руб. из расчёта на час.",
            "За весь объём работ к оплате предъявлено 680 руб. (частичная оплата).",
        ):
            with self.subTest(text=text):
                result = run_rules({"budget": self.budget, "report": narrative("report", text)})
                self.assertFalse(any(c["code"] == "report_total" for c in result["calculations"]))

    def test_extended_totals_keep_kopecks_and_do_not_pick_between_claims(self):
        total = "Итоговая стоимость работ по договору составила 5040 руб. 75 коп."
        other = "К оплате за весь объём работ предъявлено 5040 рублей."
        result = run_rules({"budget": self.budget, "report": narrative("report", total)})
        (calc,) = [c for c in result["calculations"] if c["code"] == "report_total"]
        self.assertEqual(calc["delta"], "0.75")
        for order in ((total, other), (other, total)):
            with self.subTest(order=order):
                result = run_rules({"budget": self.budget, "report": narrative("report", *order)})
                self.assertEqual(result["coverage"]["by_code"]["report_total"], {"manual": 1})
                (issue,) = [f for f in result["findings"] if f["code"] == "report_total"]
                self.assertTrue({"report:1", "report:2"} <= set(issue["sources"]))

    def test_explicit_total_is_independent_of_missing_tariff_and_subtotals(self):
        cases = (
            estimate(
                ("Обрезка", "шт.", 20, 2610),
                ("Фрезеровка", "шт.", 40, 1200),
                ("Итого", None, None, 3810),
                header=("Наименование работ", "Единица измерения", "Объём", "Сумма, руб."),
            ),
            estimate(
                ("Обрезка", 3, 870, 2610),
                ("Итого по разделу", None, None, 2610),
                ("Фрезеровка", 2, 600, 1200),
                ("Всего", None, None, 3810),
            ),
        )
        for budget in cases:
            for value in (3810, 3820):
                with self.subTest(rows=len(budget.fragments), value=value):
                    report = narrative("report", f"Итоговая стоимость работ по договору составила {value} руб.")
                    result = run_rules({"budget": budget, "report": report})
                    (calc,) = [c for c in result["calculations"] if c["code"] == "report_total"]
                    self.assertEqual(calc["computed"], "3810.00")
                    self.assertEqual(calc["delta"], f"{value - 3810}.00")
                    self.assertNotIn("task_rate", result["coverage"]["by_code"])

    def test_extended_total_without_a_grand_total_uses_only_complete_positions(self):
        report = narrative("report", "За весь объём услуг к оплате предъявлено 2 920 рублей.")
        for amount in (1200, 1230):
            with self.subTest(amount=amount):
                budget = estimate(("Перевозка", 2, 860, 1720), ("Разгрузка", 3, 400, amount))
                result = run_rules({"budget": budget, "report": report})
                comparisons = [c for c in result["calculations"] if c["code"] == "report_total"]
                if amount == 1200:
                    (calc,) = comparisons
                    self.assertEqual(calc["computed"], "2920.00")
                    self.assertEqual(calc["matches"], True)
                else:
                    self.assertFalse(comparisons)

    def test_coordinated_name_and_paid_hours_are_one_cross_document_conflict(self):
        docs = {
            "budget": self.budget,
            "application": narrative(
                "application",
                "Проверка клапанов — 3 часа по 480 руб./ч.",
                "Промывка и окраска корпуса — 4 часа по 720 руб./ч.",
            ),
            "specification": narrative(
                "specification",
                "На промывку и окраску корпуса выделено 4 чел.-ч.",
                "Всего оплачивается 7 часов.",
            ),
            "report": narrative(
                "report",
                "Промывка и окраска корпуса. Отработано 4 часа. Ставка 720 руб./ч.",
                "Проверка клапанов выполнена за 3 часа.",
            ),
        }
        result = run_rules(docs)
        for code, count in (
            ("budget_product", 2),
            ("budget_total", 1),
            ("budget_hours", 1),
        ):
            self.assertEqual(result["coverage"]["by_code"][code], {"passed": count})
        (issue,) = [
            f
            for f in result["findings"]
            if f["code"] in {"task_hours", "task_rate", "cost_hours", "cost_binding"}
        ]
        self.assertEqual((issue["type"], issue["code"]), ("conflict", "task_hours"))
        self.assertTrue(
            {
                "application:2",
                "specification:1",
                "report:1",
                "budget:2:A2",
                "budget:2:B2",
                "budget:2:C2",
                "budget:2:D2",
            }
            <= set(issue["sources"])
        )
        self.assertEqual(issue["calculation"]["computed"], "2880.00")
        self.assertEqual(issue["calculation"]["delta"], "720.00")
        self.assertIn("4 320,00", issue["explanation"])
        self.assertIn("budget:4:D4", issue["sources"])

    def test_several_jobs_in_one_sentence_do_not_trade_hours_or_rates(self):
        for separator in (", ", " и ", "; "):
            with self.subTest(separator=separator):
                first = "Проверка клапанов — 3 ч по 480 руб./ч"
                last = "промывка и окраска корпуса — 4,5 ч по ставке 720 руб./ч"
                result = audit(self.budget, report=[first + separator + last])
                (issue,) = result["findings"]
                self.assertEqual(issue["code"], "task_hours")
                self.assertEqual(issue["calculation"]["delta"], "360.00")
                self.assertEqual(
                    result["coverage"]["by_code"]["task_rate"], {"passed": 2}
                )
                agreed = audit(
                    self.budget, report=[last.replace("4,5", "5") + separator + first]
                )
                self.assertFalse(agreed["findings"])
                self.assertEqual(
                    agreed["coverage"]["by_code"]["task_hours"], {"passed": 2}
                )

    def test_tariff_pairs_with_names_on_either_side_keep_their_own_values(self):
        budget = estimate(
            ("Гравировка", 6, 845, 5070),
            ("Наладка станка", 2, 635, 1270),
            ("Итого", 8, None, 6340),
        )
        for rate, delta in ((845, 0), (765, 480), (935, -540), (635, 1260)):
            for other in ("2 часа наладки станка", "Наладка станка - 2 часа"):
                first = f"6 часов гравировки по {rate} рублей в час"
                second = f"{other} по 635 руб. за час"
                for parts in ((first, second), (second, first)):
                    text = " и ".join(parts)
                    with self.subTest(text=text):
                        result = audit(budget, report=[text])
                        checks = result["coverage"]["by_code"]
                        self.assertEqual(checks.get("task_hours"), {"passed": 2})
                        self.assertEqual(checks["budget_product"], {"passed": 2})
                        if not delta:
                            self.assertFalse(result["findings"])
                            self.assertEqual(checks["task_rate"], {"passed": 2})
                            continue
                        (issue,) = result["findings"]
                        self.assertEqual(issue["code"], "task_rate")
                        self.assertEqual(checks["task_rate"], {"passed": 1, "failed": 1})
                        calc = issue["calculation"]
                        self.assertEqual(calc["operands"], ["6", f"{rate}.00"])
                        self.assertEqual(calc["delta"], f"{delta}.00")
                        self.assertEqual(calc["computed"], f"{rate * 6}.00")
                        self.assertIn("условн", calc["label"].lower())
                        direction = "больше" if delta > 0 else "меньше"
                        self.assertIn(f"В смете {direction}", issue["explanation"])
                        self.assertTrue(
                            {"budget:2:A2", "budget:2:C2", "budget:2:D2", "report:1"}
                            <= set(issue["sources"])
                        )
                        self.assertFalse(any(s.startswith("budget:3:") for s in issue["sources"]))

    def test_foreign_action_with_the_same_object_and_tariff_is_not_a_match(self):
        rows = (("Очистить трубу", 7, 515, 3605), ("Проверить трубу", 3, 425, 1275))
        for budget in (estimate(*rows), estimate(rows[1])):
            for rate in (515, 425):
                other = f"5 ч на замену трубы по {rate} руб./ч"
                matched = "Проверить трубу - 3 ч по 425 руб./ч"
                for parts in ((other, matched), (matched, other)):
                    with self.subTest(parts=parts, rows=len(budget.fragments)):
                        result = audit(budget, report=[", ".join(parts)])
                        self.assertFalse(result["findings"])
                        for code in ("task_hours", "task_rate"):
                            self.assertEqual(result["coverage"]["by_code"].get(code), {"passed": 1})

    def test_genitive_of_a_work_name_is_checked_before_tariff_selection(self):
        budget = estimate(("Простой", 7, 455, 3185), ("Обогрев зала", 3, 680, 2040))
        for rate in (455, 680):
            first = f"7 часов простоя по {rate} руб./ч"
            second = "3 часа обогрева зала по 680 руб./ч"
            for parts in ((first, second), (second, first)):
                with self.subTest(parts=parts):
                    result = audit(budget, report=[" и ".join(parts)])
                    self.assertEqual(result["coverage"]["by_code"].get("task_hours"), {"passed": 2})
                    if rate == 455:
                        self.assertFalse(result["findings"])
                        self.assertEqual(result["coverage"]["by_code"]["task_rate"], {"passed": 2})
                    else:
                        (issue,) = result["findings"]
                        self.assertEqual(issue["code"], "task_rate")
                        self.assertEqual(issue["calculation"]["delta"], "-1575.00")
                        self.assertIn("budget:2:C2", issue["sources"])
                        self.assertNotIn("budget:3:C3", issue["sources"])

    def test_two_actions_and_an_internal_conjunction_are_not_pair_separators(self):
        first = "4,5 часа на промывку и окраску корпуса по ставке 720 руб./ч"
        second = "3 ч. проверки клапанов по 480 руб./ч"
        for parts in ((first, second), (second, first)):
            with self.subTest(parts=parts):
                result = audit(self.budget, application=[" и ".join(parts)])
                (issue,) = result["findings"]
                self.assertEqual(issue["code"], "task_hours")
                self.assertEqual(issue["calculation"]["delta"], "360.00")
                self.assertIn("budget:2:B2", issue["sources"])
                self.assertNotIn("budget:3:B3", issue["sources"])
                self.assertEqual(result["coverage"]["by_code"]["task_rate"], {"passed": 2})

    def test_shared_caption_with_a_unique_rate_still_needs_a_job(self):
        budget = estimate(("Разметка", 3, 590, 1770), ("Обточка", 5, 670, 3350))
        for text in (
            "Разметка и обточка - 3 ч по 590 руб./ч",
            "3 часа обточки и разметки по 590 руб./ч",
        ):
            with self.subTest(text=text):
                result = audit(budget, specification=[text])
                (issue,) = result["findings"]
                self.assertEqual((issue["type"], issue["code"]), ("manual", "cost_binding"))
                self.assertTrue(
                    {"specification:1", "budget:2:A2", "budget:3:A3"} <= set(issue["sources"])
                )
                self.assertNotIn("calculation", issue)
                self.assertNotIn("task_hours", result["coverage"]["by_code"])

    def test_shortened_titles_do_not_use_the_rate_to_choose_a_different_job(self):
        budget = estimate(
            ("Шлифовка корпуса и разметка крышки", 2, 610, 1220),
            ("Шлифовка вала и разметка крышки", 5, 420, 2100),
        )
        for caption, status in (
            ("шлифовки и разметки крышки", "manual"),
            ("шлифовки корпуса и разметки крышки", "conflict"),
        ):
            result = audit(budget, report=[f"3 часа {caption} по 610 руб./ч"])
            (issue,) = result["findings"]
            self.assertEqual(issue["type"], status)
            self.assertEqual("budget:3:A3" in issue["sources"], status == "manual")

    def test_sentence_and_line_boundaries_keep_both_tariffs(self):
        first = "3 ч проверки клапанов по 510 р. в час"
        second = "5 ч промывки и окраски корпуса по 670 руб./ч"
        for separator in (". ", "\n", " + "):
            for parts in ((first, second), (second, first)):
                with self.subTest(separator=separator, parts=parts):
                    result = audit(self.budget, report=[separator.join(parts)])
                    self.assertEqual(result["coverage"]["by_code"].get("task_hours"), {"passed": 2})
                    deltas = {
                        issue["calculation"]["sources"][-1]: issue["calculation"]["delta"]
                        for issue in result["findings"]
                    }
                    self.assertEqual(deltas, {"budget:2:D2": "250.00", "budget:3:D3": "-90.00"})

    def test_unlabeled_neighbor_cannot_continue_a_complete_pair(self):
        known = "3 часа проверки клапанов по 490 руб./ч"
        unknown = "6 часов по 720 руб./ч"
        for parts in ((known, unknown), (unknown, known)):
            with self.subTest(parts=parts):
                result = audit(self.budget, report=[" и ".join(parts)])
                self.assertEqual(result["coverage"]["by_code"].get("task_hours"), {"passed": 1})
                self.assertEqual(result["coverage"]["by_code"].get("cost_binding"), {"manual": 1})
                (issue,) = [f for f in result["findings"] if f["type"] == "conflict"]
                self.assertEqual(issue["code"], "task_rate")
                self.assertEqual(issue["calculation"]["delta"], "-30.00")

    def test_rates_alone_do_not_identify_two_jobs_without_a_declared_breakdown(self):
        first = "3 ч по 720 руб./ч"
        second = "5 ч по 480 руб./ч"
        for prefix in ("", "Проверка клапанов - "):
            for parts in ((first, second), (second, first)):
                with self.subTest(prefix=prefix, parts=parts):
                    result = audit(self.budget, report=[prefix + " и ".join(parts)])
                    (issue,) = result["findings"]
                    self.assertEqual((issue["type"], issue["code"]), ("manual", "cost_binding"))
                    self.assertNotIn("calculation", issue)
                    self.assertNotIn("task_hours", result["coverage"]["by_code"])

    def test_conditional_rate_and_report_total_must_have_the_same_direction(self):
        budget = estimate(
            ("Разметка", 5, 530, 2650),
            ("Полировка", 2, 350, 700),
            ("Итого", 7, None, 3350),
        )
        for rate, total, count in ((350, 3100, 1), (350, 3600, 2), (400, 3100, 3)):
            with self.subTest(rate=rate, total=total):
                result = run_rules({
                    "budget": budget,
                    "report": narrative(
                        "report",
                        f"2 часа полировки по {rate} руб./ч и 5 часов разметки по 480 руб./ч.",
                        f"Итого: {total} руб.",
                    ),
                })
                codes = {"task_rate", "report_total"}
                issues = [f for f in result["findings"] if f["code"] in codes]
                self.assertEqual(len(issues), count)
                operations = [c for c in result["calculations"] if c["code"] in codes]
                self.assertEqual({c["operation"] for c in operations}, {"equal", "product"})
                self.assertEqual(len(operations), 2 if rate == 350 else 3)
                if count == 1:
                    self.assertTrue({"budget:2:C2", "report:1", "report:2"} <= set(issues[0]["sources"]))
                    self.assertIn("условн", issues[0]["explanation"].lower())

    def test_multiple_tariffs_require_an_unambiguous_allocation(self):
        budget = estimate(("Сборка", 4, 810, 3240), ("Сборка", 3, 640, 1920))
        result = audit(budget, specification=["Сборка — 2 часа по тарифу 640 руб./ч."])
        (issue,) = result["findings"]
        self.assertIn("budget:3:B3", issue["sources"])
        self.assertNotIn("budget:2:B2", issue["sources"])
        self.assertEqual(issue["calculation"]["computed"], "1280.00")
        for other_rate in (640, 810):
            with self.subTest(other_rate=other_rate):
                repeat = estimate(
                    ("Сборка", 4, other_rate, 4 * other_rate),
                    ("Сборка", 3, other_rate, 3 * other_rate),
                )
                unresolved = audit(
                    repeat, report=[f"Сборка — 2 часа по {other_rate} руб./ч."]
                )
                (manual,) = unresolved["findings"]
                self.assertEqual(manual["type"], "manual")
                self.assertTrue(
                    {"budget:2:B2", "budget:3:B3", "report:1"} <= set(manual["sources"])
                )

    def test_explicit_summary_covers_the_hourly_rows_without_guessing_a_rate(self):
        result = audit(self.budget, report=["Всего оплачиваемых часов: 7."])
        (issue,) = result["findings"]
        self.assertEqual(issue["code"], "cost_hours")
        self.assertTrue(
            {"budget:2:B2", "budget:3:B3", "report:1"} <= set(issue["sources"])
        )
        self.assertNotIn("calculation", issue)
        self.assertIn("ставк", issue["explanation"].lower())
        self.assertFalse(audit(self.budget, report=["Всего оплачено 8 ч."])["findings"])

    def test_summary_is_scoped_to_compatible_rows(self):
        budget = estimate(
            ("Комплектование", 3, 315, 945),
            ("Сушка", 8, 460, 3680),
            ("Комплектование", 4, 540, 2160),
        )
        (issue,) = audit(budget, report=["Комплектование — всего 6 часов."])["findings"]
        self.assertEqual(issue["code"], "cost_hours")
        self.assertTrue(
            {"budget:2:B2", "budget:4:B4", "report:1"} <= set(issue["sources"])
        )
        self.assertNotIn("budget:3:B3", issue["sources"])
        self.assertNotIn("calculation", issue)
        (manual,) = audit(budget, report=["Комплектование — 2 часа."])["findings"]
        self.assertEqual(manual["type"], "manual")

    def test_shared_rate_does_not_authorize_two_guesses(self):
        budget = estimate(("Доставка", 4, 210, 840), ("Разгрузка", 3, 210, 630))
        (issue,) = audit(
            budget,
            report=["Всего оплачено 6 часов: 2 ч по 210 руб./ч и 4 ч по 210 руб./ч."],
        )["findings"]
        self.assertNotIn(issue["code"], {"task_rate", "task_hours"})
        self.assertTrue({"budget:2:B2", "budget:3:B3"} <= set(issue["sources"]))

    def test_wrong_multiplication_is_not_a_second_price_adjustment(self):
        budget = estimate(("Копирование", 7, 730, 5100), ("Переплёт", 3, 425, 1275))
        result = audit(
            budget, specification=["Копирование — 5 часов по 730 рублей за час."]
        )
        issues = {f["code"]: f for f in result["findings"]}
        self.assertEqual(set(issues), {"budget_product", "task_hours"})
        self.assertEqual(issues["budget_product"]["calculation"]["delta"], "-10.00")
        self.assertNotIn("calculation", issues["task_hours"])

    def test_same_document_total_and_its_line_explain_one_difference(self):
        for total, count in (("4 320", 1), ("4 319", 2)):
            with self.subTest(total=total):
                result = run_rules(
                    {
                        "budget": self.budget,
                        "report": narrative(
                            "report",
                            "Промывка и окраска корпуса — 4 часа по 720 руб./ч.",
                            "Проверка клапанов — 3 часа по 480 руб./ч.",
                            f"Итого: {total} руб.",
                        ),
                    }
                )
                issues = [
                    f
                    for f in result["findings"]
                    if f["code"] in {"task_hours", "report_total"}
                ]
                self.assertEqual(len(issues), count)
                if count == 1:
                    self.assertTrue(
                        {
                            "budget:2:B2",
                            "budget:2:C2",
                            "budget:2:D2",
                            "budget:4:D4",
                            "report:1",
                            "report:3",
                        }
                        <= set(issues[0]["sources"])
                    )
                    self.assertIn("Промывка", issues[0]["explanation"])
                self.assertEqual(
                    result["coverage"]["by_code"]["task_hours"]["failed"], 1
                )

    def test_paid_breakdown_reconciles_all_tariffs_regardless_of_order(self):
        for text in (
            "К оплате 7 часов: 3 ч по 480 руб./ч и 4 ч по 720 руб./ч.",
            "Всего 7 оплачиваемых часов: 4 ч × 720 руб. + 3 ч × 480 руб.",
            "Предусмотрено 3 ч по 480 руб./ч и 4 ч по 720 руб./ч.",
        ):
            with self.subTest(text=text):
                (issue,) = audit(self.budget, application=[text])["findings"]
                self.assertEqual(issue["code"], "task_hours")
                self.assertIn("budget:2:B2", issue["sources"])
                self.assertEqual(issue["calculation"]["delta"], "720.00")

    def test_explicit_hours_and_amount_with_another_rate(self):
        for value in (
            "2,5 часа",
            "2.5ч",
            "2,5 человеко-часа",
            "2,5 оплачиваемых часа",
            "трудозатраты 2,5",
            "количество часов: 2,5",
        ):
            with self.subTest(value=value):
                result = audit(self.budget, report=[f"Проверка клапанов — {value}."])
                (issue,) = result["findings"]
                self.assertEqual(issue["calculation"]["computed"], "1200.00")
                self.assertIn("budget:3:D3", issue["sources"])
        result = audit(
            self.budget, specification=["Проверка клапанов — 3 часа по 530 руб./ч."]
        )
        (rate,) = result["findings"]
        self.assertEqual(rate["code"], "task_rate")
        self.assertEqual(rate["calculation"]["delta"], "-150.00")

    def test_foreign_rate_after_an_agreed_line_is_not_carried_back(self):
        result = audit(
            self.budget,
            report=["Проверка клапанов 3 часа, перевозка груза 6 ч по 1200 руб./ч."],
        )
        self.assertEqual(result["coverage"]["by_code"]["task_hours"], {"passed": 1})
        self.assertNotIn("task_rate", result["coverage"]["by_code"])
        self.assertFalse(result["findings"])

    def test_paid_work_survives_schedule_and_explicit_break(self):
        for text in (
            "Проверка клапанов с 08:15 до 14:45, перерыв на 1 час, оплачивается 4 ч.",
            "Проверка клапанов с 09:00 до 17:00. К оплате 4 часа.",
        ):
            with self.subTest(text=text):
                (issue,) = audit(self.budget, report=[text])["findings"]
                self.assertEqual(issue["calculation"]["computed"], "1920.00")
                self.assertIn("budget:3:B3", issue["sources"])
        ambiguous = audit(
            self.budget,
            report=["Проверка клапанов — 5 часов, включая перерыв на обед."],
        )
        (issue,) = ambiguous["findings"]
        self.assertEqual(issue["type"], "manual")
        self.assertIn("перерыв", issue["explanation"])
        self.assertNotIn("calculation", issue)

    def test_distinct_explicit_values_for_one_job_remain_unresolved(self):
        result = audit(
            self.budget,
            report=["Проверка клапанов: 3 часа.", "Проверка клапанов: 4 часа."],
        )
        (issue,) = result["findings"]
        self.assertEqual(issue["type"], "manual")
        self.assertTrue(
            {"budget:3:B3", "report:1", "report:2"} <= set(issue["sources"])
        )
        self.assertNotIn("calculation", issue)

    def test_clock_schedule_break_and_other_services_are_not_labor(self):
        for text in (
            "Проверка клапанов начнётся 17.04.2032 в 16:30 ч.",
            "Проверка клапанов с 9 часов до 16 часов, включая перерыв.",
            "Проверка клапанов с 09:00 до 17:00. Перерыв 1 час.",
            "Проверка клапанов с 09:00 до 17:00, перерыв на 1 час.",
            "Проверка клапанов пройдёт 18 мая в 13 часов.",
            "Проверка клапанов начнётся в 12 ч. 35 мин.",
            "Проверка клапанов до 17:00, обед с 13 до 14 ч.",
            "Проверка клапанов. Продолжительность мероприятия 9 часов с обедом.",
            "Проверка клапанов, занятие длилось 5 часов.",
            "Проверка клапанов: продолжительность занятия 5 часов.",
            "Промывка фильтров и окраска корпуса — 2 часа по 720 руб./ч.",
            "Проверка проводки — 2 ч по 480 руб./ч.",
            "Для доставки выделено 5 часов по 480 руб./ч.",
        ):
            with self.subTest(text=text):
                result = audit(self.budget, report=[text])
                self.assertFalse(result["findings"])
                self.assertFalse(result["comparisons"])
