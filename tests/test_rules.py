import unittest

from auditor.documents import Document, Fragment
from auditor.rules import run_rules

PRIMARY = {
    "act": "Акт",
    "invoice": "Счёт",
    "upd": "УПД",
    "payment": "Платёжное поручение",
}


def text_document(role, *blocks):
    return Document(
        role,
        role,
        [
            Fragment(f"{role}:source-{index}", f"фрагмент {index}", block)
            for index, block in enumerate(blocks, 1)
        ],
        pages=int(role == "report" or role in PRIMARY),
    )


def budget_row(row, entries, sheet="Работы"):
    cells = []
    for column, value in entries.items():
        address = f"{column}{row}"
        number = formula = None
        if isinstance(value, tuple):
            formula, number = value
        elif isinstance(value, (int, float)):
            number = str(value)
        cells.append(
            Fragment(
                f"budget:{sheet}-{row}:{address}",
                f"лист «{sheet}», {address}",
                str(value),
                number=number,
                formula=formula,
            )
        )
    return Fragment(
        f"budget:{sheet}-{row}", f"лист «{sheet}», строка {row}", "", cells=cells
    )


def package():
    documents = {
        "application": text_document(
            "application",
            "Договор № М-04",
            "Сумма договора: 168\u00a0000,00 руб.",
            "Исполнитель: ООО Альфа",
        ),
        "specification": text_document(
            "specification",
            "Период выполнения работ: 10.06.2026 – 12 июня 2026 г.",
            "Требуется:",
            *PRIMARY.values(),
        ),
        "budget": Document(
            "budget",
            "Калькуляция.xlsx",
            [
                budget_row(1, {"A": "Калькуляция"}),
                budget_row(
                    3,
                    {
                        "A": "Наименование",
                        "B": "Сумма, руб.",
                        "C": "Цена",
                        "E": "Кол-во",
                    },
                ),
                budget_row(4, {"A": "Монтаж", "B": 68000, "C": "34 000,00 ₽", "E": 2}),
                budget_row(5, {"A": "Тестирование", "B": 100000, "C": 100000, "E": 1}),
                budget_row(6, {"A": "Итого", "B": 168000}),
                budget_row(8, {"A": "Страница", "B": 1}),
            ],
        ),
        "report": text_document(
            "report",
            "Отчёт\nДоговор № м-04\nДата фото: 10/06/2026",
            "Итого: 168,000.00 RUB",
        ),
    }
    for role, name in PRIMARY.items():
        body = f"{name} № 19/А от 12.06.2026\nК договору № М-04\nИтого: 168.000,00 руб."
        if role == "payment":
            body += "\nОснование: Счет № 19/а от 12 июня 2026\nВ полном объёме"
        documents[role] = text_document(role, body)
    return documents


def outcomes(result, code):
    return [finding for finding in result["findings"] if finding["code"] == code]


