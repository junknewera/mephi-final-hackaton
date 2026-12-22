import unittest

from auditor.documents import Document, Fragment
from auditor.rules import run_rules
from auditor.rules_fields import requirements


def document(role, *blocks):
    return Document(
        role,
        role,
        [Fragment(f"{role}:{i}", role, text) for i, text in enumerate(blocks, 1)],
    )


def primary_findings(*spec, report="Работы выполнены."):
    result = run_rules(
        {
            "specification": document("specification", *spec),
            "report": document("report", report),
        }
    )
    return [f for f in result["findings"] if f["code"].startswith("missing_")]


class PrimaryScopeTests(unittest.TestCase):
    def test_work_and_its_result_do_not_request_documents(self):
        task = "Оцифровать первый акт пьесы."
        result = "Первый акт пьесы отсканирован."
        self.assertEqual(primary_findings(task, report=result), [])
        self.assertEqual(primary_findings(result), [])

    def test_mentions_inside_work_including_attachment_content(self):
        for line in (
            "Счёт встречи выведен на табло.",
            "Требуется наладить счёт импульсов.",
            "Провести работы за счёт исполнителя.",
            "Приложить диаграмму движения средств по счёту.",
            "Требуется: подготовить учебную форму платёжного поручения.",
            "Предоставить инструкцию по заполнению УПД.",
            "Проверить перевод акта выполненных работ.",
            "Сопоставить шаблоны счетов на оплату.",
            "Требуется: сопоставить акт выполненных работ и счёт на оплату.",
            "Требуется: отредактировать макеты УПД и платёжного поручения.",
            "Приложить образцы оформления акта и счёта.",
            "Требуется: перевести договор и УПД.",
            "В примере выбрать акт или счёт.",
        ):
            with self.subTest(line=line):
                self.assertFalse(
                    requirements(document("specification", line)).mentioned
                )
                self.assertEqual(primary_findings(line), [])

    def test_other_work_does_not_make_an_explicit_list_incomplete(self):
        findings = primary_findings(
            "Требуется: реализовать счёт посещений.",
            "Приложить счёт на оплату и УПД.",
            "1. Подготовить аннотацию к акту.",
        )
        self.assertCountEqual(
            [(f["code"], f["type"], f["sources"]) for f in findings],
            [
                ("missing_invoice", "missing", ["specification:2"]),
                ("missing_upd", "missing", ["specification:2"]),
            ],
        )

    def test_instruction_after_list_does_not_add_its_object_to_the_list(self):
        for blocks in (
            ("Необходимо предоставить акт.", "Перевести соглашение и счёт на оплату."),
            ("Требуется:", "1. Акт", "2. Перевести соглашение и счёт на оплату."),
        ):
            with self.subTest(blocks=blocks):
                findings = primary_findings(*blocks)
                self.assertEqual([f["code"] for f in findings], ["missing_act"])

    def test_primary_document_after_another_attachment_is_still_required(self):
        for header in ("Приложить ", "Подтверждающие документы:\n"):
            with self.subTest(header=header):
                findings = primary_findings(header + "Протокол измерений и УПД.")
                self.assertIn(
                    ("missing_upd", "missing"),
                    [(f["code"], f["type"]) for f in findings],
                )

    def test_explicit_multiline_checklist_keeps_all_four_sources(self):
        findings = primary_findings(
            "Перечень подтверждающих документов:",
            "1. Акт сдачи-приёмки работ",
            "2. Счёт на оплату",
            "3. Универсальный передаточный документ",
            "4. Платёжное поручение",
        )
        self.assertCountEqual(
            [(f["code"], f["type"], f["sources"]) for f in findings],
            [
                (f"missing_{role}", "missing", [f"specification:{i}"])
                for i, role in enumerate(("act", "invoice", "upd", "payment"), 2)
            ],
        )

    def test_unknown_numbered_document_does_not_close_the_checklist(self):
        checklist = requirements(
            document(
                "specification",
                "Первичные документы:",
                "1. Акт",
                "2. Документ по согласованию",
                "3. Платёжное поручение",
            )
        )
        self.assertEqual(set(checklist.required), {"act", "payment"})
        self.assertFalse(checklist.complete)
        self.assertIn("specification:3", checklist.refs)

    def test_uncertain_list_or_explicit_reference_points_to_its_own_fragment(self):
        for line in (
            "Комплект по приложению.",
            "Подтверждающие документы: согласно перечню заказчика.",
            "Акт или УПД.",
            "Указать реквизиты платёжного поручения.",
            "Основание платежа: счёт № И-42 от 03.09.2026.",
            "Акт: № 12 от 07.11.2026.",
            "Указать № счёта.",
            "Счёт номер 83.",
            "К отчёту приложить копию подписанного акта.",
            "Требуется подписанный акт.",
            "Платёжное поручение должно быть приложено к отчёту.",
            "Предоставить счёт на оплату за период.",
            "В комплект входит акт и УПД.",
            "УПД обязателен.",
        ):
            with self.subTest(line=line):
                findings = primary_findings("Подготовить иллюстрации.", line)
                self.assertTrue(findings)
                for item in findings:
                    self.assertEqual(item["type"], "manual")
                    self.assertEqual(item["sources"], ["specification:2"])
