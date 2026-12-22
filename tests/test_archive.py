import json
import unittest
from copy import deepcopy

from auditor.archive import run_archive
from auditor.documents import Document, Fragment

REFERENCE = "по договору от «07» апреля 2025 года № ПР-82/5"
MONTH = "Период с 01.05.2025 по 31.05.2025"
CONTRACT = "Договор № ПР-82/5 от 07.04.2025\nЦена договора составляет 10 200 (десять тысяч двести) рублей 00 копеек"
ESTIMATE = """Калькуляция
№  Наименование  Ед. изм.  Кол-во  Цена за ед., руб.  Стоимость, руб.
1.  Аренда  месяц  3  3 000,00  9 000,00
2.1.  Сборка  шт.  4  300,00  1 200,00
Итого, руб., в т.ч. НДС 20 %:  10 200,00"""
LEDGER = """Калькуляция  Фактические затраты
Номер  Услуга  Кол-во  Стоимость, руб.  Документы  Стоимость, руб.
1  Аренда  месяц  1  3 000,00  Акт № 36 от 03.05.2025  2 000,00  6
2.1  Сборка  шт  2  600,00  450-25  7
3 600,00     2 450,25
Итого:"""
ACT = """Акт сдачи-приемки услуг
В соответствии с условиями договора от 07.04.2025 №ПР-82/5 исполнитель оказал услуги
Предусмотрено договором    Фактически оказано
№   Наименование услуги    Кол-во Цена Стоимость  Кол-во Цена Стоимость
1  Аренда  месяц  3  3 000,00  9 000,00  1  3 000,00  3 000,00
2.1  Сборка  шт  4  300,00  1 200,00  2  300,00  600,00
Всего:  10 200,00  3 600,00
Итого:  10 200,00  3 600,00
Срок оказания услуг по договору с 01.05.2025 по 31.07.2025
Фактический срок оказания услуг с «01» мая 2025г. по «31» мая 2025г.
Сумма, подлежащая уплате исполнителю: 3 600 (три тысячи шестьсот) рублей 00 копеек."""
INVOICE = f"""Счёт на оплату № Б-91 от 31 мая 2025 г.
Основание: Договор № ПР-82/5 от 07.04.2025
{MONTH}
Итого:   3 000,00
В том числе НДС 20%:   600,00
Всего к оплате:   3 600,00"""


def document(role, *pages):
    parts = [
        Fragment(f"{role}:{page}:{index}", f"стр. {page}, абзац {index}", block, page)
        for page, text in enumerate(pages, 1)
        for index, block in enumerate(text.split("\n\n"), 1)
    ]
    return Document(role, "произвольное имя.pdf", parts, pages=len(pages))


def package(**extra):
    docs = {
        "contract": document("contract", CONTRACT, ESTIMATE),
        "financial": document(
            "financial", f"Финансовый отчёт {REFERENCE} за май 2025 г.", LEDGER
        ),
        "report": document("report", f"Отчёт {REFERENCE}\n{MONTH}", "Описание работ"),
    }
    return {**docs, **{role: document(role, body) for role, body in extra.items()}}


def conflicts(result):
    return [f["code"] for f in result["findings"] if f["type"] != "manual"]


