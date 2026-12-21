import unittest
from pathlib import Path

from auditor.documents import Document, Fragment, load_document
from auditor.rules import run_rules
from auditor.rules_fields import amount as report_amount
from auditor.rules_fields import contract_reference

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
        self.assertEqual(result["coverage"]["calculations"], 10)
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


class ShortFormTests(unittest.TestCase):
    def short_form(self, hours=5, claimed=15000):
        return {
            "application": text_document("application", "Заявка на работы"),
            "specification": text_document("specification", "Монтаж оборудования"),
            "budget": Document(
                "budget",
                "Расчёт.xlsx",
                [
                    budget_row(
                        1,
                        {
                            "A": "Вид работ",
                            "B": "Кол-во часов",
                            "C": "Ставка (руб. / час)",
                            "D": "Сумма, ₽",
                        },
                    ),
                    budget_row(2, {"A": "Монтаж", "B": hours, "C": 2000, "D": claimed}),
                ],
            ),
            "report": text_document("report", "Отчёт"),
        }

    def test_native_example_workbooks(self):
        for folder, delta in (("sample", "6000.00"), ("corrected", "0.00")):
            with self.subTest(folder=folder):
                path = (
                    Path(__file__).resolve().parents[1]
                    / "examples"
                    / folder
                    / "Калькуляция.xlsx"
                )
                docs = self.short_form()
                docs["budget"] = load_document("budget", path.name, path.read_bytes())
                docs["report"].raster_pages.add(1)
                result = run_rules(docs)
                (calc,) = result["calculations"]
                self.assertEqual(calc["computed"], "24000.00")
                self.assertEqual(calc["delta"], delta)
                self.assertEqual(
                    [ref.split(":")[-1] for ref in calc["sources"]], ["B2", "C2", "D2"]
                )
                self.assertEqual(result["coverage"]["manual"], 0)

    def test_hourly_rate_and_explicit_gaps(self):
        docs = self.short_form()
        (finding,) = run_rules(docs)["findings"]
        self.assertEqual(finding["calculation"]["delta"], "5000.00")
        docs["budget"].fragments.append(budget_row(3, {"A": "Итого"}))
        docs["report"] = text_document("report", "Дата фото:", "Договор №", "Итого:")
        docs["specification"] = text_document("specification", "Требуется: акт")
        result = run_rules(docs)
        for code in ("budget_total", "contract_ref", "photo_date", "report_total"):
            self.assertEqual(
                [item["type"] for item in outcomes(result, code)], ["manual"]
            )
        self.assertEqual(outcomes(result, "missing_act")[0]["type"], "missing")

    def test_direct_totals_without_contract_and_single_underlying_error(self):
        for total, reported, expected_code in (
            (236000, 240000, "report_total"),
            (240000, 236000, "budget_total"),
        ):
            with self.subTest(total=total):
                docs = self.short_form(118, 236000)
                docs["budget"].fragments.append(
                    budget_row(3, {"A": "Итого", "D": total})
                )
                docs["report"] = text_document(
                    "report", f"Итого по отчёту: {reported} руб."
                )
                result = run_rules(docs)
                (finding,) = result["findings"]
                self.assertEqual(finding["code"], expected_code)
                self.assertIn("report:source-1", finding["sources"])
                self.assertIn("budget:Работы-3:D3", finding["sources"])
                direct = result["calculations"][-1]
                self.assertEqual(
                    direct["sources"], ["budget:Работы-3:D3", "report:source-1"]
                )
                self.assertEqual(direct["delta"], f"{reported - total}.00")

    def test_explicit_blank_contract_is_not_an_optional_omission(self):
        docs = self.short_form(5, 10000)
        docs["application"] = text_document("application", "Сумма договора:")
        (finding,) = run_rules(docs)["findings"]
        self.assertEqual(finding["type"], "manual")
        self.assertIn("application:source-1", finding["sources"])

    def test_direct_and_contract_checks_retain_one_finding_with_all_sources(self):
        docs = package()
        docs["report"].fragments[1].text = "Итого: 172000 руб."
        result = run_rules(docs)
        (finding,) = result["findings"]
        self.assertEqual(finding["code"], "report_total")
        self.assertEqual(result["coverage"]["confirmed"], 1)
        self.assertEqual(
            set(finding["sources"]),
            {
                "application:source-2",
                "budget:Работы-6:B6",
                "report:source-2",
            },
        )
        self.assertEqual(
            result["coverage"]["by_code"]["budget_report_total"], {"failed": 1}
        )

    def test_requirements_distinguish_primary_documents_from_other_work(self):
        docs = self.short_form(5, 10000)
        docs["specification"] = text_document(
            "specification", "Требуется: проверить оборудование."
        )
        self.assertFalse(
            any(f["code"].startswith("missing_") for f in run_rules(docs)["findings"])
        )
        docs["specification"] = text_document("specification", "Приложить акт.")
        self.assertEqual(outcomes(run_rules(docs), "missing_act")[0]["type"], "missing")


