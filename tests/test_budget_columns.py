import unittest

from auditor.documents import Document
from auditor.rules import run_rules
from auditor.rules_budget import read_budget
from auditor.table_formats import docx_table_rows, pdf_table_rows
from tests.test_rules import budget_row
from tests.test_table_formats import word_table


def estimate(*rows):
    return Document(
        "budget",
        "Затраты.xlsx",
        [
            budget_row(i, {k: v for k, v in zip("ABCDEFGHIJ", row) if v is not None})
            for i, row in enumerate(rows, 1)
        ],
    )


def check(doc):
    return read_budget(doc), run_rules({"budget": doc})


class BudgetColumnTests(unittest.TestCase):
    def test_numeric_name_candidate_is_an_index_only_across_consistent_rows(self):
        labels = ("Услуга", "Наименование позиции", "Ед.", "Объём", "Цена", "Сумма")
        for order in ("ABCDEF", "FBDAEC"):
            for other, status in ((84, "passed"), (83, "failed")):
                with self.subTest(order=order, other=other):
                    rows = (
                        labels,
                        (97, "Разметка поля", "зона", 4, 17, 68),
                        ("002", "Прополка", "грядка", 7, 12, other),
                        ("Итого", None, None, None, None, 152),
                    )
                    doc = estimate(
                        *[[row["ABCDEF".index(k)] for k in order] for row in rows]
                    )
                    budget, result = check(doc)
                    self.assertEqual(budget.columns["name"], "ABCDEF"[order.index("B")])
                    self.assertEqual(
                        [e.name for e in budget.entries], ["Разметка поля", "Прополка"]
                    )
                    checks = result["coverage"]["by_code"]
                    self.assertEqual(checks["budget_total"], {status: 1})
                    self.assertEqual(
                        checks["budget_product"],
                        {"passed": 2} if other == 84 else {"passed": 1, "failed": 1},
                    )

    def test_qualified_unit_heading_is_independent_of_its_text_values(self):
        for unit in (
            "Ед. изм. (по каталогу поставщика)",
            "Единица измерения, условное обозначение",
            "Ед. (для учёта выработки)",
        ):
            for order in ("ABCDE", "BEDAC"):
                with self.subTest(unit=unit, order=order):
                    rows = (
                        ("Обработка", unit, "Кол-во", "Сумма", "Расценка"),
                        ("Лощение", "прогон", 6, 66, 11),
                        ("Обрезка", "100 листов", 3, 29, 9),
                        ("Всего", None, None, 93, None),
                    )
                    doc = estimate(
                        *[[row["ABCDE".index(k)] for k in order] for row in rows]
                    )
                    budget, result = check(doc)
                    self.assertEqual(
                        [e.name for e in budget.entries], ["Лощение", "Обрезка"]
                    )
                    product, total = [
                        c for c in result["calculations"] if not c["matches"]
                    ]
                    self.assertEqual(product["delta"], "2.00")
                    self.assertEqual(total["delta"], "-2.00")
                    self.assertEqual(
                        total["sources"][0], doc.fragments[1].cells[order.index("D")].id
                    )

    def test_two_real_descriptions_only_allow_the_independent_total(self):
        for labels in (("Задача", "Работа"), ("Процесс", "Результат выпуска")):
            for total, status in ((195, "passed"), (191, "failed")):
                with self.subTest(labels=labels, total=total):
                    doc = estimate(
                        ("Цена", *labels, "Количество", "Сумма"),
                        (21, "Окраска", "Рамы", 5, 105),
                        (15, "Грунтовка", "Каркасы", 6, 90),
                        (None, None, "Итого", None, total),
                    )
                    budget, result = check(doc)
                    self.assertNotIn("name", budget.columns)
                    self.assertTrue(
                        all(e.name == e.row.location for e in budget.entries)
                    )
                    self.assertEqual(
                        result["coverage"]["by_code"]["budget_product"], {"manual": 2}
                    )
                    self.assertEqual(
                        result["coverage"]["by_code"]["budget_total"], {status: 1}
                    )
                    (calc,) = result["calculations"]
                    self.assertEqual(
                        calc["sources"], [f"budget:Работы-{i}:E{i}" for i in (2, 3, 4)]
                    )

    def test_caption_in_unit_column_is_kept_with_an_empty_name_cell(self):
        for blank in ("", None):
            doc = estimate(
                ("Ед. изм. (по норме)", "Операция", "Количество", "Цена", "Сумма"),
                ("цикл", "Прокат", 9, 6, 54),
                ("Всего", blank, None, None, 57),
            )
            budget, result = check(doc)
            self.assertEqual(len(budget.entries), 1)
            self.assertEqual(
                result["coverage"]["by_code"]["budget_total"], {"failed": 1}
            )

    def test_ambiguous_names_do_not_authorize_an_incomplete_or_adjusted_total(self):
        for extra in (
            ("Гибка", "Полоса", 2, 14, None),
            ("Итого по этапу", "Первая очередь", None, None, 28),
            ("Первая очередь", "НДС", None, None, 28),
            (None, None, 2, 14, 28),
            (("=A2", "7"), "Полоса", 2, 14, 28),
        ):
            with self.subTest(extra=extra):
                doc = estimate(
                    ("Задача", "Наименование", "Часы", "Цена", "Сумма"),
                    ("Вальцовка", "Лист", 3, 25, 75),
                    extra,
                    ("Итого", None, None, None, 103),
                )
                budget, result = check(doc)
                self.assertNotIn("name", budget.columns)
                self.assertEqual(
                    result["coverage"]["by_code"]["budget_total"], {"manual": 1}
                )
                self.assertFalse(result["calculations"])

    def test_numeric_index_needs_consistency_but_a_sum_does_not_depend_on_it(self):
        for marker, bound in (("19.00", True), ("Наладка", False), (None, False)):
            for reverse in (True, False):
                lines = [
                    ("017", "Шлифование", 15, 5, 75),
                    (marker, "Заточка", 4, 8, 32),
                ]
                if reverse:
                    lines.reverse()
                with self.subTest(marker=marker, reverse=reverse):
                    doc = estimate(
                        ("Задача", "Наименование работ", "Ставка", "Часы", "Сумма"),
                        *lines,
                        (None, "Всего", None, 13, 104),
                    )
                    budget, result = check(doc)
                    self.assertEqual("name" in budget.columns, bound)
                    self.assertEqual(
                        result["coverage"]["by_code"]["budget_product"],
                        {"passed": 2} if bound else {"manual": 2},
                    )
                    self.assertEqual(
                        result["coverage"]["by_code"]["budget_total"], {"failed": 1}
                    )

    def test_textual_units_and_reference_do_not_compete_with_count_or_name(self):
        for unit in ("Ед.", "Единица", "Единицы", "Ед. изм.", "Единица измерения"):
            for order in ("abcdef", "fdcbae", "bacedf"):
                with self.subTest(unit=unit, order=order):
                    rows = (
                        (
                            "ID позиции",
                            "Операция",
                            unit,
                            "Объём",
                            "Цена за единицу в рублях",
                            "Стоимость (в рублях)",
                        ),
                        ("М-57", "Печать карт", "лист", 7, "13,40", "93,80"),
                        ("М-58", "Сгибание", "шт.", 5, "12,20", 61),
                        (None, "Всего", None, None, None, "154,80"),
                    )
                    doc = estimate(
                        *[[row["abcdef".index(k)] for k in order] for row in rows]
                    )
                    result = run_rules({"budget": doc})
                    self.assertEqual(
                        result["coverage"]["by_code"]["budget_product"], {"passed": 2}
                    )
                    self.assertEqual(
                        result["coverage"]["by_code"]["budget_total"], {"passed": 1}
                    )
                    cell = doc.fragments[1].cells[order.index("f")]
                    cell.text = "91,80"
                    changes = {
                        f["code"]: f for f in run_rules({"budget": doc})["findings"]
                    }
                    source = doc.fragments[1].cells
                    self.assertEqual(
                        changes["budget_product"]["sources"],
                        [source[order.index(k)].id for k in "def"],
                    )
                    self.assertEqual(
                        changes["budget_product"]["calculation"]["delta"], "-2.00"
                    )
                    self.assertEqual(
                        changes["budget_total"]["calculation"]["delta"], "2.00"
                    )

    def test_office_tables_keep_each_amount_when_the_price_is_missing(self):
        rows = (
            ("Наименование", "Цена в руб.", "Объём", "Ед.", "Сумма в рублях"),
            ("Ламинация", "14", "8", "лист", "112"),
            ("Резка", "", "7", "м", "63"),
            ("Итого", "", "", "", "112"),
        )
        for prefix, fragments in (
            ("t4", docx_table_rows(word_table(*rows), "budget", 4)),
            (
                "p9",
                pdf_table_rows("\n".join("\t".join(row) for row in rows), "budget", 9),
            ),
        ):
            with self.subTest(prefix=prefix):
                result = run_rules({"budget": Document("budget", "Расходы", fragments)})
                checks = result["coverage"]["by_code"]
                self.assertEqual(checks["budget_product"], {"passed": 1, "manual": 1})
                self.assertEqual(checks["budget_total"], {"failed": 1})
                (total,) = [
                    c for c in result["calculations"] if c["code"] == "budget_total"
                ]
                self.assertEqual(
                    total["sources"], [f"budget:{prefix}:r{i}:E{i}" for i in (2, 3, 4)]
                )
                self.assertEqual(total["computed"], "175.00")

    def test_numeric_unit_heading_and_textual_unit_column_can_trade_places(self):
        for header, data in (
            (("Единиц", "Ед.", "Цена"), (8, "компл.", "27,50")),
            (("Единиц", "Ед.", "Цена"), ("компл.", 8, "27,50")),
            (("Единиц", "Количество", "Цена"), ("%", 8, "27,50")),
            (("Ед. изм.", "Количество", "Цена в рублях за единицу"), ("м", 8, "27,50")),
            (("Ед. изм.", "Количество в шт.", "Цена в руб."), ("шт.", 8, "27,50")),
            (("Единица", "Часы", "Ставка в рублях за час"), ("ч", 8, "27,50")),
        ):
            with self.subTest(header=header, data=data):
                doc = estimate(
                    ("№ п/п", "Вид обработки", *header, "Сумма в руб."),
                    (53, "Фрезеровка", *data, "220,00"),
                    (None, "Итого", None, None, None, 220),
                )
                budget, result = check(doc)
                self.assertEqual(
                    budget.columns["quantity"], "C" if data[0] == 8 else "D"
                )
                self.assertEqual(
                    result["coverage"]["by_code"]["budget_product"], {"passed": 1}
                )
                self.assertEqual(
                    result["coverage"]["by_code"]["budget_total"], {"passed": 1}
                )

    def test_text_unit_alone_does_not_make_an_id_the_quantity(self):
        doc = estimate(
            ("ID", "Работа", "Ед.", "Цена", "Сумма в руб."),
            (11, "Разметка", "м", 4, 44),
            (None, "Всего", None, None, 48),
        )
        budget, result = check(doc)
        self.assertNotIn("quantity", budget.columns)
        self.assertEqual(result["coverage"]["by_code"]["budget_product"], {"manual": 1})
        self.assertEqual(result["coverage"]["by_code"]["budget_total"], {"failed": 1})

    def test_numeric_cells_in_an_apparent_unit_column_prevent_column_selection(self):
        doc = estimate(
            ("Наименование", "Цена", "Ед.", "Количество", "Сумма"),
            ("Покрытие", 38, "м²", 7, 266),
            ("Сушка", 14, 8, 2, 28),
            ("Итого", None, None, None, 295),
        )
        budget, result = check(doc)
        self.assertNotIn("quantity", budget.columns)
        self.assertEqual(result["coverage"]["by_code"]["budget_product"], {"manual": 2})
        self.assertEqual(result["coverage"]["by_code"]["budget_total"], {"failed": 1})
        self.assertEqual(result["calculations"][0]["computed"], "294.00")

    def test_explicit_quantity_wins_over_a_text_profile_without_a_unit_vocabulary(self):
        labels = (
            "Внешний идентификатор",
            "Обработка",
            "Вид ед.",
            "Кол-во",
            "Цена",
            "Сумма",
        )
        lines = (
            ("ЮР-23", "Склейка", "100 отпечатков", "2,5", 36, 90),
            ("ЮР-24", "Настройка", "опытный цикл", 8, 12, 96),
            ("ЮР-25", "Нанесение", "м²/слой", 9, 15, 135),
            ("ЮР-26", "Приладка", 4, 3, 10, 30),
        )
        for body in (lines, lines[::-1]):
            for order in ("ABCDEF", "DCEFBA"):
                with self.subTest(order=order, first=body[0][0]):
                    doc = estimate(
                        *[
                            [row["ABCDEF".index(k)] for k in order]
                            for row in (
                                labels,
                                *body,
                                (None, "Всего", None, None, None, 350),
                            )
                        ]
                    )
                    budget, result = check(doc)
                    self.assertEqual(
                        [e.name for e in budget.entries], [r[1] for r in body]
                    )
                    self.assertEqual(
                        budget.columns["quantity"], "ABCDEF"[order.index("D")]
                    )
                    self.assertEqual(
                        result["coverage"]["by_code"]["budget_product"],
                        {"passed": 3, "manual": 1},
                    )
                    self.assertEqual(
                        result["coverage"]["by_code"]["budget_total"], {"failed": 1}
                    )

    def test_numeric_quantity_totals_cannot_suppress_an_independent_sum(self):
        for total, status in ((77, "passed"), (80, "failed")):
            doc = estimate(
                ("Количество", "Сумма", "Работа", "Объём", "Цена"),
                (7, 42, "Сварка", 3, 14),
                (5, 35, "Мойка", 7, 5),
                (12, total, "Всего", 10, None),
            )
            _, result = check(doc)
            self.assertEqual(
                result["coverage"]["by_code"]["budget_product"], {"manual": 2}
            )
            self.assertEqual(result["coverage"]["by_code"]["budget_total"], {status: 1})
            self.assertEqual(result["calculations"][0]["operands"], ["42.00", "35.00"])

    def test_only_a_consistent_code_column_can_be_removed_from_possible_names(self):
        labels = ("Группа", "Маркировка", "Сумма", "Ед.", "Объём", "Цена")
        for marker, ok in (("Ш-081", True), ("Высокий", False)):
            doc = estimate(
                labels,
                ("Планирование", "Ш-080", 110, "10 карт", "5", 22),
                ("Доставка", marker, 33, "выезд", "3", 11),
                ("Итого", None, 143, None, None, None),
            )
            budget, result = check(doc)
            if ok:
                self.assertEqual(
                    [e.name for e in budget.entries], ["Планирование", "Доставка"]
                )
                self.assertEqual(
                    result["coverage"]["by_code"]["budget_product"], {"passed": 2}
                )
            else:
                self.assertEqual(
                    result["coverage"]["by_code"]["budget_product"], {"manual": 1}
                )
                self.assertFalse(result["calculations"])

    def test_sum_formula_requires_the_complete_amount_range_even_without_a_rate(self):
        for formula, status in (
            ("=SUM(C2:C3)", "passed"),
            ("=SUM(C2:C2)", "manual"),
            ("=SUM(B2:B3)", "manual"),
        ):
            doc = estimate(
                ("Наименование", "Количество", "Сумма в рублях"),
                ("Вёрстка", 8, 320),
                ("Печать", 5, 90),
                ("Итог", None, (formula, "410")),
            )
            _, result = check(doc)
            self.assertEqual(
                result["coverage"]["by_code"]["budget_product"], {"manual": 2}
            )
            self.assertEqual(result["coverage"]["by_code"]["budget_total"], {status: 1})

    def test_unavailable_operand_never_chooses_a_number_by_arithmetic(self):
        for headers, data in (
            (("Количество", "Ед.", "Цена"), (9, 3, 22)),
            (("Объём", "Часы", "Цена"), (9, 3, 22)),
            (("Ставка", "Количество", "Тариф"), (9, 3, 22)),
            (("Кол-во", "Код"), (3, 22)),
            (("Код", "Цена"), (3, 22)),
            (("Код",), (66,)),
        ):
            for total, status in ((66, "passed"), (27, "failed")):
                with self.subTest(headers=headers, total=total):
                    doc = estimate(
                        ("Сумма", *headers, "Работа"),
                        (66, *data, "Лазерная разметка"),
                        (total, *([None] * len(headers)), "Итого"),
                    )
                    budget, result = check(doc)
                    checks = result["coverage"]["by_code"]
                    self.assertEqual(checks["budget_product"], {"manual": 1})
                    self.assertEqual(checks["budget_total"], {status: 1})
                    self.assertEqual(
                        result["calculations"][0]["sources"],
                        ["budget:Работы-2:A2", "budget:Работы-3:A3"],
                    )
                    self.assertFalse(
                        budget.entries[0].quantity and budget.entries[0].price
                    )

    def test_no_partial_or_double_counting(self):
        header = ("Работа", "Ед.", "Количество", "Цена", "Сумма")
        first = ("Перфорация", "м", 9, 12, 108)
        last = ("Итого", None, None, None, 108)
        for extra in (
            ("Полировка", "м", 5, 23, None),
            ("Полировка", "м", 5, None, ("=B3*C3", "0")),
            ("Промежуточный итог", None, None, None, 108),
            ("Итого по этапу", None, 9, None, 108),
            ("НДС", None, None, None, 0),
            (None, None, None, None, 0),
            last,
        ):
            with self.subTest(extra=extra):
                _, result = check(estimate(header, first, extra, last))
                self.assertEqual(
                    result["coverage"]["by_code"]["budget_total"], {"manual": 1}
                )
                self.assertFalse(
                    any(c["code"] == "budget_total" for c in result["calculations"])
                )

    def test_ambiguous_amount_or_repeated_header_stays_manual(self):
        for doc in (
            estimate(
                ("Работа", "Ед.", "Объём", "Цена", "Сумма", "Стоимость"),
                ("Промывка", "шт.", 6, 12, 72, 81),
                ("Итого", None, None, None, 72, 72),
            ),
            estimate(
                ("Работа", "Объём", "Цена", "Сумма"),
                ("Промывка", 6, 12, 72),
                ("Работа", "Объём", "Цена", "Сумма"),
                ("Итого", None, None, 72),
            ),
        ):
            _, result = check(doc)
            self.assertEqual(
                result["coverage"]["by_code"]["budget_total"], {"manual": 1}
            )
            self.assertFalse(result["calculations"])

    def test_extra_numeric_column_cannot_turn_a_subtotal_into_an_item(self):
        for caption in ("Подытог", "Всего по разделу", "Итого по этапу"):
            doc = estimate(
                ("Объём", "Работа", "Сумма", "Номер позиции", "Ед.", "Цена"),
                (7, "Тиснение", 112, 95, "шт.", 16),
                (7, caption, 112, 96, None, None),
                (None, "Итого", 224, None, None, None),
            )
            budget, result = check(doc)
            self.assertEqual(len(budget.entries), 1)
            self.assertEqual(
                result["coverage"]["by_code"]["budget_total"], {"manual": 1}
            )

    def test_repeated_values_from_distinct_sources_and_duplicate_addresses(self):
        doc = estimate(
            ("№ позиции", "Работа", "Объём", "Сумма", "Цена"),
            (58, "Перенос", 3, 57, 19),
            (59, "Погрузка", 3, 57, 19),
            (None, "Итого", None, 114, None),
        )
        _, result = check(doc)
        self.assertEqual(result["coverage"]["by_code"]["budget_total"], {"passed": 1})
        doc.fragments[2].cells[3].id = doc.fragments[1].cells[3].id
        _, result = check(doc)
        self.assertEqual(result["coverage"]["by_code"]["budget_total"], {"manual": 1})
        doc.fragments[2] = doc.fragments[1]
        _, result = check(doc)
        self.assertEqual(result["coverage"]["by_code"]["budget_total"], {"manual": 1})