class ArchiveTests(unittest.TestCase):
    def test_scoped_amounts_and_evidence(self):
        docs = package(act=ACT, invoice=INVOICE)
        before = deepcopy(docs)
        result = run_archive(docs)
        self.assertEqual(docs, before)
        json.dumps(result)
        self.assertEqual(result["execution"]["source"], "rules")
        self.assertEqual(result["execution"]["tool_calls"], 0)
        self.assertIn("частич", result["execution"]["reason"].lower())
        self.assertFalse(conflicts(result))
        checks = result["coverage"]["by_code"]
        for key in (
            "contract_ref",
            "archive_period",
            "estimate_total",
            "estimate_price",
            "financial_total",
            "expenses_total",
            "act_total",
            "invoice_total",
        ):
            self.assertIn("passed", checks[key], key)
        self.assertEqual(checks["position_price"], {"passed": 2})
        self.assertEqual(checks["act_product"], {"passed": 2})
        ids = {p.id for d in docs.values() for p in d.fragments}
        coverage = result["coverage"]
        self.assertEqual(coverage["required"], len(ids))
        self.assertEqual(coverage["reviewed"], len(ids) - len(coverage["unreviewed"]))
        self.assertIn("report:2:1", coverage["unreviewed"])
        for item in result["findings"] + result["calculations"]:
            self.assertTrue(item["sources"] and set(item["sources"]) <= ids)
        for item in result["comparisons"]:
            self.assertLessEqual({item["source"], *item["evidence"]}, ids)

    def test_different_contract_date_or_number_is_visible_without_filename(self):
        for wrong in ("договор № ПР-82/5 от 08.04.2025", "договор № 93 от 07.04.2025"):
            result = run_archive(package(report=f"{wrong}\n{MONTH}"))
            self.assertEqual(conflicts(result), ["contract_ref"])
            finding = next(f for f in result["findings"] if f["code"] == "contract_ref")
            self.assertIn("report:1:1", finding["sources"])
            self.assertIn("contract:1:1", finding["sources"])

    def test_blank_contract_title_and_annex_do_not_supply_number(self):
        docs = package(
            contract="Договор\n\nПриложение к договору",
            report=REFERENCE.replace("82", "17"),
        )
        docs["financial"].fragments.extend(
            document(
                "annex", "Договор № 55 от 02.04.2025\nИтого: 990,00 руб."
            ).fragments
        )
        docs["financial"].fragments[-1].page = 4
        result = run_archive(docs)
        self.assertIn("contract_ref", conflicts(result))
        self.assertTrue(
            any(
                "contract:1:1" in f["sources"] and f["type"] == "manual"
                for f in result["findings"]
            )
        )
        self.assertFalse(
            any("annex:1:1" in c["sources"] for c in result["calculations"])
        )

    def test_wrong_period_prevents_spurious_amount_comparison(self):
        result = run_archive(
            package(
                act=ACT,
                invoice=INVOICE.replace("05.2025", "08.2025").replace("3 600", "4 800"),
            )
        )
        self.assertEqual(conflicts(result), ["archive_period"])
        self.assertNotIn("invoice_total", [c["code"] for c in result["calculations"]])

    def test_explicit_report_total_and_bad_kopecks(self):
        docs = package(report=f"{REFERENCE}\n{MONTH}\nИтого за период: 3 600,01 руб.")
        docs["financial"] = document(
            "financial", f"{REFERENCE}\n{MONTH}\nИтого за период: 3 600,00 руб."
        )
        result = run_archive(docs)
        self.assertEqual(conflicts(result), ["report_total"])
        self.assertEqual(
            next(
                c["delta"]
                for c in result["calculations"]
                if c["code"] == "report_total"
            ),
            "0.01",
        )

    def test_recalculate_two_columns_separately_and_ignore_embedded_invoice(self):
        docs = package()
        docs["financial"] = document(
            "financial", REFERENCE, LEDGER.replace("2 450,25", "2 440,25"), INVOICE
        )
        result = run_archive(docs)
        self.assertEqual(conflicts(result), ["expenses_total"])
        self.assertEqual(
            next(
                c["delta"]
                for c in result["calculations"]
                if c["code"] == "expenses_total"
            ),
            "-10.00",
        )

    def test_no_false_sum_when_a_row_is_unreadable(self):
        docs = package()
        docs["financial"] = document(
            "financial", REFERENCE, LEDGER.replace("600,00  450-25", "?  ?")
        )
        result = run_archive(docs)
        self.assertFalse(conflicts(result))
        self.assertTrue(
            any(
                f["type"] == "manual" and "financial:2:1" in f["sources"]
                for f in result["findings"]
            )
        )

    def test_monthly_schedule_and_act_are_not_compared_with_contract_price(self):
        schedule = """Калькуляция
Наименование  Единица измерения  Дней в месяц  Стоимость, руб.
2025
май  месяц  31  3 600,00
июнь  месяц  30  6 600,00
Итого, руб.  61  10 200,00"""
        docs = package(act=ACT)
        docs["contract"] = document("contract", CONTRACT, schedule)
        result = run_archive(docs)
        self.assertFalse(conflicts(result))
        self.assertEqual(result["coverage"]["by_code"]["month_price"], {"passed": 1})

    def test_act_both_arithmetic_and_payable_against_invoice(self):
        result = run_archive(
            package(
                act=ACT.replace("2  300,00", "2  310,00"),
                invoice=INVOICE.replace("3 600", "3 500"),
            )
        )
        self.assertCountEqual(conflicts(result), ["act_product", "invoice_total"])

    def test_payment_basis_and_partial_amount(self):
        payment = "Платежное поручение № 12 от 02.06.2025\nОснование: Счет № Б-92 от 31.05.2025\nАванс\nСумма: 500"
        result = run_archive(package(invoice=INVOICE, payment=payment))
        self.assertEqual(conflicts(result), ["payment_ref"])
        self.assertNotIn("payment_total", [c["code"] for c in result["calculations"]])

    def test_upd_vat_and_multi_line_basis(self):
        upd = """Универсальный передаточный документ
Счет-фактура № 7 от 01.06.2025
Всего к оплате (9)  3 000.00  X  600.00  3 599.90
Основание передачи (сдачи)  Договор на выполнение работ №ПР-82/5 от 07.04.2025"""
        result = run_archive(package(upd=upd))
        self.assertEqual(conflicts(result), ["upd_vat"])
        self.assertEqual(
            next(
                c["computed"] for c in result["calculations"] if c["code"] == "upd_vat"
            ),
            "3600.00",
        )

    def test_event_dates_are_compared_only_inside_the_schedule(self):
        dates = "Сроки проведения выставки:\nВыставка: 21 - 23 мая 2025 г. (с 09:00 до 19:00), 24 мая 2025 г."
        docs = package()
        docs["contract"] = document("contract", CONTRACT, dates)
        docs["report"] = document(
            "report", REFERENCE, dates.replace("23 мая", "22 мая")
        )
        self.assertIn("event_dates", conflicts(run_archive(docs)))

    def test_ocr_or_empty_extraction_cannot_confirm_mismatch(self):
        docs = package(report="Договор № 123 от 02.03.2025\nИтого за период: 90 000")
        docs["report"].fragments[0].ocr = True
        result = run_archive(docs)
        self.assertFalse(conflicts(result))
        self.assertIn("report:1:1", result["coverage"]["unreviewed"])
        blank = run_archive({role: document(role, "Текст") for role in docs})
        self.assertEqual(blank["coverage"]["reviewed"], 0)
        self.assertFalse(conflicts(blank))
        self.assertLessEqual(len(blank["findings"]), 3)
        self.assertGreater(blank["coverage"]["manual"], 0)