class CostComparisonTests(unittest.TestCase):
    def documents(self, report, rows, header=None):
        header = header or ["Работа", "Часы", "Ставка, руб./ч", "Сумма"]
        return {
            "budget": Document(
                "budget",
                "Смета.xlsx",
                [
                    budget_row(index, dict(zip("ABCDEFG", row)))
                    for index, row in enumerate([header, *rows], 1)
                ],
            ),
            "report": text_document("report", report),
        }

    def test_calculations_follow_content_across_file_names_and_row_order(self):
        for title, count, rate, delta in (
            ("Огранка линз", 17, 381, -93),
            ("Обжиг эмали", 8, 756, 182),
        ):
            target = [title, count, rate, count * rate + delta]
            other = ["Сортировка", 2, 375, 750]
            for row, lines in ((2, [target, other]), (3, [other, target])):
                with self.subTest(title=title, row=row):
                    docs = self.documents("Отчёт", lines)
                    result = run_rules(docs)
                    (finding,) = outcomes(result, "budget_product")
                    self.assertEqual(finding["calculation"]["delta"], f"{delta}.00")
                    self.assertIn(f"budget:Работы-{row}:D{row}", finding["sources"])
                    docs["report"].name = "Акт приёмки.pdf"
                    docs["budget"].name = "Приложение.xlsx"
                    self.assertEqual(run_rules(docs), result)
                    cell = docs["budget"].fragments[row - 1].cells[-1]
                    cell.text = cell.number = str(count * rate)
                    self.assertFalse(outcomes(run_rules(docs), "budget_product"))

    def test_multiple_fields_and_wrapped_photo_on_one_page(self):
        docs = package()
        docs["report"] = text_document(
            "report",
            "Договор № М-05 от 03.06.2026. Заявка № 55.\n"
            "Снимок. Дата фото\n13.06.2026.\nИтого 168000 руб.",
        )
        docs["application"].fragments[0].text = "Договор № М-04. Заявка № 55."
        result = run_rules(docs)
        for code in ("contract_ref", "photo_date"):
            (finding,) = outcomes(result, code)
            self.assertEqual(finding["type"], "conflict")
            self.assertIn("report:source-1", finding["sources"])

    def test_two_tasks_one_fragment_reordered(self):
        docs = self.documents(
            "Задача № 19. Укладка плитки. Затрачено 2 часа. Ставка 900 руб./ч.\n"
            "Задача № 18. Покраска стен завершена. Фактическая трудоёмкость 7 часов. Ставка 1 800\nруб./ч.",
            [["Покраска стен", 5, 2000, 10000], ["Укладка плитки", 2, 900, 1800]],
        )
        docs["specification"] = text_document(
            "specification", "Задача № 18. Покраска стен. Трудоёмкость 5 часов."
        )
        result = run_rules(docs)
        for code, cell, unit in (
            ("task_hours", "B2", "ч"),
            ("task_rate", "C2", "руб./ч"),
        ):
            (finding,) = outcomes(result, code)
            self.assertIn("budget:Работы-2:" + cell, finding["sources"])
            self.assertIn("report:source-1", finding["sources"])
            self.assertIn(unit, finding["explanation"])

    def test_category_and_hourly_units(self):
        docs = self.documents(
            "Категория Б. Ставка 1250 руб./ч. Категория А. Ставка 900 руб./ч.",
            [["Монтаж", 2, 900, 1800, "А"], ["Монтаж", 2, 1000, 2000, "Б"]],
            ["Работа", "Часы", "Ставка", "Сумма", "Категория"],
        )
        (finding,) = outcomes(run_rules(docs), "task_rate")
        self.assertIn("budget:Работы-3:C3", finding["sources"])
        docs["report"] = text_document("report", "Монтаж. Ставка 1250 руб./ч.")
        self.assertFalse(outcomes(run_rules(docs), "task_rate"))

    def test_duplicate_budget_rows_and_separate_units(self):
        item = ["Копирование", 3, 500, 1500]
        docs = self.documents(
            "Копирование. Затрачено 5 часов. Ставка 1200 руб./ч.",
            [item, item, ["Итого", None, None, 3000]],
            ["Работа", "Количество, шт.", "Цена", "Сумма"],
        )
        result = run_rules(docs)
        (finding,) = outcomes(result, "budget_duplicate")
        self.assertIn("budget:Работы-2:D2", finding["sources"])
        self.assertIn("budget:Работы-3:D3", finding["sources"])
        self.assertFalse(outcomes(result, "task_rate"))
        self.assertFalse(outcomes(result, "task_hours"))

    def test_money_punctuation(self):
        docs = self.documents("Отчёт", [["Монтаж", 5, 2000, 15000]])
        self.assertNotIn(
            "руб..", outcomes(run_rules(docs), "budget_product")[0]["explanation"]
        )

    def test_explicit_number_cannot_be_overridden_by_same_name(self):
        docs = self.documents(
            "Задача № 12. Монтаж. Ставка 1050 руб./ч. Задача № 11. Монтаж. Ставка 900 руб./ч.",
            [["Монтаж", 2, 900, 1800, 11], ["Монтаж", 2, 1000, 2000, 12]],
            ["Работа", "Часы", "Ставка", "Сумма", "№ задачи"],
        )
        (finding,) = outcomes(run_rules(docs), "task_rate")
        self.assertIn("budget:Работы-3:C3", finding["sources"])
        self.assertIn("budget:Работы-3:E3", finding["sources"])
        docs["report"] = text_document(
            "report", "Задача № 13. Монтаж. Ставка 1050 руб./ч."
        )
        self.assertFalse(outcomes(run_rules(docs), "task_rate"))

    def test_single_summary_and_foreign_units(self):
        docs = self.documents(
            "Трудозатраты 7 ч. Ставка 2000 руб./ч.", [["Печать", 5, 2000, 10000]]
        )
        (finding,) = outcomes(run_rules(docs), "task_hours")
        self.assertIn("budget:Работы-2:B2", finding["sources"])
        docs["report"] = text_document("report", "Печать. Ставка 1500 руб./шт.")
        self.assertFalse(outcomes(run_rules(docs), "task_rate"))

    def numbered_rates(self, report):
        docs = self.documents(
            report,
            [
                ["Задача № 41. Окраска стен", 3, 1250, 3750],
                ["Задача № 49. Замена окон", 4, 2300, 9200],
            ],
            ["Наименование работ", "Часы", "Ставка, руб./ч", "Сумма, руб."],
        )
        docs["specification"] = text_document(
            "specification",
            "Задача № 41. Окраска стен. Утверждённая ставка 1250 руб./ч.",
            "Задача № 49. Замена окон. Утверждённая ставка 2300 руб./ч.",
        )
        return docs

    def test_rate_inside_numbered_task_on_shared_page(self):
        docs = self.numbered_rates(
            "Задача № 49. Замена окон. Смонтированы рамы. Затрачено 4 часа.\n"
            "Ставка 2 300 руб./ч.\nЗадача № 41. Окраска стен. Нанесены два слоя. "
            "Затрачено 3 часа.\nСтавка 1400 руб./ч."
        )
        result = run_rules(docs)
        (finding,) = outcomes(result, "task_rate")
        self.assertEqual(finding["type"], "conflict")
        self.assertEqual(
            set(finding["sources"]),
            {
                "budget:Работы-2:A2",
                "budget:Работы-2:C2",
                "specification:source-1",
                "report:source-1",
            },
        )
        self.assertIn("+150.00 руб./ч", finding["explanation"])
        self.assertEqual(
            result["coverage"]["by_code"]["task_rate"], {"failed": 1, "passed": 1}
        )

    def test_rate_in_next_pdf_block_requires_same_page_and_adjacent_hours(self):
        for page, insert_heading, expected in (
            (1, False, 1),
            (2, False, 0),
            (1, True, 0),
        ):
            with self.subTest(page=page, insert_heading=insert_heading):
                docs = self.numbered_rates("")
                blocks = ["Задача № 41. Окраска стен. Затрачено 3 часа."]
                if insert_heading:
                    blocks.append("Задача № 75. Штукатурка.")
                docs["report"] = text_document("report", *blocks, "Ставка 1400 руб./ч.")
                for part in docs["report"].fragments:
                    part.page = 1
                docs["report"].fragments[-1].page = page
                findings = outcomes(run_rules(docs), "task_rate")
                self.assertEqual(len(findings), expected)
                if expected:
                    self.assertTrue(
                        {"report:source-1", "report:source-2", "budget:Работы-2:C2"}
                        <= set(findings[0]["sources"])
                    )

    def test_ambiguous_or_unrelated_rate_is_not_assigned(self):
        for report in (
            "Задача № 41. Окраска стен. Ставка 1250 руб./ч\nЗадача № 49. Замена окон.",
            "Задача № 41. Окраска стен. Задача № 50. Замена окон. Ставка 1800 руб./ч.",
            "Задача № 41. Замена окон. Ставка 1700 руб./ч.",
            "Задача № 41 и задача № 49. Ставка 1600 руб./ч.",
            "Задача № 49. Замена окон. Ставка 1100 руб./ч. Ставка 1900 руб./ч.",
        ):
            with self.subTest(report=report):
                self.assertFalse(
                    outcomes(run_rules(self.numbered_rates(report)), "task_rate")
                )
        docs = self.numbered_rates("Задача № 41. Ставка 1700 руб./ч.")
        docs["budget"].fragments[2].cells[0].text = "Задача № 41. Замена окон"
        self.assertFalse(outcomes(run_rules(docs), "task_rate"))

    def test_report_cost_total_and_wrapped_label(self):
        for label in ("Общая стоимость", "Работы приняты. Итоговая\nстоимость"):
            for value in (12400, 12700):
                with self.subTest(label=label, value=value):
                    docs = self.documents(
                        f"{label} {value} руб.",
                        [
                            ["Сборка", 4, 3100, 12400],
                            ["Итого", None, None, 12400],
                        ],
                    )
                    result = run_rules(docs)
                    self.assertEqual(
                        result["coverage"]["by_code"]["report_total"],
                        {"passed" if value == 12400 else "failed": 1},
                    )
                    calc = result["calculations"][-1]
                    self.assertEqual(
                        calc["sources"], ["budget:Работы-3:D3", "report:source-1"]
                    )
                    self.assertEqual(calc["delta"], f"{value - 12400}.00")

    def test_line_item_cost_is_not_report_total(self):
        for report in (
            "Общая стоимость позиции 5700 руб.",
            "Задача № 8. Сборка. Общая стоимость 5700 руб.",
            "Итоговая\nстоимость по задаче № 8 составляет 5700 руб.",
        ):
            docs = self.documents(
                report,
                [
                    ["Сборка", 2, 2850, 5700],
                    ["Монтаж", 1, 900, 900],
                    ["Итого", None, None, 6600],
                ],
            )
            self.assertEqual(
                run_rules(docs)["coverage"]["by_code"]["report_total"],
                {"not_applicable": 1},
            )