class BudgetServiceTests(unittest.TestCase):
    def test_isolated_footer_may_be_aligned_with_any_column(self):
        for column in range(4):
            with self.subTest(column=column):
                footer: list[str | None] = [None] * 4
                footer[column] = "Страница 13 из 20"
                doc = estimate(
                    ("Сумма", "Работа", "Кол-во", "Цена"),
                    (84, "Травление", 3, 28),
                    footer,
                    (40, "Промывка", 2, 20),
                    (124, "Всего", None, None),
                    footer,
                )
                budget, result = check(doc)
                self.assertEqual(len(budget.entries), 2)
                self.assertEqual(
                    result["coverage"]["by_code"]["budget_total"], {"passed": 1}
                )

    def test_hourly_item_keeps_rate_identity_and_all_three_operands(self):
        from tests.test_rules import text_document

        doc = estimate(
            ("№ задачи", "Работа", "Ставка", "Часы", "Сумма"),
            (63, "Страница 17 каталога", 375, 3, 1125),
            (None, "Итого", None, 3, 1125),
        )
        for rate in (375, 425):
            report = text_document("report", f"Задача № 63. Ставка {rate} руб./ч.")
            result = run_rules({"budget": doc, "report": report})
            checks = result["coverage"]["by_code"]
            for code in ("budget_hours", "budget_product", "budget_total"):
                self.assertEqual(checks[code], {"passed": 1})
            changes = [f for f in result["findings"] if f["code"] == "task_rate"]
            if rate == 375:
                self.assertFalse(changes)
            else:
                (change,) = changes
                self.assertIn("budget:Работы-2:C2", change["sources"])
                self.assertIn("report:source-1", change["sources"])

    def test_numbers_in_explanations_are_not_multiplication_operands(self):
        for detail in (("пункт 5", 9, 45), (8, "см. раздел 4", 32)):
            doc = estimate(
                ("Работа", "Кол-во", "Цена", "Сумма"),
                ("Гравировка", 2, 17, 34),
                ("Раздел 13", *detail),
                ("Итого", None, None, 34),
            )
            _, result = check(doc)
            self.assertEqual(
                result["coverage"]["by_code"]["budget_total"], {"manual": 1}
            )
            self.assertFalse(any(f["type"] == "amount" for f in result["findings"]))

    def test_numeric_label_prefix_does_not_drop_a_priced_item(self):
        labels = ("Наименование работ", "Количество", "Цена", "Сумма")
        for title in (
            "Лист 0,8 мм рифлёный",
            "Рифлёный лист 0,8 мм",
            "Раздел 12 проекта",
        ):
            for order in ("ABCD", "DCAB"):
                for amount, total, product_status, total_status in (
                    (126, 181, {"passed": 2}, "passed"),
                    (120, 175, {"passed": 1, "failed": 1}, "passed"),
                    (126, 55, {"passed": 2}, "failed"),
                ):
                    with self.subTest(
                        title=title, order=order, amount=amount, total=total
                    ):
                        rows = (
                            labels,
                            ("Доставка", 5, 11, 55),
                            (title, 7, 18, amount),
                            ("Итого", None, None, total),
                        )
                        doc = estimate(
                            *[[row["ABCD".index(k)] for k in order] for row in rows]
                        )
                        budget, result = check(doc)
                        self.assertEqual(
                            [e.name for e in budget.entries], ["Доставка", title]
                        )
                        checks = result["coverage"]["by_code"]
                        self.assertEqual(checks["budget_product"], product_status)
                        self.assertEqual(checks["budget_total"], {total_status: 1})
                        _, product, summary = result["calculations"]
                        self.assertEqual(
                            product["sources"],
                            [doc.fragments[2].cells[order.index(k)].id for k in "BCD"],
                        )
                        amount_col = "ABCD"[order.index("D")]
                        self.assertEqual(
                            summary["sources"],
                            [f"budget:Работы-{i}:{amount_col}{i}" for i in (2, 3, 4)],
                        )

    def test_single_item_drives_unit_and_name_resolution_and_formula_checks(self):
        doc = estimate(
            ("Задача", "Ед.", "Объём", "Работа", "Ставка", "Стоимость"),
            (35, "м²", 8, "Лист 35 × 90", "17,25", ("=E2*C2", "42")),
            (None, None, None, "Всего", None, ("=SUM(F2:F2)", "42")),
        )
        budget, result = check(doc)
        self.assertEqual(budget.columns["name"], "D")
        self.assertEqual(budget.columns["quantity"], "C")
        self.assertEqual([e.name for e in budget.entries], ["Лист 35 × 90"])
        product, total = result["calculations"]
        self.assertEqual(product["computed"], "138.00")
        self.assertEqual(total["computed"], "138.00")
        self.assertEqual(total["sources"], ["budget:Работы-2:F2", "budget:Работы-3:F3"])

    def test_real_footers_sections_and_included_tax_are_not_expenditures(self):
        for footer in (
            ("Страница 6 из 8", None, None, None),
            ("Страница", None, None, 6),
            ("Страница", 6, "из", 8),
            ("Лист 14", None, None, None),
            ("Раздел 9. Комплектующие", None, None, None),
            ("Примечание: форма 28", None, None, None),
            ("В том числе НДС 20%", None, None, 15),
            ("Проверил: инженер", None, None, None),
        ):
            for after in (True, False):
                with self.subTest(footer=footer, after=after):
                    total = ("Всего", None, None, 90)
                    doc = estimate(
                        ("Работа", "Часы", "Цена", "Сумма"),
                        ("Огранка", 3, 30, 90),
                        *((total, footer) if after else (footer, total)),
                    )
                    budget, result = check(doc)
                    self.assertEqual([e.name for e in budget.entries], ["Огранка"])
                    self.assertEqual(
                        result["coverage"]["by_code"]["budget_total"], {"passed": 1}
                    )
                    self.assertEqual(
                        result["coverage"]["by_code"]["budget_product"], {"passed": 1}
                    )

    def test_partial_operands_with_a_service_prefix_cannot_authorize_a_total(self):
        for fields in ((7, None, 63), (None, 9, 63), (7, 9, None), (None, None, 63)):
            for after in (True, False):
                with self.subTest(fields=fields, after=after):
                    suspect = ("Лист 15 латуни", *fields)
                    total = ("Итого", None, None, 30)
                    doc = estimate(
                        ("Работа", "Кол-во", "Цена", "Сумма"),
                        ("Вырубка", 2, 15, 30),
                        *((total, suspect) if after else (suspect, total)),
                    )
                    _, result = check(doc)
                    self.assertEqual(
                        result["coverage"]["by_code"]["budget_total"], {"manual": 1}
                    )
                    self.assertFalse(
                        any(c["code"] == "budget_total" for c in result["calculations"])
                    )
                    (finding,) = [
                        f for f in result["findings"] if f["code"] == "budget_total"
                    ]
                    self.assertIn(
                        doc.fragments[3 if after else 2].id, finding["sources"]
                    )
