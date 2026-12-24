import json
import shutil
import subprocess
import unittest
from datetime import date
from pathlib import Path

from auditor.archive import lines, run_archive
from auditor.archive_checks import extract_period
from auditor.documents import Document, Fragment

ROOT = Path(__file__).resolve().parents[1]
REF = "Договор № К-45/25 от 07.04.2025"


def doc(role: str, *pages: str, ocr_pages: set[int] | None = None) -> Document:
    ocr_pages = ocr_pages or set()
    parts = [
        Fragment(
            f"{role}:{page}:{idx}",
            f"стр. {page}, абзац {idx}",
            block,
            page,
            ocr=page in ocr_pages,
        )
        for page, text in enumerate(pages, 1)
        for idx, block in enumerate(text.split("\n\n"), 1)
    ]
    return Document(role, f"{role}.pdf", parts, pages=len(pages))


def base_pack(**overrides: Document) -> dict[str, Document]:
    docs = {
        "contract": doc("contract", REF),
        "financial": doc("financial", f"Финансовый отчёт\n{REF}\nза май 2025 г."),
        "report": doc(
            "report",
            f"Содержательный отчёт\n{REF}\nПериод: с 01.05.2025 по 31.05.2025",
            "Описание выполненных работ.",
        ),
    }
    docs.update(overrides)
    return docs


def conflict_codes(result: dict) -> list[str]:
    return [f["code"] for f in result["findings"] if f["type"] != "manual"]


class CoverPeriodTests(unittest.TestCase):
    def test_multiline_russian_and_shorthand_cover_periods(self):
        cases = (
            "Отчётный период:\n\nс «01» мая\n2025 года\n\nпо «31» мая 2025 г.",
            'Содержательный отчёт\nс "01" по "31" мая 2025 года',
            "Финансовый отчёт\nс 01 мая\nпо 31 мая 2025 г.",
            "Отчёт за период\nс 01.05 по 31.05.2025",
            "Отчёт о результатах\nс 01 мая 2025 года по 31 мая 2025 года",
            "Отчёт за\nмай 2025 года",
            "Период 01.05.2025 - 31.05.2025",
            "Содержательный отчёт\n01.05.2025 - 31.05.2025",
        )
        for cover in cases:
            with self.subTest(cover=cover):
                d = doc("report", f"{REF}\n{cover}")
                field = extract_period(lines(d), "report")
                self.assertEqual(field.value, (date(2025, 5, 1), date(2025, 5, 31)))
                self.assertTrue(field.refs)
                result = run_archive(base_pack(report=d))
                self.assertNotIn("archive_period", conflict_codes(result))
                self.assertEqual(
                    result["coverage"]["by_code"]["archive_period"], {"passed": 1}
                )

    def test_multi_month_cover_period_and_mismatch(self):
        fin = doc("financial", f"Финансовый отчёт\n{REF}\nза май - июнь 2025 года")
        rep = doc(
            "report",
            f"Содержательный отчёт\n{REF}\nОтчётный период: с 01 мая по 30 июня 2025 г.",
        )
        result = run_archive(base_pack(financial=fin, report=rep))
        self.assertEqual(result["coverage"]["by_code"]["archive_period"], {"passed": 1})

        rep_bad = doc(
            "report",
            f"Содержательный отчёт\n{REF}\nОтчётный период: с 01 июня по 30 июня 2025 г.",
        )
        result_bad = run_archive(base_pack(financial=fin, report=rep_bad))
        self.assertEqual(conflict_codes(result_bad), ["archive_period"])
        finding = next(
            f for f in result_bad["findings"] if f["code"] == "archive_period"
        )
        self.assertEqual(set(finding["sources"]), {"financial:1:1", "report:1:1"})

    def test_invalid_or_ambiguous_cover_period_is_manual_not_conflict(self):
        ambiguous_covers = (
            "Отчётный период: с 31.05.2025 по 01.05.2025",
            "Отчётный период: с 01.02.2025 по 29.02.2025",
            "Отчёт за май 2025 г.\n\nПериод: с 01.06.2025 по 30.06.2025",
            "Отчётный период: с 01.05.2025 по 31.05.2025 или с 01.06.2025 по 30.06.2025",
        )
        for cover in ambiguous_covers:
            with self.subTest(cover=cover):
                rep = doc("report", f"{REF}\n{cover}")
                result = run_archive(base_pack(report=rep))
                self.assertNotIn("archive_period", conflict_codes(result))
                manuals = [
                    f
                    for f in result["findings"]
                    if f["code"] == "archive_period" and f["type"] == "manual"
                ]
                self.assertEqual(len(manuals), 1)
                self.assertTrue(any(s.startswith("report:1:") for s in manuals[0]["sources"]))