class OptionalReferenceTests(unittest.TestCase):
    def short(self, application, specification, report):
        return run_rules(
            {
                "application": text_document("application", application),
                "specification": text_document("specification", specification),
                "report": text_document("report", report),
                "budget": package()["budget"],
            }
        )

    def test_deadline_and_period_do_not_require_a_photo(self):
        for spec in (
            "Период работ с 02.02.2026 по 06.02.2026.",
            "Срок выполнения работ до 07.05.2026 включительно.",
            "Сохранить фотографию товара в базе данных.",
        ):
            result = self.short(
                "Договор № 501.", spec, "Заявка № 82. Работы завершены."
            )
            for code in ("photo_date", "contract_ref"):
                self.assertFalse(outcomes(result, code))
                self.assertIn("not_applicable", result["coverage"]["by_code"][code])

    def test_inline_contract_is_checked_independently_of_application_number(self):
        for application in (
            "Заявка № 84 к договору № 501.",
            "Договор № 501 на сумму 1500 руб.",
            "Сумма договора № 501 составляет 1500 руб.",
            "Номер договора 501.",
        ):
            for number in ("501", "502"):
                with self.subTest(application=application, number=number):
                    result = self.short(
                        application, "ТЗ", f"Заявка № 85, договор № {number}."
                    )
                    self.assertIn(
                        "passed" if number == "501" else "failed",
                        result["coverage"]["by_code"]["contract_ref"],
                    )

    def test_missing_required_and_malformed_fields_stay_manual(self):
        for spec, report, code in (
            ("В отчёте указать номер договора.", "Работы завершены.", "contract_ref"),
            ("Приложить фото к отчёту.", "Работы завершены.", "photo_date"),
            ("ТЗ", "Фото 1. Установленный стенд.", "photo_date"),
            ("ТЗ", "Номер договора:", "contract_ref"),
            ("ТЗ", "Договор № 501 или 502", "contract_ref"),
            ("ТЗ", "Договор № 501, договор № 502.", "contract_ref"),
        ):
            with self.subTest(report=report, spec=spec):
                result = self.short("Договор № 501.", spec, report)
                self.assertEqual(
                    [f["type"] for f in outcomes(result, code)], ["manual"]
                )

    def test_unverified_scan_and_missing_primary_reference_stay_manual(self):
        docs = package()
        docs["specification"] = text_document("specification", "ТЗ")
        docs["report"] = text_document("report", "Колонтитул")
        docs["report"].fragments[0].page = 1
        docs["report"].unverified_raster_pages.add(1)
        docs["act"].fragments[0].text = "Акт № 19/А от 12.06.2026\nИтого: 168000 руб."
        result = run_rules(docs)
        self.assertEqual(
            outcomes(result, "photo_date")[0]["sources"], ["report:source-1"]
        )
        self.assertTrue(
            any(
                "act:source-1" in f["sources"] for f in outcomes(result, "contract_ref")
            )
        )

    def test_contract_evidence_skips_application_heading(self):
        for clause in (
            "В рамках договора № 2931 просим подготовить образцы.",
            "Заявка № 513 к договору № 2931.",
        ):
            docs = package()
            docs["application"] = text_document(
                "application", "Заявка на работы", clause
            )
            docs["report"] = text_document(
                "report", "Отчёт\nДоговор № 2931, заявка № 513."
            )
            result = run_rules(
                {role: docs[role] for role in ("application", "budget", "report")}
            )
            (check,) = [
                item for item in result["comparisons"] if item["code"] == "contract_ref"
            ]
            self.assertEqual(check["verdict"], "covered")
            self.assertEqual(check["source"], "application:source-2")
            self.assertEqual(check["evidence"], ["report:source-1"])

    def test_contract_in_narrative_does_not_consume_request_number(self):
        for application in (
            "Основание - договор № 637. Сумма договора 168000 руб.",
            "Стоимость по договору № 637 согласована с отделом снабжения.",
        ):
            for report in (
                "Отчёт по договору № 637 и заявке № 235.",
                "Заявка № АБ-3. Договор № 637. Направлено в дирекцию.",
            ):
                with self.subTest(application=application, report=report):
                    for number, status in (("637", "passed"), ("639", "failed")):
                        result = self.short(
                            application, "ТЗ", report.replace("637", number)
                        )
                        self.assertEqual(
                            result["coverage"]["by_code"]["contract_ref"][status], 1
                        )

    def test_contract_number_is_independent_of_surrounding_prose(self):
        for phrase in (
            "зарегистрирован в канцелярии",
            "передали архив",
            "проверен бухгалтерией",
        ):
            with self.subTest(phrase=phrase):
                result = self.short(
                    f"Договор № УБ-782/9 {phrase}.", "ТЗ", "По договору № УБ-782/9."
                )
                self.assertIn("passed", result["coverage"]["by_code"]["contract_ref"])
        for alternative in (
            "либо УБ-640",
            "или УБ-640",
            "от 32.13.2034",
            "вместо УБ-640",
        ):
            with self.subTest(alternative=alternative):
                result = self.short(
                    "Договор № УБ-782/9.", "ТЗ", f"Договор № УБ-782/9 {alternative}."
                )
                self.assertEqual(outcomes(result, "contract_ref")[0]["type"], "manual")


