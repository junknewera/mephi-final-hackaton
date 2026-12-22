import unittest

from auditor.archive import run_archive
from auditor.documents import Document, Fragment
from auditor.rules import run_rules


def document(role, *parts):
    return Document(
        role,
        role,
        [
            Fragment(f"{role}:{i}", "", text, page=1, ocr=ocr)
            for i, (text, ocr) in enumerate(parts, 1)
        ],
    )


def comparison(docs, code):
    result = run_rules(docs)
    (item,) = [c for c in result["comparisons"] if c["code"] == code]
    return item, result


class OcrReferenceTests(unittest.TestCase):
    def test_only_the_ocr_letter_difference_needs_review(self):
        for label, code in (("Заявка", "application_ref"), ("Договор", "contract_ref")):
            for scanned in ("application", "report"):
                with self.subTest(code=code, scanned=scanned):
                    values = {"application": "ВХ-004/Р", "report": "BX-004/P"}
                    docs = {
                        role: document(
                            role,
                            ("Заголовок", False),
                            (f"{label} № {number}", role == scanned),
                        )
                        for role, number in values.items()
                    }
                    item, result = comparison(docs, code)
                    self.assertEqual(item["verdict"], "manual")
                    self.assertEqual(
                        result["coverage"]["by_code"][code].get("failed", 0), 0
                    )
                    (finding,) = [f for f in result["findings"] if f["code"] == code]
                    self.assertEqual(finding["type"], "manual")
                    self.assertEqual(finding["sources"], ["application:2", "report:2"])
                    self.assertIn("OCR", finding["explanation"])
                    for role, number in values.items():
                        self.assertIn(number, finding["explanation"])
                        self.assertEqual(
                            docs[role].fragments[1].text, f"{label} № {number}"
                        )

    def test_quoted_spelling_keeps_the_source_punctuation_and_case(self):
        docs = {
            "application": document("application", ("Договор № Ае–090/С", False)),
            "report": document("report", ("Договор № Ae-090/C", True)),
        }
        item, _ = comparison(docs, "contract_ref")
        self.assertEqual(item["verdict"], "manual")
        self.assertIn("«Ае–090/С»", item["explanation"])
        self.assertIn("«Ae-090/C»", item["explanation"])

    def test_native_and_nonvisual_differences_remain_conflicts(self):
        for label, code in (("Заявка", "application_ref"), ("Договор", "contract_ref")):
            for left, right, scanned in (
                ("СЕ-018", "CE-018", False),
                ("СЕ-018", "CE-019", True),
                ("СЕ-018", "CE-18", True),
                ("СЕ-018", "CE/018", True),
                ("СЕ-018", "SE-018", True),
                ("ЗО-018", "30-018", True),
                ("в-018", "b-018", True),
                ("СЕ-018 от 13.10.2031", "CE-018 от 14.10.2031", True),
            ):
                with self.subTest(code=code, right=right, scanned=scanned):
                    docs = {
                        "application": document(
                            "application", (f"{label} № {left}", False)
                        ),
                        "report": document(
                            "report",
                            ("Отдельный скан", True),
                            (f"{label} № {right}", scanned),
                        ),
                    }
                    item, _ = comparison(docs, code)
                    self.assertEqual(item["verdict"], "conflict")

    def test_three_sources_keep_independent_native_evidence(self):
        for records, expected in (
            ((("М-703", False), ("М-703", False), ("M-703", True)), "manual"),
            ((("М-703", False), ("M-703", True), ("М-703", False)), "manual"),
            ((("М-703", True), ("М-703", False), ("M-703", False)), "conflict"),
            ((("М-703", False), ("M-703", False), ("M-703", True)), "conflict"),
            ((("М-703", False), ("М-705", False), ("M-703", True)), "conflict"),
        ):
            with self.subTest(records=records):
                docs = {
                    role: document(role, (f"Заявка № {number}", scanned))
                    for role, (number, scanned) in zip(
                        ("application", "specification", "report"), records, strict=True
                    )
                }
                item, result = comparison(docs, "application_ref")
                self.assertEqual(item["verdict"], expected)
                (finding,) = [
                    f for f in result["findings"] if f["code"] == "application_ref"
                ]
                self.assertEqual(finding["type"], expected)
                if expected == "conflict":
                    self.assertIn("specification:1", finding["sources"])
                    self.assertIn(
                        "report:1" if records[0][1] else "application:1",
                        finding["sources"],
                    )

    def test_confusion_is_local_to_the_compared_reference(self):
        docs = {
            "application": document(
                "application", ("Заявка № ОТ-56. Договор № А-23.", False)
            ),
            "report": document("report", ("Заявка № OT-56. Договор № A-28.", True)),
        }
        result = run_rules(docs)
        self.assertEqual(
            {
                i["code"]: i["verdict"]
                for i in result["comparisons"]
                if i["code"] in ("application_ref", "contract_ref")
            },
            {"application_ref": "manual", "contract_ref": "conflict"},
        )

    def test_identical_number_is_unchanged_and_primary_sources_are_independent(self):
        docs = {
            "application": document(
                "application", ("Договор № К-350 от 08.06.2032", False)
            ),
            "report": document("report", ("Договор № К-350 от 08.06.2032", True)),
            "act": document("act", ("Договор № K-350 от 8 июня 2032", True)),
            "invoice": document("invoice", ("Договор № K-350 от 08.06.2032", False)),
        }
        self.assertCountEqual(
            [
                (i["verdict"], i["evidence"])
                for i in run_rules(docs)["comparisons"]
                if i["code"] == "contract_ref"
            ],
            [
                ("covered", ["report:1"]),
                ("manual", ["act:1"]),
                ("conflict", ["invoice:1"]),
            ],
        )

    def test_invoice_number_is_outside_the_ocr_exception(self):
        docs = {
            "invoice": document("invoice", ("Счёт № ЕС-072 от 10.01.2038", False)),
            "payment": document(
                "payment",
                ("Назначение платежа: Оплата по счёту № EC-072 от 10.01.2038", True),
            ),
        }
        item, _ = comparison(docs, "payment_ref")
        self.assertEqual(item["verdict"], "conflict")

    def test_archive_keeps_native_date_conflict_when_an_ocr_page_is_present(self):
        docs = {
            "contract": document("contract", ("Договор № Н-89 от 03.02.2035", False)),
            "financial": document("financial", ("Договор № H-89 от 03.02.2035", True)),
            "report": document("report", ("Договор № Н-89 от 04.02.2035", False)),
        }
        (finding,) = [
            f for f in run_archive(docs)["findings"] if f["code"] == "contract_ref"
        ]
        self.assertEqual(finding["type"], "conflict")
        self.assertEqual(finding["sources"], ["contract:1", "report:1"])