def prose(
    amount="8 109 руб. 70 коп.",
    due="8 109,70 руб. (Восемь тысяч сто девять рублей 70 копеек). Без НДС.",
):
    base = "Договор об оказании услуг № С-105/24 от 10.02.2024"
    act = (
        "Акт оказанных услуг\nК договору об оказании услуг № С-105/24 от 10.02.2024\n"
        f"Стоимость комплекса услуг за сентябрь 2024 года по настоящему акту составляет {amount}"
    )
    return package(
        contract=base + "\nОбщая стоимость договора 72 000 рублей.",
        financial=f"Финансовый отчёт за сентябрь 2024 г.\n{base}\nК оплате {due}",
        report=f"Отчёт за сентябрь 2024 г.\n{base}",
        act=act,
    )


class ProseTests(unittest.TestCase):
    def test_expanded_titles_and_invoice_basis(self):
        for title in (
            "об оказании услуг",
            "на оказание услуг",
            "возмездного оказания услуг",
        ):
            with self.subTest(title=title):
                docs = prose()
                invoice = f"Счёт № Ф-2 от 30 сентября 2024 г.\nОснование: Договор {title} № С-105/26 от 10.02.2024"
                docs["invoice"] = document("invoice", invoice)
                result = run_archive(docs)
                self.assertEqual(conflicts(result), ["contract_ref"])
                finding = next(f for f in result["findings"] if f["type"] == "conflict")
                self.assertTrue(
                    {"invoice:1:1", "contract:1:1"} <= set(finding["sources"])
                )

    def test_clean_worded_amounts_and_cents(self):
        for value in (
            "8 109 (восемь тысяч сто девять) рублей 70 копеек.",
            "8 109,70 руб. (восемь тысяч сто девять рублей семьдесят копеек).",
            "8 109 руб. 70 коп.",
            "8109-70 руб. Без НДС.",
        ):
            with self.subTest(value=value):
                result = run_archive(prose(value))
                self.assertFalse(conflicts(result))
                self.assertEqual(
                    result["coverage"]["by_code"]["act_financial"], {"passed": 1}
                )
                self.assertEqual(result["calculations"][0]["computed"], "8109.70")

    def test_single_amount_in_paragraph_with_an_incorrect_cent(self):
        result = run_archive(
            prose("8 109,71 руб. (восемь тысяч сто девять рублей 71 копейка).")
        )
        self.assertEqual(conflicts(result), ["act_financial"])
        self.assertEqual(result["calculations"][0]["delta"], "0.01")

    def test_ambiguous_alternatives_and_units_are_not_confirmed(self):
        for due in (
            "8 900 руб. или 7 900 руб.",
            "8 900 руб. за час.",
            "8 900 тыс. руб.",
            "8 900 руб.\nК оплате 8 300 руб.",
            "8 900 руб. (аванс).",
            "8 900,70 руб. 80 коп.",
            "8 900 руб. 200 коп.",
        ):
            with self.subTest(due=due):
                result = run_archive(prose(due=due))
                self.assertFalse(conflicts(result))
                self.assertGreater(result["coverage"]["manual"], 0)

    def test_incomplete_contract_basis_and_unrelated_advance(self):
        docs = prose("8 200 рублей.")
        docs["act"].fragments[0].text += "\nОснование: договор № К-42 от 12.02.2023"
        self.assertFalse(conflicts(run_archive(docs)))
        docs = prose()
        docs["financial"].fragments[0].text += "\nАванс по договору: 2 000,00 руб."
        self.assertFalse(conflicts(run_archive(docs)))

    def test_unequal_wrapping_of_schedule_and_price(self):
        dates = "Выставка: 21 - 23 мая 2025 г. (с 09:00 до 19:00 по местному времени), 24 мая 2025 г."
        docs = package()
        docs["contract"] = document(
            "contract", CONTRACT.replace("двести)", "\nдвести)"), ESTIMATE, dates
        )
        docs["report"] = document(
            "report", REFERENCE, dates.replace("местному времени", "местному\nвремени")
        )
        result = run_archive(docs)
        self.assertFalse(conflicts(result))
        self.assertEqual(result["coverage"]["by_code"]["estimate_price"], {"passed": 1})
        self.assertEqual(result["coverage"]["by_code"]["event_dates"], {"passed": 1})

    def test_one_neutral_difference_for_three_period_totals(self):
        for act, bill in (
            ("9 000", "8 109,70"),
            ("9 000", "9 000"),
            ("8 109,70", "9 000"),
        ):
            with self.subTest(act=act, bill=bill):
                docs = prose(act + " руб.")
                docs["invoice"] = document(
                    "invoice",
                    (
                        "Счёт № Ф-2 от 30 сентября 2024 г.\n"
                        "Основание: Договор об оказании услуг № С-105/24 от 10.02.2024\n"
                        f"За сентябрь 2024 г.\nВсего к оплате: {bill} руб."
                    ),
                )
                result = run_archive(docs)
                self.assertEqual(len(conflicts(result)), 1)
                finding = next(f for f in result["findings"] if f["type"] != "manual")
                self.assertEqual(
                    set(finding["sources"]), {"invoice:1:1", "act:1:1", "financial:1:1"}
                )
                self.assertNotIn("ожидается", finding["explanation"])
                self.assertEqual(
                    sum(not c["matches"] for c in result["calculations"]), 1
                )

    def test_partial_invoice_not_in_period_total_group(self):
        docs = prose("9 000 руб.")
        docs["invoice"] = document(
            "invoice",
            "Договор № С-105/24 от 10.02.2024\nАванс за сентябрь 2024 года\nК оплате 1 800 руб.",
        )
        result = run_archive(docs)
        self.assertEqual(conflicts(result), ["act_financial"])
        finding = next(f for f in result["findings"] if f["type"] != "manual")
        self.assertNotIn("invoice:1:1", finding["sources"])