class PortableCostTests(unittest.TestCase):
    documents = CostComparisonTests.documents

    def test_dimensional_columns_and_unique_text(self):
        for amount, rate, count in (
            ("Итого, руб.", "Расценка за час", "Затраты времени (чел.-ч)"),
            ("Всего, ₽", "Цена, рублей в час", "Объём, ч"),
            ("Результат (руб.)", "Оплата (₽/ч)", "Время, часов"),
            ("Стоимость, руб.", "Руб./чел.-ч", "Чел.-ч"),
            ("Сумма, руб.", "Цена за штуку", "Количество (шт.)"),
        ):
            with self.subTest(rate=rate):
                docs = self.documents(
                    "",
                    [[812, 90, "Переплёт книг", 9, 17]],
                    [amount, rate, "Направление выпуска", count, "№"],
                )
                result = run_rules(docs)
                (finding,) = outcomes(result, "budget_product")
                self.assertEqual(finding["type"], "amount")
                self.assertEqual(finding["calculation"]["delta"], "2.00")
                self.assertEqual(
                    set(finding["sources"]),
                    {f"budget:Работы-2:{col}2" for col in "ABD"},
                )

    def test_no_guessing_from_arithmetic(self):
        for titles, row in (
            (
                ["Описание", "Часы", "Цена", "Сумма", "Группа"],
                ["Гибка", 3, 83, 249, "Лист"],
            ),
            (["Работа", "Часы", "Цена", "Сумма", "Тариф"], ["Гибка", 3, 83, 249, 87]),
            (["Работа", "Часы", "Цена, руб./шт.", "Сумма"], ["Гибка", 3, 83, 249]),
            (["Работа", "Часы", "База, руб.", "Доплата, руб."], ["Гибка", 3, 83, 249]),
            (["Описание", "Часы", "Цена", "Сумма"], [13, 3, 83, 249]),
        ):
            with self.subTest(titles=titles):
                result = run_rules(self.documents("", [row], titles))
                self.assertEqual(
                    outcomes(result, "budget_product")[0]["type"], "manual"
                )

    def test_report_context(self):
        for text in (
            "По результатам проверки общая стоимость выполненных работ составила 731 рубль, включая налог.",
            "Документы приняты на общую сумму 731 руб. по отчёту.",
            "Согласовали итоговую стоимость в размере 731 ₽.",
            "В отчёте отражены работы на сумму 731 рубль.",
            "По отчёту стоимость всех услуг равна 731 рублю.",
        ):
            with self.subTest(text=text):
                docs = self.documents(
                    text, [["Гибка", 8, 90, 720], ["Итого", None, None, 720]]
                )
                (finding,) = outcomes(run_rules(docs), "report_total")
                self.assertEqual(finding["calculation"]["delta"], "11.00")

    def test_exclude_local_and_partial_amounts(self):
        for text in (
            "Внесён аванс на общую сумму 731 руб.",
            "Задача № 17 выполнена на общую сумму 731 руб.",
            "Общая стоимость этапа составила 731 руб.",
            "Общая сумма на 13.02.2031 составила 731 руб.",
            "По позиции согласовали итоговую стоимость 731 руб.",
            "Сумма частичной оплаты составила 731 руб.",
            "Итого: 731 руб. за этап",
        ):
            with self.subTest(text=text):
                docs = self.documents(
                    text, [["Гибка", 8, 90, 720], ["Итого", None, None, 720]]
                )
                self.assertEqual(
                    run_rules(docs)["coverage"]["by_code"]["report_total"],
                    {"not_applicable": 1},
                )

    def test_agreed_work_and_report_prose(self):
        docs = self.documents(
            "На шлифовку стекла ушло 7 часов.",
            [["Шлифовка стекла", 6, 430, 2580], ["Обжиг", 7, 440, 3080]],
            ["Операция цеха", "Объём, ч", "Тариф, ₽/ч", "Всего, ₽"],
        )
        for role in ("application", "specification"):
            docs[role] = text_document(
                role, "На шлифовку стекла предусмотрено 7 часов по 440 рублей в час."
            )
        result = run_rules(docs)
        for code, col in (("task_hours", "B"), ("task_rate", "C")):
            (finding,) = outcomes(result, code)
            self.assertTrue(
                {
                    f"budget:Работы-2:{col}2",
                    "budget:Работы-2:A2",
                    "application:source-1",
                    "specification:source-1",
                }
                <= set(finding["sources"])
            )
            self.assertEqual(
                "report:source-1" in finding["sources"], code == "task_hours"
            )

    def test_pair_without_report(self):
        docs = self.documents("", [["Полировка", 4, 520, 2080]])
        del docs["report"]
        docs["application"] = text_document(
            "application", "В заявке предусмотрено 4 часа по 545 руб. за час."
        )
        (finding,) = outcomes(run_rules(docs), "task_rate")
        self.assertIn("application:source-1", finding["sources"])

    def test_no_binding_by_one_number(self):
        docs = self.documents(
            "Всего затратили 8 часов.",
            [["Сверление", 4, 520, 2080], ["Резка", 8, 330, 2640]],
        )
        docs["application"] = text_document(
            "application", "Указано 4 часа по 330 руб./ч."
        )
        result = run_rules(docs)
        for code in ("task_hours", "task_rate"):
            self.assertFalse(outcomes(result, code))

    def test_hourly_price_and_units(self):
        for price in (
            "Стоимость часа",
            "Цена за час, руб.",
            "Расценка, руб./ч",
            "Почасовой тариф",
        ):
            with self.subTest(price=price):
                docs = self.documents(
                    "Обработка заняла 6 часов.",
                    [["Обработка", 3, 83, 249]],
                    ["Профиль", "Трудоёмкость", price, "Сумма"],
                )
                self.assertEqual(len(outcomes(run_rules(docs), "task_hours")), 1)

    def test_reject_incompatible_or_ambiguous_measurements(self):
        for price, amount in (
            ("Стоимость часа", "Скидка, руб."),
            ("Цена, руб./ч", "НДС, руб."),
            ("Цена за штуку, руб.", "Сумма"),
            ("Ставка, EUR/ч", "Итого"),
            ("Ставка, тыс. ₽/ч", "Итого"),
        ):
            with self.subTest(price=price, amount=amount):
                docs = self.documents(
                    "", [["Обжиг", 3, 83, 249]], ["Профиль", "Часы", price, amount]
                )
                self.assertEqual(
                    outcomes(run_rules(docs), "budget_product")[0]["type"], "manual"
                )

    def test_report_line_wrap_and_partial_or_local_context(self):
        for text, expected in (
            ("Оказаны услуги на общую\nсумму 789 рублей.", "failed"),
            ("В акте итог по отчёту составил 789 руб.", "failed"),
            ("По работам с общей стоимостью 789 рублей дано заключение.", "failed"),
            ("Для задачи № 11. Общая сумма 789 руб.", "not_applicable"),
            ("Общая сумма 789 руб. за первый этап.", "not_applicable"),
            ("Общая стоимость 789 руб./ч.", "not_applicable"),
        ):
            with self.subTest(text=text):
                docs = self.documents(
                    text, [["Гибка", 8, 90, 720], ["Итого", None, None, 720]]
                )
                self.assertEqual(
                    run_rules(docs)["coverage"]["by_code"]["report_total"],
                    {expected: 1},
                )

    def test_anonymous_prose_requires_unambiguous_work(self):
        docs = self.documents(
            "Фактически на выполнение работ ушло 9 часов.",
            [["Полировка", 4, 520, 2080]],
        )
        docs["specification"] = text_document(
            "specification", "Полировка занимает 4 часа по 520 рублей в час."
        )
        (finding,) = outcomes(run_rules(docs), "task_hours")
        self.assertIn("specification:source-1", finding["sources"])
        docs["report"] = text_document("report", "На перерыв ушло 9 часов.")
        self.assertFalse(outcomes(run_rules(docs), "task_hours"))
        docs["specification"] = text_document(
            "specification",
            "Для другой задачи № 23 выделено 4 часа по 630 рублей в час.",
        )
        self.assertFalse(outcomes(run_rules(docs), "task_rate"))

    def test_numeric_columns_reordered_and_unit_variants(self):
        for price, qty in (
            ("Стоимость 1 часа, руб.", "Человеко-часы"),
            ("Тариф (руб. за ч.)", "Кол. часов"),
            ("Рублей за час", "Занятость, ч."),
        ):
            with self.subTest(price=price):
                docs = self.documents(
                    "Для обжига ушло 5 часов.",
                    [[23, "Обжиг", 76, 3, 228], [24, "Роспись", 64, 5, 320]],
                    ["№", "Технологический процесс", price, qty, "К оплате, руб."],
                )
                (finding,) = outcomes(run_rules(docs), "task_hours")
                self.assertIn("budget:Работы-2:D2", finding["sources"])

    def test_text_numbers_are_not_names_and_adjustments_are_not_totals(self):
        for label in ("Налог, руб.", "Доплата, руб.", "Аванс, руб."):
            docs = self.documents(
                "", [["Огранка", 4, 210, 840]], ["Работа", "Время, ч", "Тариф", label]
            )
            self.assertEqual(
                outcomes(run_rules(docs), "budget_product")[0]["type"], "manual"
            )

    def test_total_with_different_field_in_same_sentence(self):
        docs = self.documents(
            "При тарифе 90 руб./ч общая сумма работ составила 800 рублей.",
            [["Разметка", 8, 90, 720], ["Итого", None, None, 720]],
        )
        (finding,) = outcomes(run_rules(docs), "report_total")
        self.assertEqual(finding["calculation"]["delta"], "80.00")

    def test_adjacent_sentences_do_not_carry_another_rate(self):
        docs = self.documents(
            "Обжиг занял 3 часа. По росписи затрачено 2 часа.",
            [["Обжиг", 3, 350, 1050], ["Роспись", 2, 550, 1100]],
        )
        docs["application"] = text_document(
            "application",
            "Обжиг требует 3 часа по 350 рублей в час. Для упаковки предусмотрено 5 часов по 660 рублей в час.",
        )
        result = run_rules(docs)
        self.assertFalse(outcomes(result, "task_rate"))
        self.assertFalse(outcomes(result, "task_hours"))
        self.assertEqual(result["coverage"]["by_code"]["task_rate"], {"passed": 1})

    def test_scoped_report_total_and_ambiguous_values(self):
        for text, expected in (
            ("Подготовили отчёт на сумму 785 рублей с учётом НДС.", "failed"),
            ("В результате всех работ получен итог в размере 785 руб.", "failed"),
            ("В отчёте приведена сумма 785 руб.", "failed"),
            ("В отчёте указана сумма за окраску 785 руб.", "not_applicable"),
            ("К оплате за часть работ 785 рублей.", "not_applicable"),
            ("За переплёт на общую сумму 785 руб. оформлен акт.", "not_applicable"),
            ("Общая сумма 785 руб. или 823 руб.", "manual"),
        ):
            with self.subTest(text=text):
                docs = self.documents(
                    text, [["Гибка", 8, 90, 720], ["Итого", None, None, 720]]
                )
                self.assertEqual(
                    run_rules(docs)["coverage"]["by_code"]["report_total"],
                    {expected: 1},
                )

    def test_multiple_pairs_or_wrong_position_are_not_assigned(self):
        docs = self.documents("Отчёт", [["Заточка", 3, 140, 420]])
        for text in (
            "Для упаковки предусмотрено 5 часов по 220 рублей в час.",
            "Заточка и мойка требуют 3 часа по 160 рублей в час и 4 часа по 160 рублей в час.",
        ):
            with self.subTest(text=text):
                docs["application"] = text_document("application", text)
                result = run_rules(docs)
                self.assertFalse(outcomes(result, "task_rate"))
                self.assertFalse(outcomes(result, "task_hours"))