class ServiceVsPaymentPeriodTests(unittest.TestCase):
    def test_payment_dates_and_deadlines_are_not_confused_with_service_period(self):
        invoice = doc(
            "invoice",
            f"Счёт на оплату № 15 от 02.06.2025\n{REF}\n"
            "Срок оплаты: до 10.06.2025\n"
            "Срок оплаты услуг: с 02.06.2025 по 10.06.2025\n"
            "Оплатить в июне 2025 года\n"
            "Оказание услуг за май 2025 г.\n"
            "Всего к оплате: 5 000,00 руб.",
        )
        payment = doc(
            "payment",
            "Платёжное поручение № 8 от 05.06.2025\n"
            "Дата платежа: 05.06.2025\n"
            "Основание: Счёт № 15 от 02.06.2025\n"
            "Назначение платежа: оплата услуг за май 2025 года.\n"
            "Сумма: 5 000,00",
        )
        result = run_archive(base_pack(invoice=invoice, payment=payment))
        self.assertNotIn("archive_period", conflict_codes(result))
        self.assertEqual(result["coverage"]["by_code"]["archive_period"], {"passed": 1})

    def test_invoice_and_payment_without_service_period_produce_no_false_conflict(self):
        invoice = doc(
            "invoice",
            f"Счёт на оплату № 15 от 02.06.2025\n{REF}\n"
            "Срок оплаты с 02.06.2025 по 10.06.2025\n"
            "Счёт действителен с 02.06.2025 по 07.06.2025\n"
            "Всего к оплате: 5 000,00 руб.",
        )
        payment = doc(
            "payment",
            "Платёжное поручение № 8 от 05.06.2025\n"
            "Основание: Счёт № 15 от 02.06.2025\n"
            "Сумма: 5 000,00",
        )
        result = run_archive(base_pack(invoice=invoice, payment=payment))
        self.assertNotIn("archive_period", conflict_codes(result))

    def test_mismatched_multiline_service_period_in_invoice_act_upd_payment(self):
        docs_cases = {
            "invoice": doc(
                "invoice",
                f"Счёт № 15 от 31.05.2025\n{REF}\nВсего к оплате: 5 000,00 руб.",
                "1  Услуги сопровождения\n\nза период с 01.06.2025\nпо 30.06.2025  усл.  1  5 000,00",
            ),
            "act": doc(
                "act",
                f"Акт № 3 от 31.05.2025\n{REF}\n"
                "Срок оказания услуг по договору с 01.05.2025 по 31.07.2025\n"
                "Сумма, подлежащая уплате исполнителю: 5 000 рублей 00 копеек.",
                "Фактический срок оказания услуг:\nс 01 июня 2025 г.\nпо 30 июня 2025 г.",
            ),
            "upd": doc(
                "upd",
                f"Универсальный передаточный документ\nОснование: {REF}\n"
                "Период к оплате:\nиюнь 2025 г.\nВсего к оплате (9) 4 000,00 X 1 000,00 5 000,00",
            ),
            "payment": doc(
                "payment",
                "Платёжное поручение № 8 от 05.06.2025\n"
                "Назначение платежа: оплата оказанных услуг\nза июнь 2025 года",
            ),
        }
        for role, extra_doc in docs_cases.items():
            with self.subTest(role=role):
                result = run_archive(base_pack(**{role: extra_doc}))
                self.assertIn("archive_period", conflict_codes(result))
                finding = next(
                    f for f in result["findings"] if f["code"] == "archive_period"
                )
                self.assertTrue(
                    any(s.startswith(f"{role}:") for s in finding["sources"]),
                    finding["sources"],
                )

    def test_invoice_yearless_service_month_outside_agreed_period(self):
        fin = doc("financial", f"Финансовый отчёт\n{REF}\nза май 2028 г.")
        rep = doc(
            "report",
            f"Содержательный отчёт\n{REF}\nПериод 01.05.2028 - 31.05.2028",
        )
        inv = doc(
            "invoice",
            f"Счёт № 7 от 31.05.2028\nОснование: {REF}\n"
            "1  Информационное сопровождение (за март)  усл.  1  5 000,00\n"
            "Всего к оплате: 5 000,00 руб.",
        )
        result = run_archive(base_pack(financial=fin, report=rep, invoice=inv))
        self.assertIn("invoice_period_month", conflict_codes(result))
        finding = next(
            f for f in result["findings"] if f["code"] == "invoice_period_month"
        )
        self.assertIn("financial:1:1", finding["sources"])
        self.assertIn("invoice:1:1", finding["sources"])
        self.assertNotIn("invoice_total", [c["code"] for c in result["calculations"]])

        inv_after_header = doc(
            "invoice",
            f"Счёт на оплату № 7 от 31.05.2028\n"
            "Услуги диспетчера (за январь)\n"
            f"Основание: {REF}\n"
            "Всего к оплате: 5 000,00 руб.",
        )
        res_header = run_archive(
            base_pack(financial=fin, report=rep, invoice=inv_after_header)
        )
        self.assertIn("invoice_period_month", conflict_codes(res_header))

    def test_invoice_yearless_month_ignores_matching_payment_multi_or_ambiguous(self):
        fin = doc("financial", f"Финансовый отчёт\n{REF}\nза май 2028 г.")
        rep = doc("report", f"Содержательный отчёт\n{REF}\nза май 2028 г.")
        negative_invoices = (
            "1  Информационное сопровождение (за май)  усл.  1  5 000,00",
            "Оплата за март. Остаток за март. Выставление счета за март.",
            "1  Услуга А (за март)  усл.  1  2 000,00\n2  Услуга Б  усл.  1  3 000,00",
            "1  Услуга А (за март) и (за апрель)  усл.  1  5 000,00",
            "Неустойка по договору (за март)  5 000,00",
            "Компенсация расходов (за март)  5 000,00",
            "Погашение долга (за март)  5 000,00",
            "Пени за просрочку (за март)  5 000,00",
            "Неустойка по договору\n(за март)  5 000,00",
        )
        for body in negative_invoices:
            with self.subTest(body=body):
                inv = doc(
                    "invoice",
                    f"Счёт № 7 от 31.05.2028\nОснование: {REF}\n{body}\nВсего к оплате: 5 000,00 руб.",
                )
                result = run_archive(base_pack(financial=fin, report=rep, invoice=inv))
                self.assertNotIn("invoice_period_month", conflict_codes(result))

    def test_act_conflicting_actual_periods_emit_explicit_conflict_not_contract_term(self):
        act_conflict = doc(
            "act",
            f"Акт № 3 от 31.05.2025\n{REF}\n"
            "Срок оказания услуг по договору с 01.01.2025 по 31.12.2025\n"
            "Фактический срок оказания услуг с 01.05.2025 по 31.05.2025\n\n"
            "За период с 01.03.2025 по 31.03.2025\n"
            "Сумма, подлежащая уплате исполнителю: 5 000 рублей 00 копеек.",
        )
        result = run_archive(base_pack(act=act_conflict))
        self.assertIn("act_internal_period", conflict_codes(result))
        finding = next(
            f for f in result["findings"] if f["code"] == "act_internal_period"
        )
        self.assertEqual(set(finding["sources"]), {"act:1:1", "act:1:2"})
        self.assertNotIn("01.01.2025", finding["explanation"])

        act_ok = doc(
            "act",
            f"Акт № 3 от 31.05.2025\n{REF}\n"
            "Срок оказания услуг по договору с 01.01.2025 по 31.12.2025\n"
            "Фактический срок оказания услуг с 01.05.2025 по 31.05.2025\n"
            "Сумма, подлежащая уплате исполнителю: 5 000 рублей 00 копеек.",
        )
        self.assertNotIn("act_internal_period", conflict_codes(run_archive(base_pack(act=act_ok))))

    def test_act_different_stage_or_work_periods_are_not_conflict(self):
        act_stages = doc(
            "act",
            f"Акт № 4 от 31.05.2025\n{REF}\n"
            "1. Этап 1: подготовка материалов за период с 01.05.2025 по 10.05.2025\n"
            "2. Этап 2: проведение мероприятия за период с 11.05.2025 по 20.05.2025\n"
            "Фактический срок оказания услуг с 01.05.2025 по 31.05.2025\n"
            "Сумма, подлежащая уплате исполнителю: 5 000 рублей 00 копеек.",
        )
        result = run_archive(base_pack(act=act_stages))
        self.assertNotIn("act_internal_period", conflict_codes(result))
        self.assertNotIn("archive_period", conflict_codes(result))

    def test_act_numbered_preamble_clause_preserves_general_period(self):
        act_preamble = doc(
            "act",
            "Акт сдачи-приемки услуг\n"
            "1. В соответствии с условиями договора от 07.04.2025 № К-45/25 "
            "исполнителем оказаны услуги за период с 01.06.2025 по\n"
            "30.06.2025.\n"
            "Сумма, подлежащая уплате исполнителю: 5 000 рублей 00 копеек.",
        )
        self.assertEqual(
            extract_period(lines(act_preamble), "act").value,
            (date(2025, 6, 1), date(2025, 6, 30)),
        )
        result = run_archive(base_pack(act=act_preamble))
        self.assertIn("archive_period", conflict_codes(result))


