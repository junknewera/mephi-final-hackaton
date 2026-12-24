"""Регрессионные тесты предметных проверок архива (auditor/archive_compliance.py)."""

import unittest

from auditor.archive import run_archive
from auditor.documents import Document, Fragment


def _doc(role: str, name: str, pages_text: list[tuple[int, str]], *, raster: set[int] | None = None) -> Document:
    frags = []
    for idx, (pg, txt) in enumerate(pages_text, 1):
        frags.append(
            Fragment(
                id=f"{role}:{pg}:{idx}",
                location=f"стр. {pg}, абзац {idx}",
                text=txt,
                page=pg,
            )
        )
    doc = Document(
        role=role,
        name=name,
        fragments=frags,
        pages=max((pg for pg, _ in pages_text), default=1),
        raster_pages=set(raster or ()),
    )
    return doc


def _codes(result: dict, kind: str = "conflict") -> list[str]:
    return [f["code"] for f in result["findings"] if f["type"] == kind]


class ArchiveComplianceTests(unittest.TestCase):
    def _base_contract(self, extra: str = "") -> Document:
        return _doc(
            "contract",
            "contract.pdf",
            [
                (
                    1,
                    "Договор от 01.07.2025 № К25-100 на оказание услуг по сервисному обслуживанию портала.\n"
                    "Цена договора составляет 1 000 000,00 руб.",
                ),
                (
                    2,
                    "Приложение № 1\nТехническое задание\n"
                    "4.1. Подготовка к сервисному обслуживанию\n"
                    "4.2. Безопасная установка обновлений\n"
                    "4.3. Обеспечение работоспособности\n"
                    "4.4. Оценка производительности\n",
                ),
                (
                    3,
                    "Приложение № 2\nКалькуляция\n"
                    "1 Аренда необорудованной выставочной площади кв.м. 100 5000,00 500000,00\n"
                    "2 Конфигурация 3 открытые стороны кв.м. 40 3000,00 120000,00\n"
                    "3 Организационный сбор участника услуга 1 80000,00 80000,00\n"
                    "Итого: 700 000,00\n" + extra,
                ),
                (
                    4,
                    "Приложение № 3\nРегламент подготовки отчетной документации\n"
                    "4.2. Титульный лист Содержательного отчета.\n"
                    "4.4. Фотоматериалы обязательны.\n"
                    "5.2. Титульный лист Финансового отчета.\n",
                ),
            ],
        )

    def test_invoice_issue_date_early_vs_valid(self):
        contract = self._base_contract()
        report = _doc(
            "report",
            "report.pdf",
            [(1, "СОГЛАСОВАНО\nУТВЕРЖДАЮ\nСОДЕРЖАТЕЛЬНЫЙ ОТЧЕТ по договору от 01.07.2025 № К25-100 за ноябрь 2025 г.")],
            raster={1},
        )
        fin = _doc(
            "financial",
            "fin.pdf",
            [(1, "УТВЕРЖДАЮ\nФИНАНСОВЫЙ ОТЧЕТ по договору от 01.07.2025 № К25-100 за ноябрь 2025 г.")],
        )
        inv_early = _doc(
            "invoice",
            "inv.pdf",
            [
                (
                    1,
                    "Счет на оплату № 15 от 10 ноября 2025 г.\n"
                    "Основание: дог. К25-100 от 01.07.2025\n"
                    "Всего к оплате: 100 000,00",
                )
            ],
        )
        res_early = run_archive({"contract": contract, "report": report, "financial": fin, "invoice": inv_early})
        self.assertIn("invoice_issue_date", _codes(res_early))

        inv_ok = _doc(
            "invoice",
            "inv.pdf",
            [
                (
                    1,
                    "Счет на оплату № 16 от 05 декабря 2025 г.\n"
                    "Основание: дог. К25-100 от 01.07.2025\n"
                    "Всего к оплате: 100 000,00",
                )
            ],
        )
        res_ok = run_archive({"contract": contract, "report": report, "financial": fin, "invoice": inv_ok})
        self.assertNotIn("invoice_issue_date", _codes(res_ok))

    def test_act_form_header_and_service_name(self):
        contract = self._base_contract()
        report = _doc(
            "report",
            "report.pdf",
            [(1, "СОГЛАСОВАНО\nУТВЕРЖДАЮ\nСОДЕРЖАТЕЛЬНЫЙ ОТЧЕТ по договору от 01.07.2025 № К25-100 за ноябрь 2025 г.")],
            raster={1},
        )
        fin = _doc(
            "financial",
            "fin.pdf",
            [(1, "УТВЕРЖДАЮ\nФИНАНСОВЫЙ ОТЧЕТ по договору от 01.07.2025 № К25-100 за ноябрь 2025 г.")],
        )
        act_bad = _doc(
            "act",
            "act.pdf",
            [
                (1, "Приложение № 4 к Договору № К25-100\nАКТ сдачи-приемки оказанных услуг"),
                (
                    1,
                    "ПРЕДУСМОТРЕНО ДОГОВОРОМ\n"
                    "Оказание услуги по сервисному обслуживанию портала месяц 1 100 000,00\n"
                    "ИТОГО: 100 000,00",
                ),
            ],
        )
        res = run_archive({"contract": contract, "report": report, "financial": fin, "act": act_bad})
        codes = _codes(res)
        self.assertIn("act_form_header", codes)
        self.assertIn("act_service_name", codes)

    def test_regulation_title_pages_and_visuals(self):
        contract = self._base_contract()
        report_bad = _doc(
            "report",
            "report.pdf",
            [
                (1, "СОДЕРЖАТЕЛЬНЫЙ ОТЧЕТ по договору от 01.07.2025 № К25-100 за ноябрь 2025 г."),
                (2, "Содержание\n1. Аудит сервера А 3\n2. Аудит сервера Б 4\n3. Аудит сервера В 5"),
            ],
            raster=set(),
        )
        fin_bad = _doc(
            "financial",
            "fin.pdf",
            [(1, "ФИНАНСОВЫЙ ОТЧЕТ по договору от 01.07.2025 № К25-100 за ноябрь 2025 г.")],
        )
        res = run_archive({"contract": contract, "report": report_bad, "financial": fin_bad})
        codes = _codes(res)
        self.assertIn("report_title_form", codes)
        self.assertIn("financial_title_form", codes)
        self.assertIn("report_visual_evidence", codes)
        self.assertIn("report_toc_tz", codes)

    def test_financial_profit_payroll_payments_and_exchange_rate(self):
        contract = self._base_contract()
        report = _doc(
            "report",
            "report.pdf",
            [(1, "СОГЛАСОВАНО\nУТВЕРЖДАЮ\nСОДЕРЖАТЕЛЬНЫЙ ОТЧЕТ по договору от 01.07.2025 № К25-100 за ноябрь 2025 г.")],
            raster={1},
        )
        fin = _doc(
            "financial",
            "fin.pdf",
            [
                (1, "УТВЕРЖДАЮ\nФИНАНСОВЫЙ ОТЧЕТ по договору от 01.07.2025 № К25-100 за ноябрь 2025 г."),
                (
                    2,
                    "Счет-оферта № ОФ-100 от 01.07.25, Бух. справка от 28.11.2025\n"
                    "Бух. справка от 28.11.2025 1 Работа А 100 000,00 100 000,00 Штатные сотрудники\n"
                    "Бух. справка от 28.11.2025 2 Работа Б 200 000,00 200 000,00 Штатные сотрудники\n",
                ),
                (5, "Дата: 15.12.2025 г.\nБухгалтерская справка"),
                (
                    6,
                    "По указанной заявке был произведен расчет стоимости:\n"
                    "1 ФОТ сотрудников 200 000,00\n"
                    "2 Прибыль (5%) 10 000,00\n"
                    "3 Итого стоимость (с НДС) 252 000,00",
                ),
                (7, "10.11.2025\nПЛАТЕЖНОЕ ПОРУЧЕНИЕ № 314\nЗаработная плата согласно реестру от 07.11.2025"),
                (9, "Счет-оферта № ОФ-999 от 01.01.2024"),
                (11, "Счет на оплату № 555 от 30.11.2025\nВсего к оплате: 180 000,00"),
                (14, "21.11.2025\nПЛАТЕЖНОЕ ПОРУЧЕНИЕ № 2309\nОплата по сч.№9999 от 31.10.2025 за октябрь 2025г."),
                (16, "Поручение на перевод иностранной валюты № 1 от 23.11.2025\nСумма: 10000.00 CNY"),
            ],
        )
        res = run_archive({"contract": contract, "report": report, "financial": fin})
        codes = _codes(res)
        self.assertIn("accounting_note_date", codes)
        self.assertIn("uncontracted_profit", codes)
        self.assertIn("payroll_calc_total", codes)
        self.assertIn("salary_payment_early", codes)
        self.assertIn("offer_invoice_mismatch", codes)
        self.assertIn("payment_missing_invoice", codes)
        self.assertIn("payment_purpose_period", codes)
        self.assertIn("invoice_missing_payment", codes)
        self.assertIn("missing_exchange_rate", codes)

    def test_upd_and_financial_calc_structure(self):
        contract = self._base_contract()
        report = _doc(
            "report",
            "report.pdf",
            [(1, "СОГЛАСОВАНО\nУТВЕРЖДАЮ\nСОДЕРЖАТЕЛЬНЫЙ ОТЧЕТ по договору от 01.07.2025 № К25-100 за ноябрь 2025 г.")],
            raster={1},
        )
        fin = _doc(
            "financial",
            "fin.pdf",
            [
                (1, "УТВЕРЖДАЮ\nФИНАНСОВЫЙ ОТЧЕТ по договору от 01.07.2025 № К25-100 за ноябрь 2025 г."),
                (
                    3,
                    "Фактические затраты Реквизиты первичных документов\n"
                    "1. 3.1-3.5 Мероприятие 1 700 000,00 892 169,33 CNY 3-4",
                ),
                (4, "Договор № 1"),
            ],
        )
        upd = _doc(
            "upd",
            "upd.pdf",
            [
                (
                    1,
                    "УПД Счет-фактура № 1 от 30.11.2025\n"
                    "1 Комплекс услуг по организации участия 876 усл. ед 1 700 000,00\n"
                    "Всего к оплате 700 000,00",
                )
            ],
        )
        res = run_archive({"contract": contract, "report": report, "financial": fin, "upd": upd})
        codes = _codes(res)
        self.assertIn("upd_calculation_items", codes)
        self.assertIn("financial_calc_structure", codes)
        self.assertIn("financial_foreign_currency", codes)
        self.assertIn("attachment_page_ref", codes)


if __name__ == "__main__":
    unittest.main()
