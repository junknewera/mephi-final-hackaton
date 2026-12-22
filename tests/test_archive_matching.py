import unittest
from datetime import date

from auditor.archive import lines, reference, run_archive
from auditor.documents import Document, Fragment
from auditor.rules_fields import contract_reference

REF = "Договор № СТ-91 от 12.01.2024"
PLAN = (
    "1. Переплёт книг  шт.  10  70,00  700,00",
    "2. Печать афиш  шт.  20  90,00  1 800,00",
)


def document(role, *rows):
    return Document(
        role,
        role,
        [
            Fragment(f"{role}:{i}", f"строка {i}", row)
            for i, row in enumerate((REF, *rows), 1)
        ],
    )


class ContractSuffixTests(unittest.TestCase):
    def test_identifier_matches_standard_rules(self):
        for number in (
            "5294Г",
            "К-832117Г",
            "18/2029Г",
            "04.05.2031Г",
            "7231Г-Б",
            "6142Д",
        ):
            with self.subTest(number=number):
                doc = document("contract")
                doc.fragments[0].text = f"Договор № {number}."
                standard = contract_reference(doc)
                self.assertEqual(standard.value, number.casefold())
                self.assertEqual(
                    reference(lines(doc), "contract").value, (standard.value, None)
                )

    def test_year_markers_belong_to_date_in_both_orders(self):
        for marker in ("г.", " г.", " г", "г", " года", "\u00a0г."):
            for title in (
                f"Договор от «08» июля 2031{marker} № М-5217Г;",
                f"Договор №М-5217Г от 08.07.2031{marker},",
                f"Договор от 08.07.2031{marker}, №М-5217Г.",
                f"Договор № М-5217Г, от 8 июля 2031{marker}",
            ):
                with self.subTest(title=title):
                    doc = document("contract")
                    doc.fragments[0].text = title
                    self.assertEqual(
                        reference(lines(doc), "contract").value,
                        ("м-5217г", date(2031, 7, 8)),
                    )

    def test_different_suffix_or_digits_are_not_the_same_contract(self):
        for number in ("7183", "7183Д", "7184Г"):
            with self.subTest(number=number):
                docs = {
                    role: document(role) for role in ("contract", "financial", "report")
                }
                for doc in docs.values():
                    doc.fragments[0].text = "Договор № 7183Г от 12.02.2030 г."
                title = f"По договору от 12.02.2030г. № {number},"
                docs["financial"].fragments[0].text = title
                checks = run_archive(docs)["coverage"]["by_code"]
                self.assertEqual(checks["contract_ref"], {"failed": 1})


def audit_rows(*items, total, plan=PLAN):
    return run_archive(
        {
            "contract": document("contract", "Калькуляция", *plan, "Итого: 2 500,00"),
            "financial": document(
                "financial",
                "Финансовый отчёт за март 2024 года",
                "Калькуляция  Фактические затраты",
                *items,
                f"Итого: {total},00  120,00",
            ),
            "report": document("report", "Отчёт за март 2024 года"),
        }
    )


