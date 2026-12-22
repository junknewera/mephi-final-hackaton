import unittest
from unittest.mock import Mock

from auditor.agent import run_audit
from auditor.qwen_checklist import numeric_conflict
from auditor.qwen_claims import parse
from auditor.qwen_quantities import measures, unit_scale
from tests.test_qwen_checklist import answer, reply, unanimous
from tests.test_qwen_cycle import classification, item, message, proof_reply, semantic
from tests.test_qwen_tables import documents, tools


def table_decision(required, actual):
    docs = documents(required, actual)
    model = Mock(
        model="local",
        max_steps=8,
        side_effect=[
            classification("", "Проверка"),
            classification(""),
            message(item(2, 2)),
            proof_reply("supported", 2),
            reply({"questions": ["Привод проверен?"]}),
            reply({"q1": answer("r2")}),
        ],
    )
    result = run_audit(docs, model, lambda _: None, strategy="checklist")
    return semantic(result)[-1]


class UnitCaseTests(unittest.TestCase):
    def test_scale_in_both_directions_before_casefold(self):
        for mega, milli, base in (
            ("МГц", "мГц", "Hz"), ("MHz", "mHz", "Гц"),
            ("МДж", "мДж", "J"), ("MJ", "mJ", "Дж"),
            ("МН", "мН", "N"), ("MN", "mN", "Н"),
            ("МОм", "мОм", "Ω"), ("MΩ", "mΩ", "Ом"),
            ("МФ", "мФ", "F"), ("MH", "mH", "Гн"),
        ):
            with self.subTest(mega=mega):
                self.assertEqual(mega.casefold(), milli.casefold())
                (large,) = measures("37" + mega)
                (small,) = measures("37 " + milli)
                self.assertTrue(large.symbol and small.symbol)
                self.assertTrue(large.same_slot(small))
                self.assertFalse(large.accepts(small))
                self.assertFalse(small.accepts(large))
                self.assertTrue(large.accepts(next(measures("37000000 " + base))))
                self.assertTrue(small.accepts(next(measures("0,037" + base))))

    def test_positive_checklist_reply_cannot_override_the_source_unit(self):
        for required, actual, verdict in (
            ("43 МГц", "43 мГц", "manual"),
            ("43 mHz", "43 MHz", "manual"),
            ("43 МГц", "43000 kHz", "covered"),
            ("43mHz", "0,043 Гц", "covered"),
            ("43 МГц", "43 МГц", "covered"),
        ):
            with self.subTest(required=required, actual=actual):
                need = f"Проверить генератор при частоте {required}."
                report = f"Генератор проверен при частоте {actual}."
                self.assertEqual(
                    numeric_conflict(parse(need, False), [parse(report, True)]),
                    verdict == "manual",
                )
                result, _ = unanimous(need, [report], "Генератор проверен?")
                (row,) = semantic(result)
                self.assertEqual(row["verdict"], verdict)
                self.assertEqual(row["source"], "specification:1")
                self.assertEqual(row["evidence"], ["report:1"])
                self.assertEqual(row["evidence_quotes"], [report])

    def test_xlsx_preserves_the_original_unit_and_row_links(self):
        for required, actual, verdict in (
            ({"Частота": "31 МГц"}, {"Частота": "31 мГц"}, "manual"),
            ({"Частота (mHz)": "31"}, {"Частота, MHz": "31"}, "manual"),
            ({"Частота MHz": "31"}, {"Частота mHz": "31"}, "manual"),
            ({"Частота [МГц]": "31"}, {"Частота [мГц]": "31"}, "manual"),
            ({"МГц": "31"}, {"мГц": "31"}, "manual"),
            ({"Сопротивление": "2 МОм"}, {"Сопротивление": "2 мОм"}, "manual"),
            ({"Энергия, МДж": "31"}, {"Энергия": "31000000 J"}, "covered"),
            ({"Частота": "31 MHz"}, {"Частота (кГц)": "31000"}, "covered"),
            ({"Частота MHz": "31"}, {"Частота [кГц]": "31000"}, "covered"),
            ({"Количество": "31", "Ед.": "mN"}, {"Кол-во": "0,031 Н"}, "covered"),
            ({"Количество": "31", "Ед.": "mN"}, {"Кол-во": "31 MN"}, "manual"),
        ):
            with self.subTest(required=required, actual=actual):
                row = table_decision(required, actual)
                self.assertEqual(row["verdict"], verdict)
                self.assertEqual(row["source"], "specification:2")
                self.assertEqual(row["evidence"], ["report:2"])
                self.assertIn(next(iter(actual.values())), row["evidence_quote"])

    def test_unknown_or_mixed_alphabet_scales_are_not_verified(self):
        for unit in ("мгц", "mhz", "МHz", "mГц", "МРт", "mZq"):
            with self.subTest(unit=unit):
                with self.assertRaises(ValueError):
                    unit_scale(unit)
                (reading,) = measures(f"46 {unit}")
                self.assertFalse(reading.accepts(reading))
                for fields in ({"Параметр": f"46 {unit}"}, {f"Параметр ({unit})": "46"}):
                    audit = tools(documents(fields, fields))
                    self.assertTrue(audit.disputed("specification:2", ["report:2"]))

    def test_embedded_readings_never_match_only_by_casefold(self):
        for left, right in (
            ("до 19 МВт", "до 19 мВт"),
            ("порог 17 MHz", "порог 17 mHz"),
            ("23 МРт", "23 мРт"),
        ):
            with self.subTest(left=left):
                audit = tools(documents({"Показатель": left}, {"Показатель": right}))
                self.assertTrue(audit.disputed("specification:2", ["report:2"]))

    def test_unlisted_suffixes_do_not_gain_equivalence_from_casefold(self):
        for left, right in (
            ("Mvar", "mvar"), ("мдл", "Мдл"), ("MVA", "mVA"), ("мРт", "МРт"),
            ("Мбит/с", "мбит/с"),
        ):
            with self.subTest(left=left):
                need = f"Испытать станцию при нагрузке 62 {left}."
                report = f"Станция испытана при нагрузке 62 {right}."
                result, _ = unanimous(need, [report], "Станция испытана?")
                (row,) = semantic(result)
                self.assertEqual(row["verdict"], "manual")
                self.assertEqual(row["evidence"], ["report:1"])
            for label, value in (
                ("Нагрузка", "62{}"), ("Предел", "до 62 {}"), ("Нагрузка, {}", "62"),
                ("Нагрузка {}", "62"), ("Нагрузка [{}]", "62"),
            ):
                with self.subTest(left=left, label=label, value=value):
                    source = {label.format(left): value.format(left)}
                    fact = {label.format(right): value.format(right)}
                    audit = tools(documents(source, fact))
                    self.assertTrue(audit.disputed("specification:2", ["report:2"]))

    def test_existing_identifiers_dates_counts_and_prices(self):
        for text, value in (("Шифр 073МГц", "073МГц"), ("Блок МГц-019", "МГц-019")):
            (code,) = measures(text)
            self.assertTrue(code.role.startswith("id:"))
            self.assertEqual(code.value, value)
        (day,) = measures("18 мая 2034")
        self.assertEqual(day.target, "date")
        (count,) = measures("Получено 28 мешков")
        self.assertFalse(count.symbol)
        required = {"Сумма, руб.": "8 650,37", "№ задачи": "MH-008"}
        for code, disputed in (("mh-008", False), ("mh-8", True)):
            actual = {"ID": code, "Сумма": "8650.37"}
            self.assertEqual(tools(documents(required, actual)).disputed("specification:2", ["report:2"]), disputed)

    def test_free_fields_still_fold_ordinary_words_and_case_insensitive_units(self):
        for value in (
            "15 МАРТА", "ОТ 17 КГ", "ДО 37 МИН", "БЮДЖЕТ 29 МЛН РУБЛЕЙ",
            "№ 062МВт", "Шифр 073МГц",
        ):
            with self.subTest(value=value):
                docs = documents({"Примечание": value}, {"Примечание": value.casefold()})
                self.assertFalse(tools(docs).disputed("specification:2", ["report:2"]))
