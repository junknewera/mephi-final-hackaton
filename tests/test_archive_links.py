import unittest
from datetime import date

from auditor.archive import lines, period
from auditor.archive_links import check_links
from auditor.documents import Document, Fragment
from auditor.rules import Result
from auditor.rules_core import Field

HEADER = (
    "Финансовый отчёт за март 2025 г.\n"
    "Калькуляция                 Фактические затраты\n"
    "№ п/п  Услуга  Ед.  Кол-во  Стоимость, руб.  Документы  Стоимость, руб.  Лист"
)


def run_check(report_blocks, *attachment_pages, ocr=(), unverified_raster=(), period_field=None):
    parts = [
        Fragment(f"{page}.{idx}", f"стр. {page}", text, page, ocr=page in ocr)
        for page, blocks in enumerate((report_blocks, *attachment_pages), 1)
        for idx, text in enumerate(blocks, 1)
    ]
    doc = Document(
        "financial",
        "fin_report.pdf",
        parts,
        pages=1 + len(attachment_pages),
        unverified_raster_pages=set(unverified_raster),
    )
    docs = {"financial": doc}
    rows = {"financial": list(lines(doc))}
    covers = [r for r in rows["financial"] if r.page in (None, 1)]
    periods = {
        "financial": period_field
        if period_field is not None
        else period(covers, "financial")
    }
    result = Result(docs)
    check_links(result, docs, rows, periods)
    return result.finish()