class PositionMatchingTests(unittest.TestCase):
    def test_renumbering_keeps_the_physical_sources(self):
        result = audit_rows(
            "1 Печать афиш  шт  2  180,00  80,00",
            "2 ПЕРЕПЛЕТ  КНИГ  шт  1  70,00  40,00",
            total=250,
        )
        checks = [c for c in result["calculations"] if c["code"] == "position_price"]
        self.assertEqual(len(checks), 2)
        self.assertTrue(all(c["matches"] for c in checks))
        self.assertEqual(
            {tuple(c["sources"]) for c in checks},
            {
                ("financial:4", "contract:4", "financial:4"),
                ("financial:5", "contract:3", "financial:5"),
            },
        )

    def test_partial_report_keeps_real_price_difference(self):
        result = audit_rows("1 Печать афиш  шт  2  140,00  120,00", total=140)
        findings = [f for f in result["findings"] if f["code"] == "position_price"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["calculation"]["delta"], "-40.00")
        self.assertEqual(set(findings[0]["sources"]), {"contract:4", "financial:4"})
        self.assertEqual(
            result["coverage"]["by_code"]["financial_total"], {"passed": 1}
        )

    def test_ambiguous_names_do_not_suppress_a_clear_mismatch(self):
        plan = (
            "1. Переплёт книг  шт  9  70,00  630,00",
            PLAN[1],
            "3. Переплёт книг  шт  2  35,00  70,00",
        )
        result = audit_rows(
            "1 Переплёт книг  шт  1  45,00  40,00",
            "2 Печать афиш  шт  1  80,00  80,00",
            total=125,
            plan=plan,
        )
        checks = result["coverage"]["by_code"]["position_price"]
        self.assertEqual(checks, {"manual": 1, "failed": 1})
        manual = next(
            f
            for f in result["findings"]
            if f["code"] == "position_price" and f["type"] == "manual"
        )
        self.assertEqual(
            set(manual["sources"]), {"financial:4", "contract:3", "contract:5"}
        )

    def test_same_name_in_two_units_uses_the_matching_unit(self):
        plan = ("1. Печать афиш  час  10  70,00  700,00", PLAN[1])
        result = audit_rows(
            "1 Печать афиш  шт  2  180,00  120,00", total=180, plan=plan
        )
        self.assertEqual(result["coverage"]["by_code"]["position_price"], {"passed": 1})

    def test_repeated_report_name_needs_review(self):
        result = audit_rows(
            "1 Печать афиш  шт  1  80,00  40,00",
            "2 Печать афиш  шт  1  90,00  80,00",
            total=170,
        )
        self.assertEqual(result["coverage"]["by_code"]["position_price"], {"manual": 1})

    def test_number_cannot_resolve_missing_or_different_name_or_unit(self):
        for label in ("", "Печать буклетов", "Переплёт книг"):
            unit = "час" if label == "Переплёт книг" else "шт"
            with self.subTest(label=label):
                result = audit_rows(f"1 {label} {unit}  2  180,00  120,00", total=180)
                self.assertEqual(
                    result["coverage"]["by_code"]["position_price"], {"manual": 1}
                )


def dates(agreed, reported):
    return run_archive(
        {
            "contract": document("contract", f"Выставка: {agreed}"),
            "financial": document("financial", "Финансовый отчёт за июнь 2024 года"),
            "report": document("report", f"Выставка: {reported}"),
        }
    )


class EventDatesTests(unittest.TestCase):
    def test_equivalent_sets(self):
        for text in (
            "8, 9 и 10 июня 2024 года",
            "10, 8, 9 июня 2024 г.",
            "8 и 9-10 июня 2024",
            "8 июня 2024 г. (с 09:00 до 12:00), 9 и 10 июня 2024",
            "8, 9 и\n10 июня 2024",
        ):
            with self.subTest(text=text):
                result = dates("8 - 10 июня 2024 г.", text)
                self.assertEqual(
                    result["coverage"]["by_code"]["event_dates"], {"passed": 1}
                )

    def test_same_last_day_does_not_hide_difference(self):
        for text in ("8 и 10 июня 2024", "7, 9 и 10 июня 2024", "10 июня 2024"):
            with self.subTest(text=text):
                result = dates("8, 9, 10 июня 2024", text)
                self.assertEqual(
                    result["coverage"]["by_code"]["event_dates"], {"failed": 1}
                )

    def test_wrapped_list_preserves_each_source_and_month(self):
        docs = {
            "contract": document("contract", "Выставка: 30 июня 2024 и 2 июля 2024"),
            "financial": document("financial", "Финансовый отчёт"),
            "report": document("report", "Выставка: 30 июня 2024,", "1 и 2 июля 2024"),
        }
        result = run_archive(docs)
        finding = next(f for f in result["findings"] if f["code"] == "event_dates")
        self.assertEqual(finding["type"], "conflict")
        self.assertEqual(
            set(finding["sources"]), {"contract:2", "report:2", "report:3"}
        )

    def test_unreadable_or_impossible_day_cannot_be_dropped(self):
        for text in (
            "31, 10 июня 2024",
            "8 или 10 июня 2024",
            "11-8, 10 июня 2024",
            "?, 10 июня 2024",
            "10 июня 2024 и 12",
            "10 июня 2024, 31 июня 2024",
        ):
            with self.subTest(text=text):
                result = dates("10 июня 2024", text)
                self.assertEqual(
                    result["coverage"]["by_code"]["event_dates"], {"manual": 1}
                )
                finding = next(
                    f for f in result["findings"] if f["code"] == "event_dates"
                )
                self.assertEqual(set(finding["sources"]), {"contract:2", "report:2"})