class ReferenceEvidenceTests(unittest.TestCase):
    def test_scanned_request_cannot_hide_a_native_contract_conflict(self):
        for report, act in (("РС-062", "PC-062"), ("PC-062", "РС-062")):
            with self.subTest(report=report):
                docs = {
                    "application": document("application", ("Договор № РС-062", True)),
                    "report": document(
                        "report", ("Итоги", False), (f"Договор № {report}", False)
                    ),
                    "act": document("act", (f"Договор № {act}", False)),
                }
                items = [
                    c
                    for c in run_rules(docs)["comparisons"]
                    if c["code"] == "contract_ref"
                ]
                self.assertNotIn("covered", [c["verdict"] for c in items])
                (conflict,) = [c for c in items if c["verdict"] == "conflict"]
                self.assertCountEqual(
                    [conflict["source"], *conflict["evidence"]], ["report:2", "act:1"]
                )

    def test_agreeing_native_contracts_do_not_make_a_scan_decisive(self):
        for number, expected in (("ТХ-90", "covered"), ("TX-90", "manual")):
            with self.subTest(number=number):
                docs = {
                    "application": document("application", ("Договор № ТХ-90", True)),
                    "report": document("report", (f"Договор № {number}", False)),
                    "invoice": document("invoice", (f"Договор № {number}", False)),
                }
                items = [
                    c
                    for c in run_rules(docs)["comparisons"]
                    if c["code"] == "contract_ref"
                ]
                self.assertEqual({c["verdict"] for c in items}, {expected})

    def test_date_belongs_to_number_across_line_breaks(self):
        for label, code in (("Заявка", "application_ref"), ("Договор", "contract_ref")):
            for day, expected in ((22, "manual"), (23, "conflict")):
                for date in (
                    f"{day}.09.2038",
                    f"{day}.09.\n2038",
                    f"{day}.\n09.\n2038",
                ):
                    with self.subTest(label=label, date=date):
                        docs = {
                            "application": document(
                                "application",
                                (f"{label} № ОН-721 от 22.09.2038", False),
                            ),
                            "report": document(
                                "report", (f"{label} № OH-721 от {date}", True)
                            ),
                        }
                        item, _ = comparison(docs, code)
                        self.assertEqual(item["verdict"], expected)
                        self.assertEqual(item["evidence"], ["report:1"])

    def test_same_token_in_neighbouring_field_never_supplies_the_date(self):
        for label, code in (("Заявка", "application_ref"), ("Договор", "contract_ref")):
            for own, other, expected in ((2, 8, "manual"), (8, 2, "conflict")):
                target = f"{label} № ЕС-51 от 0{own}.03.2036."
                receipt = f"Счёт № ЕС-51 от 0{other}.03.2036."
                for row in (f"{target} {receipt}", f"{receipt} {target}"):
                    with self.subTest(row=row):
                        docs = {
                            "application": document(
                                "application", (f"{label} № EC-51 от 02.03.2036", False)
                            ),
                            "report": document("report", (row, True)),
                        }
                        item, _ = comparison(docs, code)
                        self.assertEqual(item["verdict"], expected)

    def test_only_dated_specification_proves_application_date_conflict(self):
        for date, expected in (("25.01.2037", "conflict"), ("26.01.2037", "manual")):
            with self.subTest(date=date):
                docs = {
                    "application": document("application", ("Заявка № НТ-925", False)),
                    "specification": document(
                        "specification",
                        ("Условия", False),
                        (f"К заявке № НТ-925 от {date}", False),
                    ),
                    "report": document(
                        "report", ("Заявка № HT-925 от 26.01.2037", True)
                    ),
                }
                item, result = comparison(docs, "application_ref")
                self.assertEqual(item["verdict"], expected)
                if expected == "conflict":
                    (finding,) = [
                        f for f in result["findings"] if f["code"] == "application_ref"
                    ]
                    self.assertIn("specification:2", finding["sources"])
                    self.assertIn("report:1", finding["sources"])
                    self.assertIn(date, finding["explanation"])
                    self.assertIn("26.01.2037", finding["explanation"])

    def test_inconsistent_dates_in_one_source_do_not_prove_a_conflict(self):
        for label, code in (("Заявка", "application_ref"), ("Договор", "contract_ref")):
            with self.subTest(label=label):
                docs = {
                    "application": document(
                        "application", (f"{label} № О-81 от 12.02.2034", False)
                    ),
                    "report": document(
                        "report",
                        (f"{label} № О-81 от 12.02.2034", True),
                        (f"{label} № О-81 от 17.02.2034", True),
                    ),
                }
                item, _ = comparison(docs, code)
                self.assertEqual(item["verdict"], "manual")
                self.assertEqual(item["evidence"], ["report:1", "report:2"])

    def test_split_heading_uses_the_source_of_the_number(self):
        for scanned_number, expected in ((True, "manual"), (False, "conflict")):
            with self.subTest(scanned_number=scanned_number):
                docs = {
                    "application": document(
                        "application", ("Заявка № АР-77 от 16.11.2034", False)
                    ),
                    "report": document(
                        "report",
                        ("По заявке", not scanned_number),
                        ("№ AP-77 от 16.11.2034", scanned_number),
                    ),
                }
                item, _ = comparison(docs, "application_ref")
                self.assertEqual(item["verdict"], expected)
                self.assertEqual(item["evidence"], ["report:1", "report:2"])

    def test_only_dated_occurrences_support_the_date_conflict(self):
        for label, code in (("Заявка", "application_ref"), ("Договор", "contract_ref")):
            with self.subTest(label=label):
                docs = {
                    "application": document(
                        "application",
                        (f"{label} № Х-59", False),
                        (f"{label} № Х-59 от 04.07.2036", False),
                    ),
                    "report": document(
                        "report", (f"{label} № X-59 от 05.07.2036", True)
                    ),
                }
                item, _ = comparison(docs, code)
                self.assertEqual(item["verdict"], "conflict")
                self.assertEqual(item["source"], "application:2")
                self.assertEqual(item["evidence"], ["report:1"])

    def test_case_folding_before_the_field_does_not_shift_its_number(self):
        for label, code in (("Заявка", "application_ref"), ("Договор", "contract_ref")):
            for number, scanned, expected in (
                ("В-53", False, "covered"),
                ("B-53", True, "manual"),
            ):
                with self.subTest(label=label, number=number):
                    docs = {
                        "application": document(
                            "application", (f"{label} № В-53", False)
                        ),
                        "report": document(
                            "report", (f"Straße, {label} № {number}", scanned)
                        ),
                    }
                    item, _ = comparison(docs, code)
                    self.assertEqual(item["verdict"], expected)
                    if scanned:
                        self.assertIn(f"«{number}»", item["explanation"])