def spreadsheet(*rows):
    parts = []
    for i, row in enumerate(rows, 1):
        cells = [
            Fragment(
                f"financial:{i}:{col}{i}",
                f"лист «Затраты», {col}{i}",
                text,
                formula=text if text.startswith("=") else None,
            )
            for col, text in zip("ABCDEFGH", row)
        ]
        parts.append(
            Fragment(
                f"financial:{i}",
                f"лист «Затраты», строка {i}",
                " ".join(row),
                cells=cells,
            )
        )
    return Document("financial", "сводка.xlsx", parts)


class SpreadsheetTests(unittest.TestCase):
    def test_formula_does_not_disappear_between_rows_of_two_columns(self):
        for planned, spent in (
            ("=C3*60", "50,00"),
            ("60,00", "=E3-10"),
            ("=C3*60", "=E3-10"),
        ):
            with self.subTest(planned=planned, spent=spent):
                docs = package()
                docs["financial"] = spreadsheet(
                    ("Калькуляция", "Фактические затраты"),
                    ("1", "Поездка", "шт", "1", "90,00", "80,00"),
                    ("2", "Билет", "шт", "1", planned, spent),
                    ("Итого", "150,00", "130,00"),
                )
                result = run_archive(docs)
                self.assertFalse(conflicts(result))
                self.assertTrue(
                    any(
                        f["type"] == "manual" and "financial:3" in f["sources"]
                        for f in result["findings"]
                    )
                )
                self.assertFalse(
                    any(
                        c["code"] in {"financial_total", "expenses_total"}
                        for c in result["calculations"]
                    )
                )

    def test_single_table_does_not_use_unknown_formula_or_skip_it(self):
        docs = package()
        docs["financial"] = spreadsheet(
            ("Наименование", "Кол-во", "Цена", "Сумма"),
            ("Микрофон", "2", "15", "30"),
            ("Колонка", "1", "=F2+1", "=B3*C3"),
            ("Итого", "", "", "70"),
        )
        result = run_archive(docs)
        self.assertFalse(conflicts(result))
        self.assertTrue(any("financial:3" in f["sources"] for f in result["findings"]))
        self.assertFalse(
            any(c["code"] == "archive_table" for c in result["calculations"])
        )


