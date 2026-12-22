import unittest

from auditor.documents import Document, Fragment
from auditor.rules import run_rules
from auditor.rules_fields import contract_reference


def document(role, *parts):
    return Document(
        role,
        role,
        [Fragment(f"{role}:{i}", "", part) for i, part in enumerate(parts, 1)],
    )


def compare(original, reported):
    docs = {
        "application": document("application", "Заявка № 412", original),
        "report": document("report", "Сведения о работах", reported),
    }
    (item,) = [r for r in run_rules(docs)["comparisons"] if r["code"] == "contract_ref"]
    return item


class ContractReferenceTests(unittest.TestCase):
    def test_explicit_sign_protects_the_entire_identifier(self):
        for prefix in ("N", "No", "NO", "No.", "N.", "NONo"):
            for suffix in ("TERRA", "0041", "Q-002/Б"):
                number = prefix + suffix
                with self.subTest(number=number):
                    field = contract_reference(
                        document("report", f"Договор № {number}.")
                    )
                    self.assertEqual(field.value, number.casefold())
                    for left, right in ((number, suffix), (suffix, number)):
                        item = compare(f"Договор № {left}", f"К договору № {right}.")
                        self.assertEqual(item["verdict"], "conflict")
                        self.assertEqual(item["source"], "application:2")
                        self.assertEqual(item["evidence"], ["report:2"])
                        self.assertIn(number.upper(), item["explanation"])

    def test_number_marker_is_recognized_once_across_forms(self):
        for mark in ("№", "No", "No.", "N", "N.", "N°", "Nº", "#"):
            for label in ("Договор", "Договор:", "Номер договора =", "По договору"):
                with self.subTest(mark=mark, label=label):
                    line = f"{label} {mark} NoR-0009/Ж от 07.11.2032."
                    field = contract_reference(document("report", line))
                    self.assertEqual(field.value, "nor-0009/ж")
                    item = compare("Договор № NOR-0009/Ж", line)
                    self.assertEqual(item["verdict"], "covered")

    def test_label_without_sign_preserves_joined_letters(self):
        for label in ("Номер договора:", "Договор:", "Договор номер"):
            for number in ("North", "N003", "No003", "NO-04", "Noir/005"):
                with self.subTest(label=label, number=number):
                    field = contract_reference(document("report", f"{label} {number}"))
                    self.assertEqual(field.value, number.casefold())

    def test_compact_signs_and_leading_zeroes(self):
        for mark in ("№", "No.", "No", "N°", "Nº"):
            with self.subTest(mark=mark):
                number = f"Договор {mark}00097"
                self.assertEqual(
                    compare("Договор № 00097", number)["verdict"], "covered"
                )
                self.assertEqual(compare("Договор № 97", number)["verdict"], "conflict")

    def test_wraps_keep_the_sign_date_and_adjacent_request_separate(self):
        for text in (
            "Заявка № 37 к договору No. NORI-0002/Е от 07.11.2032.",
            "По договору № NORI-0002/Е от 7 ноября 2032 и заявке № 37.",
            "Номер договора: № NORI-0002/Е от 2032-11-07, заявка № 37.",
        ):
            for i, char in enumerate(text):
                if char not in " -/":
                    continue
                wrapped = text[:i] + char.rstrip() + "\n" + text[i + 1 :]
                with self.subTest(wrapped=wrapped):
                    field = contract_reference(document("report", wrapped))
                    self.assertEqual(field.value, "nori-0002/е")
        for mark in ("№", "No."):
            with self.subTest(mark=mark):
                field = contract_reference(document("report", f"Договор {mark}\nNOVA"))
                self.assertEqual(field.value, "nova")

    def test_colliding_suffixes_remain_ambiguous_inside_one_document(self):
        for first, second in (("NOR-004", "R-004"), ("R-004", "NOR-004")):
            for sep in (", ", "\n", " и "):
                with self.subTest(first=first, sep=sep):
                    report = f"Договор № {first}{sep}договор № {second}."
                    self.assertEqual(
                        compare("Договор № R-004", report)["verdict"], "manual"
                    )

    def test_short_ids_before_a_request_and_wrapped_contract_fields(self):
        for number in ("N", "NO", "NORWAY"):
            for label in ("Договор №", "Номер договора:"):
                for separator in (" и ", "\n"):
                    report = f"{label}\n{number}{separator}заявка № 070"
                    with self.subTest(report=report):
                        field = contract_reference(document("report", report))
                        self.assertEqual(field.value, number.casefold())
        for label in ("Договор №", "Номер договора:", "Договор:"):
            for prefix, verdict in (("NO", "covered"), ("", "manual")):
                report = f"Договор № NOX-007\n{label}\n{prefix}X-\n007"
                with self.subTest(report=report):
                    self.assertEqual(
                        compare("Договор № NOX-007", report)["verdict"], verdict
                    )

    def test_explicit_second_field_is_not_an_explanatory_sentence(self):
        for label in ("номер договора:", "договор:", "к договору No."):
            for other, expected in (("NOJ-0081", "covered"), ("J-0081", "manual")):
                report = f"Договор № NOJ-0081, {label} {other}."
                with self.subTest(report=report):
                    self.assertEqual(
                        compare("Договор № NOJ-0081", report)["verdict"], expected
                    )

    def test_sentence_after_a_short_id_does_not_extend_the_id(self):
        for identifier in ("N", "NO", "V/N", "K-011.No"):
            for following in ("Сведения уточнены.", "19.04.2033 оформлен акт."):
                with self.subTest(identifier=identifier, following=following):
                    line = f"Договор № {identifier}. {following}"
                    self.assertEqual(
                        contract_reference(document("report", line)).value,
                        identifier.casefold(),
                    )

    def test_invalid_date_or_missing_number_cannot_confirm_a_contract(self):
        for line in (
            "Договор № NOR-04 от 29.02.2031",
            "Договор No.\nNOR-04 от 36.12.2031",
            "Договор №\nЗаявка № NOR-04",
            "Договор № NOR-04 или R-04.",
        ):
            with self.subTest(line=line):
                item = compare("Договор № NOR-04", line)
                self.assertEqual(item["verdict"], "manual")