class ReferenceSourceTests(unittest.TestCase):
    def test_undated_reference_does_not_mask_disagreement_between_dated_sources(self):
        for label, code, third in (
            ("Договор", "contract_ref", "invoice"),
            ("Заявка", "application_ref", "specification"),
        ):
            for scanned in (False, True):
                for left, right in ((10, 12), (12, 10), (10, 10)):
                    with self.subTest(label=label, scanned=scanned, days=(left, right)):
                        title = f"{label} № ФН-073"
                        docs = {
                            "application": document("application", (title, scanned)),
                            "report": document(
                                "report", (f"{title} от {left}.04.2039", False)
                            ),
                            third: document(
                                third, (f"{title} от {right}.04.2039", False)
                            ),
                        }
                        result = run_rules(docs)
                        checks = [c for c in result["comparisons"] if c["code"] == code]
                        if left == right:
                            self.assertEqual(
                                {c["verdict"] for c in checks}, {"covered"}
                            )
                            continue
                        (conflict,) = checks
                        self.assertEqual(conflict["verdict"], "conflict")
                        self.assertCountEqual(
                            [conflict["source"], *conflict["evidence"]],
                            ["report:1", f"{third}:1"],
                        )

    def test_different_number_does_not_remove_the_independent_date_conflict(self):
        for label, code, other in (
            ("Договор", "contract_ref", "act"),
            ("Заявка", "application_ref", "specification"),
        ):
            for dated, unrelated in (("report", other), (other, "report")):
                for scanned in (True, False):
                    with self.subTest(label=label, dated=dated, scanned=scanned):
                        title = f"{label} № Ц-518"
                        docs = {
                            "application": document(
                                "application", (f"{title} от 06.12.2042", scanned)
                            ),
                            dated: document(dated, (f"{title} от 07.12.2042", False)),
                            unrelated: document(
                                unrelated, (f"{label} № Ц-519 от 18.12.2042", False)
                            ),
                        }
                        result = run_rules(docs)
                        issues = [f for f in result["findings"] if f["code"] == code]
                        self.assertEqual(
                            [f["type"] for f in issues], ["conflict", "conflict"]
                        )
                        (dates,) = [
                            f for f in issues if "06.12.2042" in f["explanation"]
                        ]
                        self.assertIn("07.12.2042", dates["explanation"])
                        self.assertCountEqual(
                            dates["sources"], ["application:1", f"{dated}:1"]
                        )
                        (numbers,) = [f for f in issues if f is not dates]
                        self.assertIn(f"{unrelated}:1", numbers["sources"])
                        if scanned:
                            self.assertNotIn("application:1", numbers["sources"])

    def test_repeated_scan_does_not_replace_native_evidence(self):
        for label, code in (("Заявка", "application_ref"), ("Договор", "contract_ref")):
            for first_scan in (True, False):
                for by_date in (True, False):
                    with self.subTest(
                        label=label, by_date=by_date, first_scan=first_scan
                    ):
                        text = f"{label} № МТ-63 от 03.08.2041"
                        base = (
                            text.replace("03.08", "04.08")
                            if by_date
                            else text.replace("МТ", "MT")
                        )
                        docs = {
                            "application": document("application", (base, False)),
                            "report": document(
                                "report", (text, first_scan), (text, not first_scan)
                            ),
                        }
                        item, result = comparison(docs, code)
                        self.assertEqual(item["verdict"], "conflict")
                        (finding,) = [
                            f for f in result["findings"] if f["code"] == code
                        ]
                        expected = "report:2" if first_scan else "report:1"
                        self.assertEqual(
                            finding["sources"], ["application:1", expected]
                        )

    def test_multiple_copies_of_one_date_do_not_multiply_findings(self):
        title = "Договор № У-378"
        docs = {
            "application": document("application", (f"{title} от 11.03.2037", False)),
            "invoice": document("invoice", (f"{title} от 19.03.2037", False)),
            "report": document("report", (f"{title} от 19.03.2037", True)),
            "act": document("act", (f"{title} от 19.03.2037", False)),
        }
        item, result = comparison(docs, "contract_ref")
        self.assertEqual(item["verdict"], "conflict")
        (finding,) = [f for f in result["findings"] if f["code"] == "contract_ref"]
        self.assertEqual(finding["sources"][0], "application:1")
        self.assertNotIn("report:1", finding["sources"])
        self.assertIn("act:1", finding["sources"])

    def test_undated_native_copy_cannot_replace_the_only_dated_evidence(self):
        for label, code in (("Заявка", "application_ref"), ("Договор", "contract_ref")):
            with self.subTest(label=label):
                title = f"{label} № П-63"
                docs = {
                    "application": document(
                        "application", (f"{title} от 01.05.2040", False)
                    ),
                    "report": document(
                        "report", (f"{title} от 02.05.2040", True), (title, False)
                    ),
                }
                item, _ = comparison(docs, code)
                self.assertEqual(item["verdict"], "conflict")
                self.assertEqual(item["evidence"], ["report:1"])

    def test_duplicates_in_separate_roles_prove_one_number_conflict(self):
        for scanned in ("application", "report", "invoice"):
            with self.subTest(scanned=scanned):
                title = "Договор № Ж-88"
                docs = {
                    "application": document(
                        "application", (title, scanned == "application")
                    ),
                    "act": document("act", (title, False)),
                    "report": document(
                        "report", ("Договор № Ж-89", scanned == "report")
                    ),
                    "invoice": document(
                        "invoice", ("Договор № Ж-89", scanned == "invoice")
                    ),
                }
                (finding,) = [
                    f
                    for f in run_rules(docs)["findings"]
                    if f["code"] == "contract_ref"
                ]
                self.assertEqual(finding["type"], "conflict")
                self.assertNotIn(f"{scanned}:1", finding["sources"])
                self.assertTrue(
                    {"act:1", "application:1"}.intersection(finding["sources"])
                )
                self.assertTrue(
                    {"report:1", "invoice:1"}.intersection(finding["sources"])
                )

    def test_identical_scanned_copy_does_not_add_a_second_date_dispute(self):
        for label, code in (("Договор", "contract_ref"), ("Заявка", "application_ref")):
            with self.subTest(label=label):
                other = "act" if code == "contract_ref" else "specification"
                original = f"{label} № О-237 от 11.01.2038"
                docs = {
                    "application": document("application", (original, True)),
                    other: document(other, (original, False)),
                    "report": document(
                        "report", (f"{label} № O-237 от 17.01.2038", False)
                    ),
                }
                (finding,) = [
                    f for f in run_rules(docs)["findings"] if f["code"] == code
                ]
                self.assertEqual(finding["type"], "conflict")
                self.assertCountEqual(finding["sources"], [f"{other}:1", "report:1"])

    def test_manual_comparison_uses_the_native_copy_from_another_document(self):
        for label, code, role in (
            ("Договор", "contract_ref", "invoice"),
            ("Заявка", "application_ref", "specification"),
        ):
            with self.subTest(label=label):
                title = f"{label} № АУ-68"
                docs = {
                    "application": document("application", (title, True)),
                    role: document(role, (title, False)),
                    "report": document("report", (f"{label} № AУ-68", True)),
                }
                (finding,) = [
                    f for f in run_rules(docs)["findings"] if f["code"] == code
                ]
                self.assertEqual(finding["type"], "manual")
                self.assertCountEqual(finding["sources"], [f"{role}:1", "report:1"])