class InvalidTimeTests(unittest.TestCase):
    def test_detects_hh_mmm_with_time_context_and_multiline_table(self):
        report = doc(
            "report",
            f"Содержательный отчёт\n{REF}\nПериод: с 01.05.2025 по 31.05.2025",
            "График работы стенда: с 09:00 до 18:000.\n\n"
            "Вебинар состоялся 15.05.2025 в 14:300.\n\n"
            "Время начала сессии:\n\n10:005",
        )
        result = run_archive(base_pack(report=report))
        findings = [
            f for f in result["findings"] if f["code"] == "report_invalid_time"
        ]
        self.assertEqual(len(findings), 3)
        explanations = "\n".join(f["explanation"] for f in findings)
        for token in ("18:000", "14:300", "10:005"):
            self.assertIn(token, explanations)
        multiline = next(f for f in findings if "10:005" in f["explanation"])
        self.assertEqual(multiline["sources"], ["report:2:3", "report:2:4"])

    def test_ignores_valid_times_and_non_time_ratios_or_ports(self):
        report = doc(
            "report",
            f"Содержательный отчёт\n{REF}\nПериод: с 01.05.2025 по 31.05.2025",
            "График работы: с 09:00 до 18:00.\n"
            "Масштаб схемы 1:100 и соотношение сторон 16:900.\n"
            "Подключение http://example.org:8080, порт 12:300, код 12:345.\n"
            "Технический индекс 11:200 без привязки ко времени.",
        )
        result = run_archive(base_pack(report=report))
        self.assertNotIn("report_invalid_time", conflict_codes(result))

    def test_ocr_full_date_and_bad_time_is_manual_and_ignores_scale(self):
        report = doc(
            "report",
            "15.05.2025 14:300\nМасштаб 1:500\n1:500\n15.05.2025 14:30",
            ocr_pages={1},
        )
        result = run_archive(base_pack(report=report))
        self.assertNotIn("report_invalid_time", conflict_codes(result))
        self.assertNotIn("report_ocr_invalid_time", conflict_codes(result))
        manuals = [
            f
            for f in result["findings"]
            if f["code"] == "report_ocr_invalid_time" and f["type"] == "manual"
        ]
        self.assertEqual(len(manuals), 1)
        self.assertEqual(manuals[0]["sources"], ["report:1:1"])
        self.assertIn("14:300", manuals[0]["explanation"])