class ScopeTests(unittest.TestCase):
    def test_inconsistent_period_in_act_keeps_both_sources(self):
        docs = package(act=ACT + "\n\nЗа период с 01.03.2025 по 31.03.2025")
        result = run_archive(docs)
        self.assertTrue(
            any(
                f["type"] == "manual" and {"act:1:1", "act:1:2"} <= set(f["sources"])
                for f in result["findings"]
            )
        )
        self.assertNotIn("act_subtotal_financial", result["coverage"]["by_code"])

    def test_different_contract_excludes_cross_document_unit_prices(self):
        docs = package(contract=CONTRACT.replace("ПР-82/5", "ПР-89/4"))
        docs["contract"] = document(
            "contract", docs["contract"].fragments[0].text, ESTIMATE
        )
        result = run_archive(docs)
        self.assertEqual(conflicts(result), ["contract_ref"])
        self.assertNotIn("position_price", result["coverage"]["by_code"])

    def test_missing_number_requires_manual_rate_link(self):
        schedule = "Калькуляция\n2025\nМай  месяц  31  100,00\nИтого: 100,00"
        for role in ("contract", "financial"):
            for table, code in (
                (ESTIMATE, "position_price"),
                (schedule, "month_price"),
            ):
                with self.subTest(role=role, code=code):
                    docs = package()
                    docs["contract"] = document("contract", CONTRACT, table)
                    title = docs[role].fragments[0]
                    title.text = title.text.replace("№ ПР-82/5", "")
                    result = run_archive(docs)
                    checks = result["coverage"]["by_code"]
                    self.assertNotIn(code, checks)
                    self.assertEqual(checks["estimate_total"], {"passed": 1})
                    self.assertEqual(checks["financial_total"], {"passed": 1})
                    self.assertTrue(
                        any(
                            f["type"] == "manual" and title.id in f["sources"]
                            for f in result["findings"]
                        )
                    )

    def test_actual_amount_without_a_distinct_year_is_not_implicit_invoice_month(self):
        docs = package(
            act=ACT, invoice=INVOICE.replace(MONTH, "За май").replace("3 600", "7 200")
        )
        result = run_archive(docs)
        self.assertFalse(conflicts(result))
        self.assertNotIn("invoice_total", [c["code"] for c in result["calculations"]])

    def test_amount_corresponds_to_period_in_invoice_line(self):
        docs = package(
            act=ACT, invoice=INVOICE.replace(MONTH, "Оказание услуг в мае 2025 года.")
        )
        result = run_archive(docs)
        self.assertIn("invoice_total", [c["code"] for c in result["calculations"]])

    def test_no_negative_amount_stripped_of_sign(self):
        result = run_archive(prose(due="-8000 руб."))
        self.assertFalse(conflicts(result))
        self.assertGreater(result["coverage"]["manual"], 0)

    def test_contract_kopecks_are_part_of_the_price(self):
        for separator in (" ", "\n", " и ", "\nи ", " и\n"):
            with self.subTest(separator=separator):
                docs = package()
                docs["contract"] = document(
                    "contract",
                    f"Договор № ПР-82/5 от 07.04.2025\nЦена договора составляет 100 рублей{separator}50 копеек.",
                    "Калькуляция\n1. Измерение  шт.  1  100,50  100,50\nИтого: 100,50",
                )
                result = run_archive(docs)
                price = next(
                    c for c in result["calculations"] if c["code"] == "estimate_price"
                )
                self.assertEqual(price["computed"], "100.50")
                self.assertTrue(price["matches"])

    def test_other_contract_does_not_supply_monthly_rate(self):
        docs = package()
        docs["contract"] = document(
            "contract",
            "Договор № Ц-90 от 01.04.2025",
            "Калькуляция\n2025\nМай  месяц  31  100,00\nИтого: 100,00",
        )
        result = run_archive(docs)
        self.assertEqual(conflicts(result), ["contract_ref"])
        self.assertNotIn("month_price", result["coverage"]["by_code"])
        self.assertTrue(result["coverage"]["by_code"]["estimate_total"]["passed"])