class ArchiveLinksTests(unittest.TestCase):
    def assert_no_findings(self, output):
        self.assertEqual(output["findings"], [])

    def test_timesheet_t13_matching_period_ignores_next_month_compile_date(self):
        timesheet = (
            "Унифицированная форма № Т-13\nТАБЕЛЬ\nучета рабочего времени",
            "Номер документа  Дата составления  Отчетный период\nс  по",
            "3  01.04.2025  01.03.2025  31.03.2025",
            "Фамилия, инициалы  Табельный номер",
        )
        output = run_check(
            (HEADER, "1  Оплата труда  мес.  1  100 000,00  Табель № 3 от 01.04.2025  100 000,00  2"),
            timesheet,
        )
        self.assert_no_findings(output)
        codes = {c["code"] for c in output["comparisons"] if c["verdict"] == "covered"}
        self.assertIn("timesheet_period", codes)
        self.assertIn("archive_link", codes)

    def test_timesheet_t13_wrong_month_conflicts_with_both_refs(self):
        timesheet = (
            "ТАБЕЛЬ учета рабочего времени",
            "Номер документа\nДата составления\nОтчетный период\nс\nпо",
            "3\n01.03.2025\n01.02.2025\n28.02.2025",
            "Утверждаю 05.03.2025",
        )
        output = run_check(
            (HEADER, "1  Оплата труда  мес.  1  100 000,00  Табель № 3 от 01.03.2025  100 000,00  2"),
            timesheet,
        )
        findings = [f for f in output["findings"] if f["code"] == "timesheet_period"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["type"], "conflict")
        self.assertEqual(findings[0]["sources"], ["1.1", "2.3"])

    def test_timesheet_wrapped_month_and_multiple_timesheets(self):
        good_ts = ("Табель учета рабочего времени № 3 от 31.03.2025\nза март\n2025 г.",)
        bad_ts = ("Табель учета рабочего времени № 4 от 28.02.2025\nза февраль\n2025 г.",)
        output = run_check((HEADER,), good_ts, bad_ts)
        conflicts = [f for f in output["findings"] if f["code"] == "timesheet_period"]
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["sources"], ["1.1", "3.1"])
        covered = [
            c for c in output["comparisons"]
            if c["code"] == "timesheet_period" and c["verdict"] == "covered"
        ]
        self.assertEqual(len(covered), 1)
        self.assertEqual(covered[0]["evidence"], ["2.1"])

    def test_timesheet_quarterly_report_allows_inner_month(self):
        quarter = Field((date(2025, 1, 1), date(2025, 3, 31)), ("1.1",))
        ts = ("Табель учета рабочего времени № 2 от 28.02.2025 за февраль 2025 г.",)
        output = run_check((HEADER,), ts, period_field=quarter)
        self.assert_no_findings(output)
        self.assertTrue(
            any(c["code"] == "timesheet_period" and c["verdict"] == "covered" for c in output["comparisons"])
        )

    def test_salary_payment_next_month_date_with_matching_purpose_is_covered(self):
        payment = (
            "ПЛАТЕЖНОЕ ПОРУЧЕНИЕ № 000120  05.04.2025  электронно\nДата  Вид платежа",
            "Назначение платежа:\nПеречисление заработной платы за 2-ю половину\nмарта 2025 г. Без НДС.",
        )
        output = run_check(
            (HEADER, "1  Оплата труда  мес.  1  50 000,00  П/п № 120 от 05.04.2025  50 000,00  2"),
            payment,
        )
        self.assert_no_findings(output)
        codes = {c["code"] for c in output["comparisons"] if c["verdict"] == "covered"}
        self.assertIn("salary_payment_period", codes)
        self.assertIn("archive_link", codes)

    def test_salary_payment_wrong_month_in_wrapped_purpose_conflicts(self):
        payment = (
            "ПЛАТЕЖНОЕ ПОРУЧЕНИЕ № 120\n05.03.2025\nДата",
            "Назначение платежа\nПеречисление заработной платы сотрудникам по реестру № 4\nза февраль 2025 г. НДС не облагается.",
        )
        output = run_check(
            (HEADER, "1  Оплата труда  мес.  1  50 000,00  П/п № 120 от 05.03.2025  50 000,00  2"),
            payment,
        )
        findings = [f for f in output["findings"] if f["code"] == "salary_payment_period"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["type"], "conflict")
        self.assertEqual(findings[0]["sources"], ["1.1", "2.2"])

    def test_salary_advance_month_without_year_conflicts_when_month_differs(self):
        payment = (
            "ПЛАТЕЖНОЕ ПОРУЧЕНИЕ № 88 от 20.02.2025",
            "Назначение платежа: Аванс сотрудникам по ведомости № 1 за февраль",
        )
        output = run_check((HEADER,), payment)
        findings = [f for f in output["findings"] if f["code"] == "salary_payment_period"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["sources"], ["1.1", "2.2"])

    def test_non_salary_and_ambiguous_salary_payments_abstain(self):
        non_salary = (
            "ПЛАТЕЖНОЕ ПОРУЧЕНИЕ № 50 от 10.03.2025",
            "Назначение платежа: Оплата по счету № 15 от 01.03.2025 за февраль 2025 г.",
        )
        combined = (
            "ПЛАТЕЖНОЕ ПОРУЧЕНИЕ № 51 от 05.04.2025",
            "Назначение платежа: Заработная плата за февраль 2025 и март 2025 г.",
        )
        refund = (
            "ПЛАТЕЖНОЕ ПОРУЧЕНИЕ № 52 от 10.03.2025",
            "Назначение платежа: Возврат ошибочно перечисленной заработной платы за февраль 2025 г.",
        )
        output = run_check((HEADER,), non_salary, combined, refund)
        self.assert_no_findings(output)

    def test_valid_mixed_references_with_wraps_forms_and_leading_zeros(self):
        report = (
            HEADER,
            "1  Услуги  мес.  1  10 000,00  Бух. справка\n№ 7 от 31.03.2025  10 000,00  2",
            "2  Связь  услуга  1  2 160,00  Счёт на оплату № Б-41 / 2 от 10.03.26  2 160,00  3",
            "3  Монтаж  услуга  1  5 000,00  Акт № Т-73от\n09.03.25  5 000,00  4",
            "4  Оплата  услуга  1  5 000,00  П/п № 85 от 04.04.2025  5 000,00  5",
            "Расчетный счет № 40702810100000001234",
        )
        output = run_check(
            report,
            ("Бухгалтерская справка № 7\nот 31.03.2025", "Расчет затрат"),
            ("Счет на оплату № б-41/2 от 10.03.2026", "Всего к оплате: 2 160,00"),
            ("Акт выполненных работ № Т-73 от 9 марта 2025 г.", "Итого: 5 000,00"),
            (
                "ПЛАТЕЖНОЕ ПОРУЧЕНИЕ № 000085  04.04.2025  электронно",
                "Назначение платежа: Оплата по счету № Б-41/2 от 10.03.2026",
            ),
        )
        self.assert_no_findings(output)
        covered = [c for c in output["comparisons"] if c["code"] == "archive_link" and c["verdict"] == "covered"]
        self.assertEqual(len(covered), 4)

    def test_date_mismatch_among_multiple_documents_of_same_type(self):
        report = (
            HEADER,
            "1  Услуга А  услуга  1  1 000,00  П/п № 101 от 05.03.2025  1 000,00  2",
            "2  Услуга Б  услуга  1  2 000,00  П/п № 102 от 15.03.2025  2 000,00  3",
            "3  Услуга В  услуга  1  3 000,00  П/п № 103 от 25.03.2025  3 000,00  4",
        )
        output = run_check(
            report,
            ("ПЛАТЕЖНОЕ ПОРУЧЕНИЕ № 101 от 05.03.2025",),
            ("ПЛАТЕЖНОЕ ПОРУЧЕНИЕ № 102 от 16.03.2025",),
            ("ПЛАТЕЖНОЕ ПОРУЧЕНИЕ № 103 от 25.03.2025",),
        )
        self.assertEqual(len(output["findings"]), 1)
        finding = output["findings"][0]
        self.assertEqual(finding["code"], "archive_link_date")
        self.assertEqual(finding["type"], "conflict")
        self.assertEqual(finding["sources"], ["1.3", "3.1"])

    def test_wrong_explicit_page_number_conflicts_with_both_refs(self):
        report = (
            HEADER,
            "1  Услуга А  услуга  1  1 000,00  Табель № 3 от 31.03.2025  1 000,00  2",
            "2  Услуга Б  услуга  1  2 000,00  Бух. справка № 7 от 31.03.2025  2 000,00  4",
        )
        output = run_check(
            report,
            ("Табель учета рабочего времени № 3 от 31.03.2025 за март 2025 г.",),
            ("Бухгалтерская справка № 7 от 31.03.2025",),
            ("Счет на оплату № 99 от 12.03.2025",),
        )
        page_conflicts = [f for f in output["findings"] if f["code"] == "archive_link_page"]
        self.assertEqual(len(page_conflicts), 1)
        self.assertEqual(page_conflicts[0]["sources"], ["1.3", "3.1"])

    def test_number_mismatch_on_explicit_page_and_unique_date_match(self):
        report = (
            HEADER,
            "1  Услуга А  услуга  1  1 000,00  Бух. справка № 7 от 31.03.2025 (стр. 2)  1 000,00",
            "2  Услуга Б  услуга  1  2 000,00  Акт № 12 от 31.03.2025  2 000,00",
        )
        output = run_check(
            report,
            ("Бухгалтерская справка № 9 от 31.03.2025",),
            ("Акт выполненных работ № 14 от 31.03.2025",),
        )
        num_conflicts = [f for f in output["findings"] if f["code"] == "archive_link_number"]
        self.assertEqual(len(num_conflicts), 2)
        self.assertCountEqual(
            [f["sources"] for f in num_conflicts],
            [["1.2", "2.1"], ["1.3", "3.1"]],
        )

    def test_multipage_attachment_and_relative_page_numbering_do_not_false_positive(self):
        # Относительная нумерация приложений (лист 1 -> PDF стр. 2, лист 2-3 -> PDF стр. 3-4).
        report = (
            HEADER,
            "1  Справка  услуга  1  1 000,00  Бух. справка № 7 от 31.03.2025  1 000,00  1",
            "2  Табель  мес.  1  5 000,00  Табель № 3 от 31.03.2025  5 000,00  3",
        )
        output = run_check(
            report,
            ("Бухгалтерская справка № 7 от 31.03.2025",),
            ("Табель учета рабочего времени № 3 от 31.03.2025 за март 2025 г.",),
            ("Продолжение таблицы табеля: Иванов И.И. 21 день",),
        )
        self.assert_no_findings(output)

    def test_ocr_page_abstains_without_warnings(self):
        report = (
            HEADER,
            "1  Услуга  услуга  1  1 000,00  П/п № 120 от 04.04.2025  1 000,00  3",
        )
        output = run_check(
            report,
            ("ПЛАТЕЖНОЕ ПОРУЧЕНИЕ № 120 от 05.04.2025",),
            ("ПЛАТЕЖНОЕ ПОРУЧЕНИЕ № 120 от 04.04.2025",),
            ocr=(3,),
        )
        self.assert_no_findings(output)

    def test_missing_attachment_never_emits_generic_warning(self):
        report = (
            HEADER,
            "1  Услуга  услуга  1  1 000,00  Счет на оплату № 404 от 10.03.2025  1 000,00",
        )
        output = run_check(
            report,
            ("Акт выполненных работ № 1 от 31.03.2025",),
        )
        self.assert_no_findings(output)

    def test_t13_below_multiline_requisites_block_detects_period_mismatch_and_match(self):
        requisites = "\n".join(f"Реквизит {i}: значение {i}" for i in range(1, 13))
        bad_t13 = (
            requisites,
            "Номер  Дата  Отчетный период",
            "документа составления с по",
            "ТАБЕЛЬ  01.03.2025  01.02.2025  28.02.2025",
            "учёта рабочего времени",
        )
        output = run_check((HEADER,), bad_t13)
        findings = [f for f in output["findings"] if f["code"] == "timesheet_period"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["type"], "conflict")
        self.assertEqual(findings[0]["sources"], ["1.1", "2.4"])

        good_t13 = (
            requisites,
            "Номер  Дата  Отчетный период",
            "документа составления с по",
            "ТАБЕЛЬ  01.04.2025  01.03.2025  31.03.2025",
            "учёта рабочего времени",
        )
        ok_output = run_check((HEADER,), good_t13)
        self.assert_no_findings(ok_output)
        self.assertTrue(
            any(c["code"] == "timesheet_period" and c["verdict"] == "covered" for c in ok_output["comparisons"])
        )

    def test_accounting_note_conflicting_requests_same_contract_without_num_sign(self):
        note = (
            "Бухгалтерская справка № 7 от 31.03.2025",
            "Расчёт затрат по заявке № 12 к договору Д-45/2025 от 01.02.2025",
            "В рамках работ по заявке № 15 к договору № Д-45/2025 начислены расходы.",
        )
        output = run_check((HEADER,), note)
        findings = [f for f in output["findings"] if f["code"] == "accounting_note_request"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["type"], "conflict")
        self.assertEqual(findings[0]["sources"], ["2.2", "2.3"])

    def test_accounting_note_matching_or_multirequest_abstains(self):
        same_req = (
            "Бухгалтерская справка от 31.03.2025",
            "По заявке № 12 к договору Д-45/2025",
            "Подтверждение по заявке № 12 к договору № Д-45/2025",
        )
        multi_req = (
            "Бухгалтерская справка № 8 от 31.03.2025",
            "Ведомость по нескольким заявкам к договору Д-45/2025",
            "По заявке № 12 к договору Д-45/2025 — 1000 руб.",
            "По заявке № 15 к договору Д-45/2025 — 2000 руб.",
        )
        different_works = (
            "Бухгалтерская справка № 9 от 31.03.2025",
            "1. Работы по заявке № 12 к договору Д-45/2025",
            "2. Услуги по заявке № 15 к договору Д-45/2025",
        )
        different_contracts = (
            "Бухгалтерская справка № 10 от 31.03.2025",
            "По заявке № 12 к договору Д-45/2025",
            "По заявке № 15 к договору Д-99/2025",
        )
        output = run_check((HEADER,), same_req, multi_req, different_works, different_contracts)
        self.assert_no_findings(output)
        self.assertTrue(
            any(c["code"] == "accounting_note_request" and c["verdict"] == "covered" for c in output["comparisons"])
        )

    def test_wrapped_alnum_timesheet_vs_ocr_header_emits_targeted_manual(self):
        report = (
            HEADER,
            "Табель учета рабочего времени 12БВ-\n"
            "1  Оплата труда  мес.  1  100 000,00  100 000,00  2\n"
            "12345 от\n"
            "31.03.2025",
        )
        output = run_check(report, ("ТАБЕЛЬ 123БВ-12345",), ocr=(2,))
        findings = [f for f in output["findings"] if f["code"] == "timesheet_ocr_number"]
        self.assertEqual(len(findings), 1)
        finding = findings[0]
        self.assertEqual(finding["type"], "manual")
        self.assertEqual(finding["sources"], ["1.2", "2.1"])
        self.assertIn("12бв-12345", finding["explanation"])
        self.assertIn("123бв-12345", finding["explanation"])

    def test_ocr_timesheet_leading_zero_significant_and_confusables_ignored(self):
        # Ведущий ноль в буквенно-цифровом префиксе до дефиса значим -> адресная ручная рекомендация.
        lead_zero_report = (
            HEADER,
            "1  Оплата труда  мес.  1  100 000,00  Табель учета рабочего времени 012БВ-12345 от 31.03.2025  100 000,00  2",
        )
        out_zero = run_check(lead_zero_report, ("ТАБЕЛЬ 12БВ-12345",), ocr=(2,))
        self.assertEqual(len(out_zero["findings"]), 1)
        self.assertEqual(out_zero["findings"][0]["type"], "manual")
        self.assertEqual(out_zero["findings"][0]["sources"], ["1.2", "2.1"])

        # Похожие символы OCR (В/8, З/3, О/0, латинский омограф B) -> воздерживаемся.
        for ocr_title in ("ТАБЕЛЬ 12Б8-12З45", "ТАБЕЛЬ 12БB-12345"):
            with self.subTest(ocr_title=ocr_title):
                report = (
                    HEADER,
                    "1  Оплата труда  мес.  1  100 000,00  Табель учета рабочего времени 12БВ-12345 от 31.03.2025  100 000,00  2",
                )
                self.assert_no_findings(run_check(report, (ocr_title,), ocr=(2,)))

        report_o = (
            HEADER,
            "1  Оплата труда  мес.  1  100 000,00  Табель учета рабочего времени 12ОВ-01234 от 31.03.2025  100 000,00  2",
        )
        self.assert_no_findings(run_check(report_o, ("ТАБЕЛЬ 120B-01234",), ocr=(2,)))

    def test_simple_timesheet_number_mismatch_with_explicit_page(self):
        report = (
            HEADER,
            "1  Оплата труда  мес.  1  100 000,00  Табель № 3 от 31.03.2025  100 000,00  2",
        )
        output = run_check(
            report,
            ("Табель учета рабочего времени № 4 от 31.03.2025 за март 2025 г.",),
        )
        num_conflicts = [f for f in output["findings"] if f["code"] == "archive_link_number"]
        self.assertEqual(len(num_conflicts), 1)
        self.assertEqual(num_conflicts[0]["type"], "conflict")
        self.assertEqual(num_conflicts[0]["sources"], ["1.2", "2.1"])

    def test_mixed_unverified_raster_accounting_note_checks_requests_without_lifting_protection(self):
        report = (
            HEADER,
            "1  Услуга  услуга  1  1 000,00  П/п № 120 от 04.04.2025  1 000,00  2",
        )
        mixed_note = (
            "Бухгалтерская справка № 7 от 31.03.2025",
            "Расчёт по заявке № 12 к договору Д-45/2025",
            "Затраты по заявке № 15 к договору № Д-45/2025",
        )
        output = run_check(report, mixed_note, unverified_raster=(2,))
        # Внутренняя сверка заявок по native-строкам смешанной страницы срабатывает.
        acc_conflicts = [f for f in output["findings"] if f["code"] == "accounting_note_request"]
        self.assertEqual(len(acc_conflicts), 1)
        self.assertEqual(acc_conflicts[0]["sources"], ["2.2", "2.3"])
        # Защита от ложных page/link-конфликтов на unverified_raster_pages сохраняется.
        self.assertEqual(len(output["findings"]), 1)

    def test_broken_multiline_timesheet_across_columns_and_ocr_letter_digit_confusables(self):
        report = (
            HEADER,
            "Табель учета\n"
            "Колонка А: пояснение\n"
            "рабочего\n"
            "времени 10ВГ-\n"
            "1  Оплата труда  мес.  1  100 000,00  100 000,00  2\n"
            "42352 от\n"
            "примечание по строке\n"
            "31.03.2025",
        )
        # Разная длина значимого префикса -> адресная ручная рекомендация с обоими значениями.
        out_diff = run_check(report, ("ТАБЕЛЬ 100ВГ-42352",), ocr=(2,))
        findings = [f for f in out_diff["findings"] if f["code"] == "timesheet_ocr_number"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["type"], "manual")
        self.assertEqual(findings[0]["sources"], ["1.2", "2.1"])
        self.assertIn("10вг-42352", findings[0]["explanation"])
        self.assertIn("100вг-42352", findings[0]["explanation"])

        # Равный суффикс и разница лишь в одном похожем символе (В/8, Г/7, Б/6) -> без сигнала.
        for ocr_title in ("ТАБЕЛЬ 108Г-42352", "ТАБЕЛЬ 10В7-42352"):
            with self.subTest(ocr_title=ocr_title):
                self.assert_no_findings(run_check(report, (ocr_title,), ocr=(2,)))

        report_b = (
            HEADER,
            "1  Оплата труда  мес.  1  100 000,00  Табель учета рабочего времени 12БВ-12345 от 31.03.2025  100 000,00  2",
        )
        self.assert_no_findings(run_check(report_b, ("ТАБЕЛЬ 126В-12345",), ocr=(2,)))

    def test_single_line_timesheet_ref_after_cover_detects_number_mismatch(self):
        output = run_check(
            ("Финансовый отчёт за февраль 2027 г.",),
            ("Табель № Л-808 от 28.02.2027, стр. 3",),
            ("Табель учета рабочего времени № Л-909 от 28.02.2027 за февраль 2027 г.",),
        )
        num_conflicts = [f for f in output["findings"] if f["code"] == "archive_link_number"]
        self.assertEqual(len(num_conflicts), 1)
        self.assertEqual(num_conflicts[0]["type"], "conflict")
        self.assertEqual(num_conflicts[0]["sources"], ["2.1", "3.1"])

    def test_ocr_leading_vertical_stroke_abstains_while_other_diffs_still_flag(self):
        report = (
            HEADER,
            "1  Оплата труда  мес.  1  100 000,00  Табель учета рабочего времени 12БВ-12345 от 31.03.2025  100 000,00  2",
        )
        # Лишний вертикальный штрих (1/l/I) только слева в OCR при совпадении скелета (вкл. Б/6) -> воздерживаемся.
        for ocr_title in (
            "ТАБЕЛЬ 112БВ-12345",
            "ТАБЕЛЬ l12БВ-12345",
            "ТАБЕЛЬ I12БB-12345",
            "ТАБЕЛЬ 1126В-12345",
        ):
            with self.subTest(abstain=ocr_title):
                self.assert_no_findings(run_check(report, (ocr_title,), ocr=(2,)))

        # Контроль: лишний ведущий 0/2, лишний 1 + другое отличие, или лишний 1 в native (не в OCR) -> всё ещё manual.
        for ocr_title in ("ТАБЕЛЬ 012БВ-12345", "ТАБЕЛЬ 212БВ-12345", "ТАБЕЛЬ 112БВ-12346"):
            with self.subTest(manual_ocr=ocr_title):
                out = run_check(report, (ocr_title,), ocr=(2,))
                self.assertEqual(len(out["findings"]), 1)
                self.assertEqual(out["findings"][0]["type"], "manual")
                self.assertEqual(out["findings"][0]["code"], "timesheet_ocr_number")

        rev_report = (
            HEADER,
            "1  Оплата труда  мес.  1  100 000,00  Табель учета рабочего времени 112БВ-12345 от 31.03.2025  100 000,00  2",
        )
        out_rev = run_check(rev_report, ("ТАБЕЛЬ 12БВ-12345",), ocr=(2,))
        self.assertEqual(len(out_rev["findings"]), 1)
        self.assertEqual(out_rev["findings"][0]["type"], "manual")

        # Для native-native правило не применяется: сохраняется conflict.
        out_native = run_check(
            report,
            ("Табель учета рабочего времени № 112БВ-12345 от 31.03.2025 за март 2025 г.",),
        )
        num_conflicts = [f for f in out_native["findings"] if f["code"] == "archive_link_number"]
        self.assertEqual(len(num_conflicts), 1)
        self.assertEqual(num_conflicts[0]["type"], "conflict")


if __name__ == "__main__":
    unittest.main()