class WorkCountTests(unittest.TestCase):
    def test_detects_intro_and_summary_count_contradictions_in_multiline_pdf_tables(self):
        report = doc(
            "report",
            f"Содержательный отчёт\n{REF}\nПериод: с 01.05.2025 по 31.05.2025",
            "В отчётном периоде выполнено 5 работ:\n"
            "№  Наименование работы\n"
            "1  Подготовка аналитического обзора\n"
            "по итогам отраслевой конференции\n"
            "2  Разработка презентации для партнёров\n"
            "3  Организация круглого стола\n"
            "Итого выполнено работ: 4",
        )
        result = run_archive(base_pack(report=report))
        findings = [
            f for f in result["findings"] if f["code"] == "report_work_count"
        ]
        self.assertEqual(len(findings), 2)
        self.assertTrue(all(f["sources"] for f in findings))

    def test_multipage_list_matching_count_passes_and_mismatch_fails(self):
        ok_report = doc(
            "report",
            f"Содержательный отчёт\n{REF}\nПериод: с 01.05.2025 по 31.05.2025\n"
            "Проведено 4 мероприятия:\n"
            "№  Наименование мероприятия\n"
            "1  Открытие стенда\n"
            "2  Деловой завтрак",
            "№  Наименование мероприятия\n"
            "3  Панельная дискуссия\n"
            "4  Подведение итогов",
        )
        ok_res = run_archive(base_pack(report=ok_report))
        self.assertNotIn("report_work_count", conflict_codes(ok_res))
        self.assertEqual(
            ok_res["coverage"]["by_code"]["report_work_count"], {"passed": 1}
        )

        bad_report = doc(
            "report",
            f"Содержательный отчёт\n{REF}\nПериод: с 01.05.2025 по 31.05.2025\n"
            "Проведено 5 мероприятий:\n"
            "1. Открытие стенда\n"
            "2. Деловой завтрак",
            "3. Панельная дискуссия",
        )
        bad_res = run_archive(base_pack(report=bad_report))
        self.assertIn("report_work_count", conflict_codes(bad_res))
        finding = next(
            f for f in bad_res["findings"] if f["code"] == "report_work_count"
        )
        self.assertEqual(set(finding["sources"]), {"report:1:1", "report:2:1"})

    def test_no_false_positive_for_partial_incomplete_gapped_qty_or_ocr_lists(self):
        cases = (
            "Выполнено 10 работ, в том числе:\n1. Макет\n2. Печать\n3. Доставка",
            "Проведено более 5 мероприятий:\n1. Семинар\n2. Встреча",
            "Выполнено 5 работ:\n1. Макет\n2. Печать\n3. Доставка и т.д.",
            "Выполнено 4 работы:\n1. Макет\n2. Печать\n4. Доставка",
            "№  Наименование  Кол-во\n1  Печать  2\n2  Сборка  3\nИтого работ: 5",
        )
        for body in cases:
            with self.subTest(body=body):
                report = doc(
                    "report",
                    f"Содержательный отчёт\n{REF}\nПериод: с 01.05.2025 по 31.05.2025",
                    body,
                )
                result = run_archive(base_pack(report=report))
                self.assertNotIn("report_work_count", conflict_codes(result))

        ocr_report = doc(
            "report",
            f"Содержательный отчёт\n{REF}\nПериод: с 01.05.2025 по 31.05.2025",
            "Выполнено 5 работ:\n1. Макет\n2. Печать",
            ocr_pages={2},
        )
        self.assertNotIn(
            "report_work_count", conflict_codes(run_archive(base_pack(report=ocr_report)))
        )

    def test_ocr_insufficient_numbered_confirmations_is_manual_with_exact_counts(self):
        report = doc(
            "report",
            f"Содержательный отчёт\n{REF}\nПериод: с 01.05.2025 по 31.05.2025\n"
            "В мае осуществлено 5 рассылок:",
            "1.анонс-выставки\nшум OCR 01.05.2025 1.5\n1.1. Вложенный подпункт",
            "2. дайджест новостей\nпосторонний текст скана",
            "3. приглашение-вебинар",
            "Статистика и выводы по кампании: переходы, клики и пр.",
            "Дополнительный обзор активности...",
            ocr_pages={2, 3, 4, 5, 6},
        )
        result = run_archive(base_pack(report=report))
        self.assertNotIn("report_ocr_work_count", conflict_codes(result))
        manuals = [
            f
            for f in result["findings"]
            if f["code"] == "report_ocr_work_count" and f["type"] == "manual"
        ]
        self.assertEqual(len(manuals), 1)
        self.assertIn("5", manuals[0]["explanation"])
        self.assertIn("3", manuals[0]["explanation"])
        self.assertEqual(
            set(manuals[0]["sources"]),
            {"report:1:1", "report:2:1", "report:3:1", "report:4:1"},
        )

    def test_ocr_work_count_abstains_on_examples_gaps_continuation_or_no_headings(self):
        cases = (
            ("В мае проведено 5 рассылок, например:", "1.анонс", "2. дайджест"),
            ("За период выполнено 5 публикаций:", "1.статья", "2. новость", "4. обзор"),
            ("В мае сделано 5 рассылок:", "1.анонс", "2. дайджест и т.д."),
            ("В мае сделано 5 рассылок:", "1.анонс", "2. дайджест\nи пр."),
            ("В мае сделано 5 рассылок:", "неразборчивый скан без нумерации", "01.05.2025 1.5"),
            ("В мае сделано 2 рассылки:", "1.анонс", "2. дайджест"),
        )
        for decl, *pages in cases:
            with self.subTest(decl=decl, pages=pages):
                report = doc(
                    "report",
                    f"Содержательный отчёт\n{REF}\nПериод: с 01.05.2025 по 31.05.2025\n{decl}",
                    *pages,
                    ocr_pages=set(range(2, len(pages) + 2)),
                )
                result = run_archive(base_pack(report=report))
                self.assertFalse(
                    any(f["code"] == "report_ocr_work_count" for f in result["findings"])
                )


