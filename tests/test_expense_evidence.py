import unittest

from auditor.documents import Document, Fragment
from auditor.expense_evidence import check_expense_evidence
from auditor.rules import Result

HEADER = """Калькуляция                 Фактические затраты
№  Услуга  Ед.  Кол-во  Стоимость, руб.  Документы  Стоимость, руб.  Лист"""
ACT = "Акт выполненных работ № Т-73 от 9 августа 2026 г."
TOTAL = "Всего к оплате:   1 800,00   360,00   2 160,00"
INVOICE = "Счёт на оплату № Б-41/2 от 10.08.2026"
PAYMENT = "Платёжное поручение № 805 от 12.08.2026"


def row(reference=INVOICE, amount="2 160,00"):
    return f"1  Монтаж  услуга  1  5 400,00  {reference}  {amount}  7"


def check(rows, *pages, header=HEADER, ocr=()):
    parts = [
        Fragment(f"{page}.{index}", "", text, page, ocr=page in ocr)
        for page, blocks in enumerate(((header, *rows), *pages), 1)
        for index, text in enumerate(blocks, 1)
    ]
    doc = Document("financial", "отчёт.pdf", parts, pages=1 + len(pages))
    result = Result({"financial": doc})
    check_expense_evidence(result, doc)
    return result.finish()


class ExpenseEvidenceTests(unittest.TestCase):
    def assert_skipped(self, output):
        self.assertFalse(output["findings"])
        self.assertFalse(output["calculations"])
        self.assertFalse(output["comparisons"])

    def test_selects_by_kind_number_and_date_independently_of_order(self):
        second = INVOICE.replace("10.08", "11.08")
        output = check(
            [row(), row(second, "720,05"), row(PAYMENT, "451-98")],
            (second, "Итого к оплате: 720.05 руб."),
            (PAYMENT, "Сумма 451-98", "Назначение платежа: Оплата по договору"),
            (INVOICE, "Итого: 1 800,00\nНДС: 360,00", "Всего к оплате: 2160,00"),
        )
        self.assertFalse(output["findings"])
        self.assertEqual(len(output["calculations"]), 3)
        self.assertCountEqual(
            [(c["claimed"], *c["sources"]) for c in output["calculations"] if c["matches"]],
            [("2160.00", "4.3", "1.2"), ("720.05", "2.2", "1.3"), ("451.98", "3.2", "1.4")],
        )

    def test_substitution_in_one_invoice_cites_row_title_and_payable(self):
        output = check(
            [row(), row(PAYMENT, "451,98")],
            (INVOICE, "Итого: 2160,00", "Всего к оплате: 2 160,01"),
            (PAYMENT, "Сумма: 451,98"),
        )
        finding, = output["findings"]
        self.assertEqual(finding["type"], "amount")
        self.assertEqual(finding["calculation"]["delta"], "-0.01")
        self.assertCountEqual(finding["sources"], ["1.2", "2.1", "2.3"])

    def test_wrapped_act_uses_gross_amount_not_estimate_tax_or_payment(self):
        for middle, after in (("09.08.26, Счёт № 42 от 10.08.26", ""),
                              ("", "\nуслуги    09.08.26, Счёт № 42 от 10.08.26")):
            block = "П/п № 8 от 12.08.26, Акт № Т-73от\n" + row(middle) + after
            with self.subTest(middle=middle):
                output = check([block], (ACT, TOTAL), ("Счёт № 42 от 10.08.2026", "К оплате: 800,00"))
                self.assertFalse(output["findings"])
                calculation, = output["calculations"]
                self.assertTrue(calculation["matches"])
                self.assertEqual(calculation["computed"], "2160.00")
                changed = check([block.replace("2 160,00", "2 060,00")], (ACT, TOTAL))
                finding, = changed["findings"]
                self.assertEqual(finding["calculation"]["delta"], "-100.00")
                self.assertCountEqual(finding["sources"], ["1.2", "2.1", "2.2"])

    def test_no_link_by_number_alone_contract_or_payment_purpose(self):
        for title in (
            INVOICE.replace("10.08", "11.08"), INVOICE.replace("41/2", "41/21"),
            INVOICE.replace("Счёт на оплату", "Договор"), INVOICE.split(" от")[0],
            INVOICE.replace("Счёт на оплату", "Акт"), "Основание: " + INVOICE,
        ):
            with self.subTest(title=title):
                self.assert_skipped(check([row()], (title, "К оплате: 700,00")))
        invalid = INVOICE.replace("10.08", "31.02")
        self.assert_skipped(check([row(invalid)], (invalid, "К оплате: 700,00")))

    def test_repeated_invoice_is_skipped_even_when_second_expense_cannot_be_read(self):
        bill = (INVOICE, "Всего к оплате: 2 660,00")
        for other in (
            row(amount="500"),
            row(amount="?"),
            f"Другая строка  {INVOICE}  500,00",
            "Счет № Б-41/2 от 10.08.26  нет суммы",
        ):
            with self.subTest(other=other):
                self.assert_skipped(check([row(), other], bill))
                self.assert_skipped(check([other + "\n" + row()], bill))

    def test_unreadable_repeat_does_not_hide_an_independent_discrepancy(self):
        output = check(
            [row(), row(amount="500"), row(PAYMENT, "451,98")],
            (INVOICE, "Всего к оплате: 2 660,00"),
            (PAYMENT, "Сумма: 451,99"),
        )
        calculation, = output["calculations"]
        self.assertEqual(calculation["delta"], "-0.01")
        self.assertEqual(calculation["sources"], ["3.2", "1.4"])

    def test_ambiguous_or_incomparable_amounts_are_silent(self):
        bill = (INVOICE, "Всего к оплате: 80,00")
        for output in (
            check([row(), row(amount="110,00")], bill),
            check([row()], bill, bill),
            check([row()], (*bill, "К оплате: 60,00")),
            check([row()], (*bill, ACT, TOTAL)),
            check([row()], (INVOICE, "Итого: 80,00", "НДС: 16,00")),
            check([row()], (*bill, "Частичная оплата")),
            check([row()], bill, ocr=(2,)),
            check([row()], bill, header=HEADER + "  К зачёту, руб."),
            check([row()], bill, header=HEADER + " без НДС"),
            check([row(INVOICE + ", " + PAYMENT)], bill),
            check([row(PAYMENT)], (PAYMENT, "Сумма: 500,00", "Заработная плата")),
            check([row("Табель, " + PAYMENT)], (PAYMENT, "Сумма: 500,00")),
            check([row(ACT)], (ACT, TOTAL.replace("360,00", "365,00"))),
            check([row()], (INVOICE,), ("К оплате: 80,00",)),
            check([row(), *bill]),
        ):
            with self.subTest(case=output["coverage"]["by_code"]):
                self.assert_skipped(output)
