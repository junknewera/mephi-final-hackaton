import unittest
from xml.etree import ElementTree as ET

from auditor.documents import WORD, Document, Fragment
from auditor.rules import run_rules
from auditor.rules_budget import read_budget
from auditor.table_formats import docx_table_rows, pdf_table_rows

HEADER = ("Наименование работ", "Кол-во", "Цена, руб.", "Сумма, руб.")
ITEM = ("Отделка стен", "2", "1 200,50", "2 401,00")
SECOND = ("Покраска", "1", "400", "400")
TOTAL = ("Итого", "", "", "2 801,00")


def word_table(*rows):
    table = ET.Element(WORD + "tbl")
    for row in rows:
        tr = ET.SubElement(table, WORD + "tr")
        for value in row:
            tc = ET.SubElement(tr, WORD + "tc")
            for line in value.split("\n"):
                p = ET.SubElement(tc, WORD + "p")
                for part in line.split("/"):
                    ET.SubElement(ET.SubElement(p, WORD + "r"), WORD + "t").text = part
    return table


def layout(*rows):
    return "\n".join(
        "".join(
            f"{cell:<{width}}" for cell, width in zip(row, (23, 12, 17, 15))
        ).rstrip()
        for row in rows
    )


def audit(rows):
    docs = {"budget": Document("budget", "Расчёт", rows)}
    for role, value in (
        ("application", "Сумма договора: 2 801,00 руб."),
        ("specification", "Техническое задание"),
        ("report", "Итого 2 801,00 руб."),
    ):
        docs[role] = Document(role, role, [Fragment(f"{role}:1", "абзац 1", value)])
    return run_rules(docs)