class UiAutoSelectTests(unittest.TestCase):
    def test_tax_invoice_with_upd_maps_to_upd_and_archive_package(self):
        if not shutil.which("node"):
            self.skipTest("node не найден для проверки auditor/static/app.js")
        app_js = (ROOT / "auditor/static/app.js").read_text(encoding="utf-8")
        start = app_js.index("const fileTypes = [")
        end = app_js.index("function addFile(")
        snippet = app_js[start:end]
        script = f"""
const upload = {{ elements: {{ package: {{ value: "standard" }} }} }};
{snippet}
const names = [
  "Счет-фактура и УПД.pdf",
  "Счёт - фактура (УПД) № 12.pdf",
  "СЧЕТ-ФАКТУРА   УПД.PDF",
  "УПД_счет_фактура.pdf",
  "СчетФактураУПД.pdf",
  "Счета-фактуры и УПД.pdf",
  "Счет-фактура (UPD).pdf",
  "Счет на оплату.pdf",
  "Счет на оплату и УПД.pdf",
  "Счет-фактура и акт и УПД.pdf",
];
const mapped = Object.fromEntries(names.map((n) => [n, matchType(n)]));
const archiveSet = [
  "Договор.pdf",
  "Финансовый отчёт.pdf",
  "Содержательный отчёт.pdf",
  "Счёт - фактура и УПД.pdf",
].map(matchType);
const autoArchive = packages.archive.every((k) => archiveSet.includes(k))
  && new Set(archiveSet).size === archiveSet.length
  && archiveSet.every((k) => packages.archive.includes(k) || typesByKey.get(k)?.optional);
console.log(JSON.stringify({{ mapped, archiveSet, autoArchive }}));
"""
        proc = subprocess.run(
            ["node", "-e", script],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        for upd_name in (
            "Счет-фактура и УПД.pdf",
            "Счёт - фактура (УПД) № 12.pdf",
            "СЧЕТ-ФАКТУРА   УПД.PDF",
            "УПД_счет_фактура.pdf",
            "СчетФактураУПД.pdf",
            "Счета-фактуры и УПД.pdf",
            "Счет-фактура (UPD).pdf",
        ):
            self.assertEqual(data["mapped"][upd_name], "upd", upd_name)
        self.assertEqual(data["mapped"]["Счет на оплату.pdf"], "invoice")
        self.assertEqual(data["mapped"]["Счет на оплату и УПД.pdf"], "")
        self.assertEqual(data["mapped"]["Счет-фактура и акт и УПД.pdf"], "")
        self.assertTrue(data["autoArchive"])
        self.assertEqual(data["archiveSet"], ["contract", "financial", "report", "upd"])


if __name__ == "__main__":
    unittest.main()