class WrappedFieldTests(unittest.TestCase):
    def test_contract_ends_before_next_sentence(self):
        for separator in (" ", "\n"):
            for sentence in (
                "21.09.2031 мастер вернул детали.",
                "8 октября 2034 года подписан акт.",
                "Приёмка завершена.",
                "материалы переданы заказчику.",
            ):
                with self.subTest(separator=separator, sentence=sentence):
                    report = f"Договор № 47.{separator}{sentence}"
                    result = run_rules(
                        {
                            "application": text_document(
                                "application", "Договор № 47."
                            ),
                            "report": text_document("report", report),
                        }
                    )
                    self.assertFalse(outcomes(result, "contract_ref"))
                    self.assertEqual(
                        result["coverage"]["by_code"]["contract_ref"].get("passed"), 1
                    )

    def test_comparisons_keep_sources_after_wrap(self):
        docs = package()
        line = "По договору № ДЛ-82/Х от 14.02.2035 общая сумма работ составила 163 451 руб."
        for text in self.variants(line):
            with self.subTest(text=text):
                docs["report"] = text_document("report", text)
                result = run_rules(docs)
                for code, kind in (
                    ("contract_ref", "conflict"),
                    ("report_total", "amount"),
                ):
                    (finding,) = outcomes(result, code)
                    self.assertEqual(finding["type"], kind)
                    self.assertIn("report:source-1", finding["sources"])

    def variants(self, text):
        yield text
        for index, char in enumerate(text):
            if char == " ":
                yield text[:index] + "\n" + text[index + 1 :]
            elif char in "-/":
                yield text[: index + 1] + "\n" + text[index + 1 :]
        yield text.replace(" ", "\r\n  ")

    def test_contract_wraps_in_prose(self):
        for number, phrase in (
            ("БК.29/М-6", "В рамках договора № {} от 16.04.2032 работы завершены."),
            (
                "РТ-81/К7",
                "Согласно договору № {} от 17 апреля 2032 года работы приняты.",
            ),
            (
                "Q5/В-29",
                "В соответствии с договором № {} от 02.08.2030, работы переданы.",
            ),
            (
                "СА-137/З",
                "По условиям договора № {} от 03.12.2031 и заявки № В-93 выполнены работы.",
            ),
            ("Н4-З/71", "В договоре № {} от 11.07.2033 предусмотрены работы."),
        ):
            for text in self.variants(phrase.format(number)):
                with self.subTest(text=text):
                    field = contract_reference(text_document("report", text))
                    self.assertEqual(field.value, number.casefold())
                    self.assertEqual(field.refs, ("report:source-1",))

    def test_total_wraps_in_prose(self):
        for phrase in (
            "По результатам проверки общая стоимость всех работ составила 48 612,35 рублей.",
            "Услуги оказаны на общую сумму 48 612,35 руб. с учётом НДС.",
            "В отчёте приведена итоговая стоимость в размере 48 612,35 ₽.",
            "Заказчик подтвердил общую сумму по всему отчёту 48 612,35 руб.",
        ):
            for text in self.variants(phrase):
                with self.subTest(text=text):
                    field = report_amount(text_document("report", text))
                    self.assertEqual(str(field.value), "48612.35")
                    self.assertEqual(field.refs, ("report:source-1",))

    def test_wraps_preserve_boundaries(self):
        for text in (
            "Договор № Т4/А\nили Т5/Б",
            "Договор № Т4/А\nот 35.14.2032",
            "Договор №\nЗаявка № 81",
            "Договор №\nДата фото: 08.03.2033",
            "Договор № Т4/А\nДоговор № Т5/Б",
        ):
            with self.subTest(text=text):
                self.assertFalse(contract_reference(text_document("report", text)))
        for text in (
            "По позиции согласована\nобщая стоимость 150 рублей.",
            "Аванс на общую\nсумму 320 рублей.",
            "Задача № 3. Общая\nстоимость 410 руб.",
            "Задача № 3.\nОбщая стоимость 410 руб.",
            "Общая стоимость\nпозиции 410 руб.",
        ):
            with self.subTest(text=text):
                self.assertTrue(report_amount(text_document("report", text)).absent)
        report = text_document("report", "Договор №\nИтого:", "Ф-78\n960 руб.")
        for page, part in enumerate(report.fragments, 1):
            part.page = page
        self.assertFalse(contract_reference(report))
        self.assertFalse(report_amount(report))

    def test_wrapped_totals_and_other_fields(self):
        for text in (
            "Общая сумма 659 руб.\nили 831 руб.",
            "Итого: 659 руб.\nИтого: 831 руб.",
        ):
            field = report_amount(text_document("report", text))
            self.assertFalse(field)
            self.assertFalse(field.absent)
        report = text_document(
            "report",
            "Договор №\nЗЯ-17/В от 12.06.2031\nЗаявка № Ф-7\nИтого:\n34 721 руб.",
        )
        self.assertEqual(contract_reference(report).value, "зя-17/в")
        self.assertEqual(str(report_amount(report).value), "34721.00")
        for text in self.variants("Итоговая стоимость: 34 721"):
            self.assertEqual(
                str(report_amount(text_document("report", text)).value), "34721.00"
            )
        separate = text_document("report", "Итого: 34 721\nДоговор № К-38")
        self.assertEqual(str(report_amount(separate).value), "34721.00")