class TableFormatsTests(unittest.TestCase):
    def test_package_and_findings_link_each_operand_and_total(self):
        for claimed in ("2 401,00", "2 402,00"):
            first = (*ITEM[:3], claimed)
            for prefix, rows in (
                (
                    "budget:t3",
                    docx_table_rows(
                        word_table(HEADER, first, SECOND, TOTAL), "budget", 3
                    ),
                ),
                (
                    "budget:p7",
                    pdf_table_rows(layout(HEADER, first, SECOND, TOTAL), "budget", 7),
                ),
            ):
                with self.subTest(prefix=prefix, claimed=claimed):
                    result = audit(rows)
                    checks = result["coverage"]["by_code"]
                    self.assertEqual(checks["contract_total"], {"passed": 1})
                    if claimed == "2 401,00":
                        self.assertEqual(result["findings"], [])
                        self.assertEqual(checks["budget_product"], {"passed": 2})
                        self.assertEqual(checks["budget_total"], {"passed": 1})
                        continue
                    findings = {f["code"]: f for f in result["findings"]}
                    product = findings["budget_product"]
                    self.assertEqual(product["type"], "amount")
                    self.assertEqual(product["calculation"]["delta"], "1.00")
                    self.assertEqual(
                        product["sources"], [f"{prefix}:r2:{col}2" for col in "BCD"]
                    )
                    total = findings["budget_total"]
                    self.assertEqual(total["calculation"]["delta"], "-1.00")
                    self.assertEqual(
                        total["sources"], [f"{prefix}:r{i}:D{i}" for i in (2, 3, 4)]
                    )

    def test_word_grid_preserves_empty_cells_merged_labels_and_runs(self):
        table = word_table(
            ("",),
            HEADER,
            ("От/делка", "2", "1\u00a0200,/50", "2\u202f401,00"),
            ("Итого", "2 401,00"),
        )
        props = ET.SubElement(table[-1][0], WORD + "tcPr")
        ET.SubElement(props, WORD + "gridSpan", {WORD + "val": "3"})
        rows = docx_table_rows(table, "budget", 4)
        self.assertEqual([r.id for r in rows], [f"budget:t4:r{i}" for i in (2, 3, 4)])
        self.assertEqual(rows[1].cells[0].text, "Отделка")
        self.assertEqual(rows[1].cells[2].number, "1200.50")
        cell = rows[-1].cells[-1]
        self.assertEqual(cell.id, "budget:t4:r4:D4")
        self.assertEqual(cell.location, "таблица 4, строка 4, столбец 4")
        self.assertEqual(
            audit(rows)["coverage"]["by_code"]["budget_total"], {"passed": 1}
        )

    def test_pdf_physical_line_numbers_and_ocr_source(self):
        text = "\nРасчёт работ\n\n" + layout(HEADER, (), ITEM, SECOND, TOTAL)
        rows = pdf_table_rows(text, "budget", 8, ocr=True)
        row = next(r for r in rows if r.id == "budget:p8:r6")
        cell = row.cells[2]
        self.assertEqual(cell.id, "budget:p8:r6:C6")
        self.assertEqual(cell.location, "стр. 8, строка 6, столбец 3")
        self.assertEqual(cell.text, "1 200,50")
        for part in (row, cell):
            self.assertEqual(part.page, 8)
            self.assertTrue(part.ocr)
        self.assertEqual(audit(rows)["findings"], [])

    def test_compact_poppler_header_split_only_at_aligned_data_columns(self):
        text = (
            "Наименование работ   Кол-во Цена, руб. Сумма, руб.\n"
            "Отделка стен         2      1 200,50   2 401,00\n"
            "Покраска             1      400        400\n"
            "Итого                                  2 801,00"
        )
        rows = pdf_table_rows(text, "budget", 5)
        self.assertEqual(audit(rows)["findings"], [])
        self.assertEqual([cell.text for cell in rows[0].cells], list(HEADER))

    def test_pdf_total_label_across_number_and_name(self):
        rows = pdf_table_rows(
            "№   Работа         Часы    Ставка       Сумма\n"
            "1   Сборка         2       1 400,50     2 801,00\n"
            "Итого                                   2 801,00",
            "budget",
            3,
        )
        self.assertEqual(audit(rows)["findings"], [])
        self.assertEqual(rows[-1].cells[-1].id, "budget:p3:r3:E3")

    def test_word_grid_before_and_column_after_z(self):
        table = word_table(("Значение",))
        props = ET.SubElement(table[0], WORD + "trPr")
        ET.SubElement(props, WORD + "gridBefore", {WORD + "val": "26"})
        (row,) = docx_table_rows(table, "financial", 2)
        self.assertEqual(row.cells[0].id, "financial:t2:r1:AA1")

    def test_reordered_columns_and_delimited_ocr(self):
        text = (
            "| Сумма | Работа | Цена | Количество |\n"
            "| --- | --- | --- | --- |\n"
            "| 2 801,00 | Сборка | 1 400,50 | 2 |\n"
            "| 2 801,00 | Итого | | |"
        )
        rows = pdf_table_rows(text, "budget", 1, ocr=True)
        result = audit(rows)
        self.assertEqual(result["findings"], [])
        self.assertEqual(
            result["calculations"][0]["sources"],
            ["budget:p1:r3:D3", "budget:p1:r3:C3", "budget:p1:r3:A3"],
        )

    def test_unknown_or_missing_column_cannot_create_a_difference(self):
        for text in (
            layout(HEADER, ("Сборка", "2", "", "2 801"), TOTAL),
            layout(HEADER, ("Сборка", "2", "1 200", "2 400 или 2 801"), TOTAL),
            layout(
                HEADER, ("Сборка", "2", "1 200", "2 400"), ("Итого", "", "2 801", "")
            ),
            layout(HEADER, ITEM, ("Сборка 2 300 600",), TOTAL),
            layout(HEADER, ("Сборка", "2", "1  200,50", ""), TOTAL),
            layout(
                ("Цена", "Кол-во", "Сумма", "Работа"),
                ("400", "1", "400", "Покраска"),
                ("Сборка 2 300 600",),
                ("", "", "2 801", "Итого"),
            ),
            "Работа  Часы  Цена  Цена  Сумма\nСборка  2     300   400   700",
            "Работа Часы Цена Сумма\nСборка 2 300 700",
        ):
            with self.subTest(text=text):
                result = audit(pdf_table_rows(text, "budget", 2))
                self.assertTrue(any(f["type"] == "manual" for f in result["findings"]))
                self.assertFalse(any(f["type"] == "amount" for f in result["findings"]))

    def test_unit_note_before_header_excludes_unscaled_comparisons(self):
        text = "Суммы указаны в тыс. руб.\n" + layout(HEADER, ITEM, SECOND, TOTAL)
        rows = pdf_table_rows(text, "budget", 1)
        result = audit(rows)
        self.assertEqual(result["coverage"]["by_code"]["budget_product"], {"manual": 1})
        self.assertEqual(result["coverage"]["by_code"]["contract_total"], {"manual": 1})
        self.assertIn("budget:p1:r1:A1", result["findings"][0]["sources"])

    def test_word_currency_note_outside_table(self):
        rows = docx_table_rows(word_table(HEADER, ITEM, SECOND, TOTAL), "budget", 2)
        rows.insert(0, Fragment("budget:1", "абзац 1", "Валюта: EUR"))
        result = audit(rows)
        self.assertEqual(result["coverage"]["by_code"]["contract_total"], {"manual": 1})
        self.assertIn("budget:1", result["findings"][0]["sources"])

    def test_merged_numeric_word_cell_is_not_a_single_column(self):
        table = word_table(HEADER, ("Сборка", "2", "1 200"), TOTAL)
        props = ET.SubElement(table[1][2], WORD + "tcPr")
        ET.SubElement(props, WORD + "gridSpan", {WORD + "val": "2"})
        rows = docx_table_rows(table, "budget", 1)
        budget = read_budget(Document("budget", "Расчёт", rows))
        self.assertFalse(budget.entries[0].price)
        self.assertTrue(budget.entries[0].price.issue)

    def test_ambiguous_word_money_is_not_coerced_to_a_number(self):
        for price in ("1,000", "1 200 или 1 300", "1\n200"):
            with self.subTest(price=price):
                table = word_table(HEADER, ("Сборка", "2", price, "2 801"), TOTAL)
                result = audit(docx_table_rows(table, "budget", 1))
                self.assertEqual(
                    result["coverage"]["by_code"]["budget_product"], {"manual": 1}
                )
                self.assertFalse(any(f["type"] == "amount" for f in result["findings"]))

    def test_distinct_tables_are_not_combined(self):
        first = docx_table_rows(word_table(HEADER, ITEM), "budget", 1)
        second = docx_table_rows(word_table(HEADER, SECOND), "budget", 2)
        budget = read_budget(Document("budget", "Расчёт", first + second))
        self.assertFalse(budget.entries)
        self.assertEqual(budget.total.refs, ("budget:t1:r1", "budget:t2:r1"))

    def test_incomplete_page_cannot_supply_a_partial_sum(self):
        rows = pdf_table_rows(layout(HEADER, ITEM), "budget", 1)
        rows.append(
            Fragment("budget:2:1", "стр. 2, абзац 1", layout(SECOND, TOTAL), page=2)
        )
        budget = read_budget(Document("budget", "Расчёт", rows, pages=2))
        self.assertTrue(budget.total.issue)
        self.assertIn("budget:2:1", budget.total.refs)
        result = audit(rows)
        self.assertEqual(result["coverage"]["by_code"]["budget_product"], {"passed": 1})
        self.assertFalse(any(f["type"] == "amount" for f in result["findings"]))

    def test_delimited_pdf_does_not_close_a_gap_in_the_middle(self):
        rows = pdf_table_rows(
            "Работа\tЧасы\tЦена\tСумма\nСборка\t2\t\t2 801,00\nИтого\t\t\t2 801,00",
            "budget",
            4,
        )
        self.assertEqual(rows[1].cells[-1].id, "budget:p4:r2:D2")
        self.assertEqual(
            audit(rows)["coverage"]["by_code"]["budget_product"], {"manual": 1}
        )

    def test_non_table_pdf_does_not_invent_cells(self):
        self.assertEqual(
            pdf_table_rows("Текст отчёта\nИтого  2 801,00 руб.", "budget", 1), []
        )

    def test_document_totals_and_explanatory_text_after_reordered_table(self):
        for caption in (
            "ИТОГО к оплате:",
            "Всего по договору",
            "Итоговая стоимость по всей смете, руб.",
            "Всего по расчёту",
            "Общая сумма по документу",
        ):
            with self.subTest(caption=caption):
                table = word_table(
                    ("Ставка", "Работа", "Часы", "Сумма"),
                    ("1 400,50", "Полировка", "2", "2 801"),
                    (caption, "", "", "2 801"),
                    ("Стоимость включает расходные материалы.",),
                    ("", "", "Дополнительная оплата не требуется.", ""),
                    ("Все суммы указаны в рублях.",),
                )
                rows = docx_table_rows(table, "budget", 1)
                result = audit(rows)
                self.assertEqual(result["findings"], [])
                self.assertEqual(
                    result["coverage"]["by_code"]["budget_product"], {"passed": 1}
                )
                (total,) = [
                    c for c in result["calculations"] if c["code"] == "budget_total"
                ]
                self.assertEqual(
                    total["sources"], ["budget:t1:r2:D2", "budget:t1:r3:D3"]
                )

    def test_subtotals_and_tax_are_not_work_or_grand_totals(self):
        for caption in (
            "Итого по разделу",
            "Всего по этапу 1",
            "Итого НДС",
            "Всего по позиции",
        ):
            with self.subTest(caption=caption):
                table = word_table(
                    HEADER, ITEM, (caption, "", "", "540"), SECOND, TOTAL
                )
                rows = docx_table_rows(table, "budget", 1)
                result = audit(rows)
                self.assertEqual(
                    result["coverage"]["by_code"]["budget_product"], {"passed": 2}
                )
                self.assertEqual(
                    result["coverage"]["by_code"]["budget_total"], {"manual": 1}
                )
                self.assertFalse(any(f["type"] == "amount" for f in result["findings"]))

    def test_total_like_text_cannot_hide_work_or_data_after_total(self):
        table = word_table(
            (*HEADER, "Комментарий"),
            (*ITEM, "Итого"),
            ("Итого к оплате", "1", "400", "400"),
            TOTAL,
            ("Примечание: ещё одна позиция", "1", "17", "17"),
        )
        rows = docx_table_rows(table, "budget", 1)
        budget = read_budget(Document("budget", "Расчёт", rows))
        self.assertEqual(len(budget.entries), 2)
        self.assertEqual(budget.total.refs, ("budget:t1:r4:D4",))
        self.assertIn("budget:t1:r5", budget.issues[0].refs)

    def test_total_hours_with_empty_rate_keep_the_monetary_check(self):
        for hours in ("3", "4"):
            table = word_table(
                ("Работа", "Часы", "Ставка", "Сумма"),
                ITEM,
                SECOND,
                ("Итого", hours, "", "2 802"),
            )
            rows = docx_table_rows(table, "budget", 1)
            result = audit(rows)
            self.assertEqual(
                result["coverage"]["by_code"]["budget_product"], {"passed": 2}
            )
            self.assertEqual(
                result["coverage"]["by_code"]["budget_total"], {"failed": 1}
            )
            total = next(f for f in result["findings"] if f["code"] == "budget_total")
            self.assertEqual(
                total["calculation"]["sources"],
                [f"budget:t1:r{i}:D{i}" for i in (2, 3, 4)],
            )
            self.assertEqual(
                result["coverage"]["by_code"]["budget_hours"],
                {"passed" if hours == "3" else "failed": 1},
            )
            if hours == "4":
                mismatch = next(
                    f for f in result["findings"] if f["code"] == "budget_hours"
                )
                self.assertEqual(
                    mismatch["sources"],
                    [f"budget:t1:r{i}:B{i}" for i in (2, 3, 4)],
                )

    def test_tight_pdf_header_uses_gaps_not_exact_left_edges(self):
        text = (
            "Наименование       Цена, руб. Часы       Сумма, руб.\n\n"
            "Травление            1 400,50    2           2 802,00\n"
            "Всего по калькуляции                         2 801,00\n"
            "Исполнитель предоставляет материалы самостоятельно."
        )
        rows = pdf_table_rows(text, "budget", 2)
        result = audit(rows)
        product, total = result["findings"]
        self.assertEqual(product["code"], "budget_product")
        self.assertEqual(product["calculation"]["delta"], "1.00")
        self.assertEqual(
            product["sources"],
            ["budget:p2:r3:C3", "budget:p2:r3:B3", "budget:p2:r3:D3"],
        )
        self.assertEqual(total["code"], "budget_total")
        self.assertEqual(total["sources"], ["budget:p2:r3:D3", "budget:p2:r4:D4"])

    def test_multiple_plausible_header_splits_do_not_confirm_a_price(self):
        text = (
            "Работа    Цена за час Часы       Сумма\n"
            "Сборка    30             2       70\n"
            "Итого                            70"
        )
        result = audit(pdf_table_rows(text, "budget", 1))
        self.assertEqual(result["coverage"]["by_code"]["budget_product"], {"manual": 1})
        self.assertFalse(any(f["type"] == "amount" for f in result["findings"]))