class RuleTests(unittest.TestCase):
    def test_correct_complete_package_and_contract(self):
        documents = package()
        before = repr(documents)
        result = run_rules(documents)
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["execution"]["source"], "rules")
        self.assertEqual(result["coverage"]["calculations"], 9)
        self.assertLess(result["coverage"]["reviewed"], result["coverage"]["required"])
        self.assertEqual(result, run_rules(dict(reversed(list(documents.items())))))
        self.assertEqual(before, repr(documents))

    def test_budget_discrepancies_and_cell_sources(self):
        documents = package()
        rows = documents["budget"].fragments
        rows[2].cells[1].number = "67000"
        rows[4].cells[1].number = "169000"
        result = run_rules(documents)
        for code, delta, answer in (
            ("budget_product", "-1000.00", "68000.00"),
            ("budget_total", "2000.00", "167000.00"),
            ("contract_total", "1000.00", "168000.00"),
        ):
            with self.subTest(code=code):
                (finding,) = outcomes(result, code)
                self.assertEqual(finding["type"], "amount")
                self.assertEqual(finding["calculation"]["delta"], delta)
                self.assertEqual(finding["calculation"]["computed"], answer)
        self.assertEqual(
            outcomes(result, "budget_product")[0]["sources"],
            ["budget:Работы-4:E4", "budget:Работы-4:C4", "budget:Работы-4:B4"],
        )

    def test_budget_units_outside_header_require_manual_check(self):
        declarations = (
            (2, {"A": "Единица измерения сумм: тыс.\u00a0руб."}, ["A2"]),
            (7, {"A": "Валюта расчёта", "B": "USD"}, ["A7", "B7"]),
            (2, {"A": "Суммы указаны в млн руб."}, ["A2"]),
        )
        for row, values, addresses in declarations:
            with self.subTest(values=values):
                documents = package()
                rows = documents["budget"].fragments
                rows.insert(1 if row == 2 else -1, budget_row(row, values))
                for total in (168000, 169000):
                    with self.subTest(total=total):
                        next(part for part in rows if part.id.endswith("-6")).cells[
                            1
                        ].number = str(total)
                        result = run_rules(documents)
                        for code in (
                            "budget_product",
                            "budget_total",
                            "contract_total",
                        ):
                            (finding,) = outcomes(result, code)
                            self.assertEqual(finding["type"], "manual")
                            self.assertTrue(
                                all(
                                    f"budget:Работы-{row}:{addr}" in finding["sources"]
                                    for addr in addresses
                                )
                            )
                            self.assertEqual(
                                result["coverage"]["by_code"][code], {"manual": 1}
                            )
                            self.assertFalse(
                                any(c["code"] == code for c in result["calculations"])
                            )

    def test_budget_rubles_declaration_preserves_checks(self):
        documents = package()
        rows = documents["budget"].fragments
        rows.insert(1, budget_row(2, {"A": "Единица измерения сумм: руб."}))
        rows.insert(-1, budget_row(7, {"A": "Валюта", "B": 643}))
        rows.append(budget_row(2, {"A": "Валюта: EUR"}, sheet="Справочно"))
        result = run_rules(documents)
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["coverage"]["by_code"]["budget_product"], {"passed": 2})
        for code in ("budget_total", "contract_total"):
            self.assertEqual(result["coverage"]["by_code"][code], {"passed": 1})

    def test_budget_rounds_product_to_kopecks_and_recomputes_safe_formulas(self):
        documents = package()
        rows = documents["budget"].fragments
        rows[2] = budget_row(
            4,
            {"A": "Монтаж", "B": ("=ROUND($E4*C$4,2)", "999"), "C": "3,35", "E": "0,1"},
        )
        rows[4] = budget_row(6, {"A": "Итого", "B": ("=SUM(B4:B5)", None)})
        result = run_rules(documents)
        self.assertFalse(outcomes(result, "budget_product"))
        self.assertFalse(outcomes(result, "budget_total"))
        (finding,) = outcomes(result, "contract_total")
        self.assertEqual(finding["calculation"]["claimed"], "100000.34")

    def test_unknown_formula_and_unclear_budget_row_are_manual(self):
        documents = package()
        rows = documents["budget"].fragments
        rows[2].cells[1].formula = "=VLOOKUP(A4,Справочник!A:B,2,FALSE)"
        rows.insert(4, budget_row(7, {"A": "Работа без цены", "B": 300, "E": 1}))
        result = run_rules(documents)
        self.assertEqual(
            [item["type"] for item in outcomes(result, "budget_product")],
            ["manual", "manual"],
        )
        (finding,) = outcomes(result, "budget_total")
        self.assertEqual(finding["type"], "manual")
        self.assertIn("budget:Работы-4:B4", finding["sources"])
        self.assertFalse(outcomes(result, "contract_total"))

    def test_formula_with_subkopecks_is_manual_without_explicit_rounding(self):
        documents = package()
        documents["budget"].fragments[2] = budget_row(
            4, {"A": "Монтаж", "B": ("=E4*C4", "0.34"), "C": "3,35", "E": "0,1"}
        )
        result = run_rules(documents)
        (finding,) = outcomes(result, "budget_product")
        self.assertEqual(finding["type"], "manual")
        (finding,) = outcomes(result, "budget_total")
        self.assertEqual(finding["type"], "manual")

    def test_budget_tax_note_and_zero_cost(self):
        documents = package()
        rows = documents["budget"].fragments
        rows[4] = budget_row(7, {"A": "Итого", "B": 168000})
        rows.insert(4, budget_row(6, {"A": "Поддержка", "B": 0, "C": 0, "E": 1}))
        rows.append(budget_row(9, {"A": "В том числе НДС 20%", "B": 28000}))
        result = run_rules(documents)
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["coverage"]["by_code"]["budget_product"], {"passed": 3})

    def test_report_and_primary_amounts(self):
        for role, code in [
            ("report", "report_total"),
            *((r, f"{r}_total") for r in PRIMARY),
        ]:
            with self.subTest(role=role):
                documents = package()
                fragment = documents[role].fragments[-1]
                fragment.text = fragment.text.replace(
                    "168,000.00", "168,000.01"
                ).replace("168.000,00", "168.000,01")
                (finding,) = outcomes(run_rules(documents), code)
                self.assertEqual(finding["type"], "amount")
                self.assertEqual(finding["calculation"]["delta"], "0.01")

    def test_partial_and_unspecified_payments(self):
        for marker in (
            "Частичная оплата",
            "",
            "Не в полном объёме",
            "Окончательный расчёт",
        ):
            with self.subTest(marker=marker):
                documents = package()
                part = documents["payment"].fragments[0]
                part.text = part.text.replace("168.000,00", "80.000,00").replace(
                    "В полном объёме", marker
                )
                (finding,) = outcomes(run_rules(documents), "payment_total")
                self.assertEqual(finding["type"], "manual")
                self.assertNotIn("calculation", finding)
                self.assertTrue(
                    finding["explanation"].startswith("Требуется ручная сверка")
                )
                self.assertNotIn("руб..", finding["explanation"])
                self.assertEqual(
                    finding["recommendation"],
                    "Сверить основание и график платежей с договором, "
                    "при необходимости запросить подтверждение остатка.",
                )

        documents = package()
        part = documents["payment"].fragments[0]
        part.text = part.text.replace("В полном объёме", "Частичная оплата")
        (finding,) = outcomes(run_rules(documents), "payment_total")
        self.assertTrue(finding["explanation"].endswith("руб."))
        self.assertNotIn("руб..", finding["explanation"])

    def test_contradictory_and_unreadable_amounts_are_manual(self):
        for suffix in ("\nИтого: 128 000 руб.", "\nИтого: 168 00 руб."):
            with self.subTest(suffix=suffix):
                documents = package()
                documents["report"].fragments[1].text += suffix
                (finding,) = outcomes(run_rules(documents), "report_total")
                self.assertEqual(finding["type"], "manual")
                self.assertIn("report:source-2", finding["sources"])

    def test_secondary_amount_labels_and_currency(self):
        documents = package()
        document = documents["payment"]
        document.fragments[0].text = document.fragments[0].text.replace(
            "Итого: 168.000,00 руб.", "Сумма платежа (руб.): 168\u202f000,00"
        )
        document.fragments[
            0
        ].text += "\nСумма прописью: Сто шестьдесят восемь тысяч рублей."
        self.assertFalse(outcomes(run_rules(documents), "payment_total"))
        document.fragments[0].text += "\nВалюта платежа: USD"
        (finding,) = outcomes(run_rules(documents), "payment_total")
        self.assertEqual(finding["type"], "manual")

    def test_photo_range_is_inclusive_and_invalid_dates_are_manual(self):
        for value, expected in (
            ("09.06.2026", ["conflict"]),
            ("10.06.2026", []),
            ("12.06.2026", []),
            ("13 июня 2026", ["conflict"]),
            ("31.06.2026", ["manual"]),
        ):
            with self.subTest(value=value):
                documents = package()
                part = documents["report"].fragments[0]
                part.text = part.text.replace("10/06/2026", value)
                part.ocr = True
                self.assertEqual(
                    [
                        item["type"]
                        for item in outcomes(run_rules(documents), "photo_date")
                    ],
                    expected,
                )

    def test_photo_dates_on_unverified_raster_pages_require_page_sources(self):
        for readable_date, expected in (
            (None, {}),
            ("09.06.2026", {"failed": 1}),
            ("11.06.2026", {"passed": 1}),
        ):
            with self.subTest(readable_date=readable_date):
                documents = package()
                report = documents["report"]
                report.pages = 3
                report.unverified_raster_pages.update({1, 3})
                footer = report.fragments[0]
                footer.page = 1  # В колонтитуле видна дата внутри периода.
                report.fragments[1].page = 1
                unreadable = Fragment(
                    "report:3:1",
                    "стр. 3, абзац 1",
                    "Текст на растровой странице не распознан.",
                    page=3,
                )
                report.fragments.append(unreadable)
                readable = Fragment(
                    "report:2:1",
                    "стр. 2, абзац 1",
                    f"Дата фото: {readable_date}",
                    page=2,
                )
                if readable_date:
                    report.fragments.insert(2, readable)

                result = run_rules(documents)
                findings = outcomes(result, "photo_date")
                manual = [item for item in findings if item["type"] == "manual"]
                self.assertEqual(len(manual), 2)
                self.assertTrue(
                    all(
                        ref in item["sources"]
                        for item, ref in zip(
                            manual, (footer.id, unreadable.id), strict=True
                        )
                    )
                )
                self.assertEqual(
                    result["coverage"]["by_code"]["photo_date"],
                    {
                        "manual": 2,
                        **expected,
                    },
                )
                if "failed" in expected:
                    (conflict,) = [
                        item for item in findings if item["type"] == "conflict"
                    ]
                    self.assertIn(readable.id, conflict["sources"])
                    self.assertNotIn(footer.id, conflict["sources"])

    def test_partial_ocr_requires_a_photo_date_from_the_same_page(self):
        for raster_text, native_date, neighbor_date, expected in (
            ("Приложение к отчёту", "11.06.2026", None, {"manual": 1}),
            ("Приложение к отчёту", None, "11.06.2026", {"manual": 1, "passed": 1}),
            (
                "Дата фото: 31.06.2026",
                "11.06.2026",
                "09.06.2026",
                {"manual": 1, "failed": 1},
            ),
            ("Дата фото: 09.06.2026", "11.06.2026", None, {"failed": 1}),
            ("Дата фото: 11.06.2026", "11.06.2026", None, {"passed": 1}),
        ):
            with self.subTest(raster_text=raster_text, neighbor_date=neighbor_date):
                documents = package()
                report = documents["report"]
                report.pages = 2 if neighbor_date else 1
                report.raster_pages.add(1)
                footer = report.fragments[0]
                footer.page = 1
                footer.text = "Договор № М-04"
                if native_date:
                    footer.text += f"\nДата фото: {native_date}"
                report.fragments[1].page = 1
                raster = Fragment(
                    "report:1:3", "стр. 1, абзац 3", raster_text, page=1, ocr=True
                )
                report.fragments.append(raster)
                if neighbor_date:
                    report.fragments.append(
                        Fragment(
                            "report:2:1",
                            "стр. 2, абзац 1",
                            f"Дата фото: {neighbor_date}",
                            page=2,
                        )
                    )

                result = run_rules(documents)
                self.assertEqual(result["coverage"]["by_code"]["photo_date"], expected)
                for finding in outcomes(result, "photo_date"):
                    if finding["type"] == "manual":
                        self.assertIn(raster.id, finding["sources"])
                    elif finding["type"] == "conflict":
                        self.assertIn(
                            "report:2:1" if neighbor_date else raster.id,
                            finding["sources"],
                        )
                        self.assertNotIn(footer.id, finding["sources"])

    def test_contract_reference_checks_all_documents(self):
        for role in ("report", *PRIMARY):
            with self.subTest(role=role):
                documents = package()
                part = documents[role].fragments[0]
                part.text = part.text.replace("м-04", "м-05").replace("М-04", "М-05")
                (finding,) = outcomes(run_rules(documents), "contract_ref")
                self.assertEqual(finding["type"], "conflict")
                self.assertEqual(finding["sources"], ["application:source-1", part.id])

    def test_ambiguous_contract_ref_does_not_confirm_error(self):
        documents = package()
        documents["act"].fragments[0].text += "\nДоговор № М-05"
        (finding,) = outcomes(run_rules(documents), "contract_ref")
        self.assertEqual(finding["type"], "manual")

    def test_payment_uses_invoice_heading_not_its_own_number(self):
        for reference, expected in (
            ("20/а от 12 июня 2026", "conflict"),
            ("19/а от 11 июня 2026", "conflict"),
            ("19/а", "manual"),
        ):
            with self.subTest(reference=reference):
                documents = package()
                part = documents["payment"].fragments[0]
                part.text = part.text.replace("19/а от 12 июня 2026", reference)
                (finding,) = outcomes(run_rules(documents), "payment_ref")
                self.assertEqual(finding["type"], expected)

    def test_payment_purpose_with_invoice_and_incomplete_primary_title(self):
        documents = package()
        documents["payment"].fragments[0].text = (
            documents["payment"]
            .fragments[0]
            .text.replace("Основание: Счет", "Назначение платежа: Оплата по счету")
        )
        self.assertFalse(outcomes(run_rules(documents), "payment_ref"))
        documents["invoice"].fragments[0].text += "\nСчёт № 20 от 12.06.2026"
        result = run_rules(documents)
        for code in ("payment_ref", "invoice_total"):
            (finding,) = outcomes(result, code)
            self.assertEqual(finding["type"], "manual")

    def test_missing_requires_explicit_requirement(self):
        for role, name in PRIMARY.items():
            with self.subTest(role=role):
                documents = package()
                del documents[role]
                (finding,) = outcomes(run_rules(documents), f"missing_{role}")
                self.assertEqual(finding["type"], "missing")
                self.assertTrue(finding["sources"][0].startswith("specification:"))
                documents["specification"].fragments = [
                    part
                    for part in documents["specification"].fragments
                    if part.text != name
                ]
                self.assertFalse(outcomes(run_rules(documents), f"missing_{role}"))

    def test_contradictory_specification_does_not_confirm_missing_document(self):
        documents = package()
        del documents["upd"]
        spec = documents["specification"]
        required = next(
            fragment for fragment in spec.fragments if fragment.text == "УПД"
        )
        denied = Fragment(
            "specification:denied", "абзац 7", "Первичные документы не требуются."
        )
        spec.fragments.append(denied)
        result = run_rules(documents)
        (finding,) = outcomes(result, "missing_upd")
        self.assertEqual(finding["type"], "manual")
        self.assertEqual(result["coverage"]["by_code"]["missing_upd"], {"manual": 1})
        self.assertIn(required.id, finding["sources"])
        self.assertIn(denied.id, finding["sources"])

    def test_unknown_requirements_and_empty_input_stay_unverified(self):
        documents = package()
        del documents["upd"]
        documents["specification"].fragments = [
            text_document("specification", "Комплект по приложению").fragments[0]
        ]
        (finding,) = outcomes(run_rules(documents), "missing_upd")
        self.assertEqual(finding["type"], "manual")
        result = run_rules({})
        self.assertGreater(result["coverage"]["manual"], 0)
        self.assertEqual(result["coverage"]["reviewed"], 0)