class ReferenceAlternativesTests(unittest.TestCase):
    kinds = (
        ("Договор", "contract_ref", "invoice"),
        ("Заявка", "application_ref", "specification"),
    )

    def test_number_conflict_must_hold_for_every_alternative(self):
        for label, code, _ in self.kinds:
            for role in ("application", "report"):
                for extra, scan, expected in (
                    ("PC-308", True, "conflict"),
                    ("РС-309", False, "conflict"),
                    ("PC-307", True, "manual"),
                    ("РС-307", False, "manual"),
                ):
                    alternatives = (
                        (f"{label} № РС-308", False),
                        (f"{label} № {extra}", scan),
                    )
                    for parts in (alternatives, alternatives[::-1]):
                        with self.subTest(label=label, role=role, parts=parts):
                            other = "report" if role == "application" else "application"
                            docs = {
                                role: document(role, *parts),
                                other: document(other, (f"{label} № РС-307", False)),
                            }
                            check, _ = comparison(docs, code)
                            self.assertEqual(check["verdict"], expected)
                            self.assertCountEqual(
                                [check["source"], *check["evidence"]],
                                [f"{role}:1", f"{role}:2", f"{other}:1"],
                            )

    def test_dated_copy_does_not_hide_the_date_or_create_a_manual(self):
        for label, code, third in self.kinds:
            roles = ("application", third, "report")
            for scan in roles:
                for single in roles:
                    if single == scan:
                        continue
                    with self.subTest(label=label, scan=scan, single=single):
                        docs = {}
                        for role in roles:
                            number = (
                                "EC-81 от 23.02.2044"
                                if role == single
                                else "ЕС-81 от 21.02.2044"
                            )
                            docs[role] = document(
                                role, (f"{label} № {number}", role == scan)
                            )
                        item, _ = comparison(docs, code)
                        self.assertEqual(item["verdict"], "conflict")
                        self.assertCountEqual(
                            [item["source"], *item["evidence"]],
                            [f"{role}:1" for role in docs if role != scan],
                        )
                        self.assertIn("21.02.2044", item["explanation"])
                        self.assertIn("23.02.2044", item["explanation"])

    def test_consistent_distinct_facts_are_both_covered(self):
        for label, code, _ in self.kinds:
            title = f"{label} № Г-006"
            dated = f"{title} от 30.10.2043"
            for scan in (False, True):
                pair = ((title, False), (dated, scan))
                for parts in (pair, pair[::-1]):
                    with self.subTest(label=label, parts=parts):
                        docs = {
                            "application": document("application", *parts),
                            "report": document("report", (dated, False)),
                        }
                        item, result = comparison(docs, code)
                        self.assertEqual(item["verdict"], "covered")
                        self.assertCountEqual(
                            [item["source"], *item["evidence"]],
                            ["application:1", "application:2", "report:1"],
                        )
                        self.assertEqual(result["coverage"]["reviewed"], 2)

    def test_date_disagreement_survives_only_if_no_reading_can_agree(self):
        for label, code, _ in self.kinds:
            for number in ("ОР-94", "OP-94"):
                for day, expected in (
                    (11, "manual"),
                    (14, "conflict"),
                    (15, "conflict"),
                ):
                    pair = (
                        (f"{label} № ОР-94 от 14.06.2046", False),
                        (f"{label} № {number} от {day}.06.2046", True),
                    )
                    for parts in (pair, pair[::-1]):
                        with self.subTest(label=label, parts=parts):
                            docs = {
                                "application": document(
                                    "application",
                                    (f"{label} № ОР-94 от 11.06.2046", False),
                                ),
                                "report": document("report", *parts),
                            }
                            item, _ = comparison(docs, code)
                            self.assertEqual(item["verdict"], expected)
                            if day != 14:
                                self.assertCountEqual(
                                    item["evidence"], ["report:1", "report:2"]
                                )

    def test_number_and_date_can_require_different_layers(self):
        for label, code, _ in self.kinds:
            title = f"{label} № X-480"
            pair = ((title, False), (f"{title} от 06.08.2047", True))
            for parts in (pair, pair[::-1]):
                with self.subTest(label=label, parts=parts):
                    docs = {
                        "application": document(
                            "application", (f"{label} № Х-480 от 07.08.2047", False)
                        ),
                        "report": document("report", *parts),
                    }
                    item, _ = comparison(docs, code)
                    self.assertEqual(item["verdict"], "conflict")
                    self.assertCountEqual(item["evidence"], ["report:1", "report:2"])
                    self.assertIn("06.08.2047", item["explanation"])
                    self.assertIn("07.08.2047", item["explanation"])

    def test_ambiguous_source_cannot_replace_the_two_decisive_sources(self):
        for label, code, other in self.kinds:
            one, two = (f"{label} № Я-{n}" for n in (260, 261))
            for parts in (((one, False), (two, False)), ((two, False), (one, False))):
                with self.subTest(label=label, parts=parts):
                    docs = {
                        "application": document("application", *parts),
                        "report": document("report", (one, False)),
                        other: document(other, (two, False)),
                    }
                    item, _ = comparison(docs, code)
                    self.assertEqual(item["verdict"], "conflict")
                    self.assertCountEqual(
                        [item["source"], *item["evidence"]], ["report:1", f"{other}:1"]
                    )

    def test_inconsistent_copy_is_not_the_basis_for_an_independent_date_conflict(self):
        for label, code, other in self.kinds:
            pair = tuple(
                (f"{label} № Р-907 от {day}.07.2041", False) for day in (16, 17)
            )
            for parts in (pair, pair[::-1]):
                with self.subTest(label=label, parts=parts):
                    docs = {
                        "application": document("application", *parts),
                        "report": document("report", pair[0]),
                        other: document(other, pair[1]),
                    }
                    item, _ = comparison(docs, code)
                    self.assertEqual(item["verdict"], "conflict")
                    self.assertCountEqual(
                        [item["source"], *item["evidence"]], ["report:1", f"{other}:1"]
                    )


class ReferenceProvenanceTests(unittest.TestCase):
    def test_native_source_wins_even_with_multiple_report_numbers(self):
        title = "Заявка № ТН-816"
        pair = (("Заявка № ТН-819", False), ("Заявка № TH-819", False))
        for scanned in ("application", "specification", None):
            for parts in (pair, pair[::-1]):
                with self.subTest(scanned=scanned, parts=parts):
                    docs = {
                        role: document(role, (title, role == scanned))
                        for role in ("application", "specification")
                    }
                    docs["report"] = document("report", *parts)
                    item, result = comparison(docs, "application_ref")
                    (finding,) = [
                        f for f in result["findings"] if f["code"] == "application_ref"
                    ]
                    source = (
                        "specification:1"
                        if scanned == "application"
                        else "application:1"
                    )
                    self.assertEqual(item["verdict"], "conflict")
                    self.assertEqual(item["source"], source)
                    self.assertEqual(finding["confidence"], "high")
                    self.assertEqual(
                        finding["sources"], [source, "report:1", "report:2"]
                    )

    def test_covered_number_keeps_every_matching_native_fragment(self):
        for label, code in (("Договор", "contract_ref"), ("Заявка", "application_ref")):
            title = f"{label} № Б-092"
            first, second = (title, False), (title + ".", False)
            for parts in ((first, first), (first, second), (second, first)):
                with self.subTest(label=label, parts=parts):
                    docs = {
                        "application": document("application", *parts),
                        "report": document("report", (title, False)),
                    }
                    item, result = comparison(docs, code)
                    self.assertEqual(item["verdict"], "covered")
                    self.assertEqual(
                        [item["source"], *item["evidence"]],
                        ["application:1", "application:2", "report:1"],
                    )
                    self.assertEqual(result["coverage"]["required"], 2)
                    self.assertEqual(result["coverage"]["reviewed"], 2)


class ReferenceWordingTests(unittest.TestCase):
    def test_unreadable_contract_field_alone_or_among_valid_entries(self):
        valid = ("Договор № Ж-735 от 18.09.2040", False)
        invalid = ("Договор № Ж-735 от 31.09.2040", True)
        for parts in (
            (invalid,),
            (valid, invalid),
            (invalid, valid),
            (invalid, invalid),
        ):
            with self.subTest(parts=parts):
                docs = {
                    "application": document("application", valid),
                    "report": document("report", *parts),
                }
                item, _ = comparison(docs, "contract_ref")
                self.assertEqual(item["verdict"], "manual")
                self.assertEqual(item["source"], "application:1")
                self.assertEqual(
                    item["evidence"], [f"report:{i + 1}" for i in range(len(parts))]
                )
                self.assertIn(
                    "не удалось однозначно прочитать поле «Номер договора»",
                    item["explanation"],
                )
