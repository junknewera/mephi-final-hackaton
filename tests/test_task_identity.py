import unittest

from auditor.agent import SemanticAuditTools
from auditor.documents import Document, Fragment
from auditor.rules import Result, run_rules
from auditor.rules_narrative import check_narrative
from auditor.rules_tasks import check_tasks


def paragraphs(role, *lines):
    return Document(
        role,
        role,
        [Fragment(f"{role}:{i}", role, text) for i, text in enumerate(lines, 1)],
    )


def table(role, layout, header, *rows):
    if layout == "flat":
        return paragraphs(role, *(value for row in (header, *rows) for value in row))
    if layout != "xlsx":
        return paragraphs(role, *(layout.join(row) for row in (header, *rows)))
    fragments = []
    for i, values in enumerate((header, *rows), 1):
        cells = []
        for column, value in enumerate(values):
            address = f"{chr(65 + column)}{i}"
            if value:
                cells.append(Fragment(f"{role}:{address}", address, value))
        fragments.append(
            Fragment(
                f"{role}:{i}", f"Лист, строка {i}", " | ".join(values), cells=cells
            )
        )
    return Document(role, f"{role}.xlsx", fragments)


def audit(*inputs):
    documents = {doc.role: doc for doc in inputs}
    result = Result(documents)
    check_tasks(result, documents)
    check_narrative(result, None, documents)
    return result.comparisons


class TaskIdentityTests(unittest.TestCase):
    def test_numeric_attribute_is_independent_of_the_predicate_position(self):
        for requirement, reported, attribute in (
            ("Настроить генератор", "Генератор настроен", "с частотой 48 кГц"),
            ("Проверить фильтр", "Фильтр проверен", "с шагом 0,7 мм"),
            ("Оцифровать архив", "Архив оцифрован", "с глубиной 16 бит"),
        ):
            with self.subTest(attribute=attribute):
                plan = paragraphs("specification", f"{requirement} {attribute}.")
                fact = paragraphs("report", f"{reported} {attribute}.")
                (item,) = audit(plan, fact)
                self.assertEqual(item["verdict"], "covered")

    def test_changed_or_missing_attribute_is_not_confirmed(self):
        plan = paragraphs("specification", "Настроить генератор с частотой 48 кГц.")
        for attribute in ("с частотой 46 кГц", "с частотой 48 Гц", "с частотой", ""):
            with self.subTest(attribute=attribute):
                report = paragraphs("report", f"Генератор настроен {attribute}.")
                (item,) = audit(plan, report)
                self.assertIn(item["verdict"], ("conflict", "manual"))

    def test_matching_attribute_does_not_override_denial(self):
        plan = paragraphs("specification", "Настроить генератор с частотой 48 кГц.")
        report = paragraphs("report", "Генератор не настроен с частотой 48 кГц.")
        (item,) = audit(plan, report)
        self.assertEqual(item["verdict"], "conflict")

    def test_reordered_objects_bind_to_their_own_rows(self):
        for heading in ("Объект", "Код объекта", "Оборудование"):
            with self.subTest(heading=heading):
                plan = table(
                    "specification",
                    "xlsx",
                    ("Работа", heading, "Часы"),
                    ("Настроить датчик", "С8_01", "3"),
                    ("Настроить датчик", "С8_02", "3"),
                )
                fact = table(
                    "report",
                    "xlsx",
                    ("Часы", heading, "Выполненные работы"),
                    ("3", "С8_02", "Датчик настроен"),
                    ("3", "С8_01", "Датчик настроен"),
                )
                checks = audit(plan, fact)
                self.assertEqual([c["verdict"] for c in checks], ["covered"] * 4)
                self.assertEqual(
                    {
                        (c["source"], c["evidence"][0])
                        for c in checks
                        if c["code"] == "task_hours"
                    },
                    {
                        ("specification:C2", "report:A3"),
                        ("specification:C3", "report:A2"),
                    },
                )

    def test_duplicate_ignores_row_number_and_comment(self):
        for objects in (("Щит север", "Щит север"), ("", "")):
            with self.subTest(objects=objects):
                plan = table(
                    "application",
                    "xlsx",
                    ("№ п/п", "Объект", "Работа", "Примечание"),
                    ("1", objects[0], "Настроить датчик", "утро"),
                    ("2", objects[1], "Настроить датчик", "вечер"),
                )
                (item,) = audit(plan)
                self.assertEqual(
                    (item["code"], item["verdict"]), ("task_duplicate", "conflict")
                )
                self.assertIn("application:C3", item["evidence"])

    def test_distinct_labels_and_multiple_object_fields_without_numeric_id(self):
        for header in (("ID",), ("Объект", "Оборудование"), ("Объект", "Участок")):
            with self.subTest(header=header):
                common = ("Склад",) if len(header) > 1 else ()
                plan = table(
                    "specification",
                    "xlsx",
                    ("Работа", *header),
                    ("Настроить датчик", *common, "Восток"),
                    ("Настроить датчик", *common, "Запад"),
                )
                fact = table(
                    "report",
                    "xlsx",
                    (*header, "Работа"),
                    (*common, "Запад", "Датчик настроен"),
                    (*common, "Восток", "Датчик настроен"),
                )
                checks = audit(plan, fact)
                self.assertEqual([c["verdict"] for c in checks], ["covered", "covered"])
                self.assertIn(
                    "report:" + ("C3" if common else "B3"), checks[0]["evidence"]
                )

    def test_table_and_text_code_agree_without_requiring_identical_headers(self):
        plan = table(
            "specification",
            "xlsx",
            ("Работа", "Объект"),
            ("Настроить датчик", "Б3_004"),
        )
        for fact in (
            table(
                "report",
                "\t",
                ("Код объекта", "Операция"),
                ("Б3_004", "Датчик настроен"),
            ),
            paragraphs(
                "report", "Датчик №Б3_004 настроен.", "Датчик №Б3_04 не настроен."
            ),
        ):
            with self.subTest(name=fact.fragments[0].text):
                (item,) = audit(plan, fact)
                self.assertEqual(item["verdict"], "covered")

    def test_a_single_denial_has_one_finding_with_both_object_cells(self):
        plan = table(
            "specification", "xlsx", ("Работа", "Объект"), ("Настроить датчик", "Ю9")
        )
        fact = table(
            "report", "xlsx", ("Объект", "Работа"), ("Ю9", "Датчик не настроен")
        )
        (item,) = audit(plan, fact)
        self.assertEqual(item["verdict"], "conflict")
        self.assertCountEqual(
            item["evidence"], ["specification:B2", "report:A2", "report:B2"]
        )

    def test_different_objects_do_not_establish_a_pair_by_description_alone(self):
        plan = table(
            "specification", "xlsx", ("Работа", "Объект"), ("Настроить датчик", "Ю9")
        )
        fact = table("report", "xlsx", ("Объект", "Работа"), ("Ю8", "Датчик настроен"))
        self.assertFalse(any(c["verdict"] != "manual" for c in audit(plan, fact)))

    def test_table_does_not_hide_unrelated_prose_in_the_same_fragment(self):
        plan = paragraphs(
            "specification",
            "Работа | Объект\nНастроить датчик | А5_07\nОтполировать линзу.",
        )
        fact = paragraphs(
            "report", "Объект | Работа\nА5_07 | Датчик настроен\nЛинза не отполирована."
        )
        checks = audit(plan, fact)
        self.assertCountEqual([c["verdict"] for c in checks], ["covered", "conflict"])
        self.assertIn(
            "линз", next(c["explanation"] for c in checks if c["verdict"] == "conflict")
        )

    def test_repeated_task_number_still_conflicts_with_different_objects(self):
        report = table(
            "report",
            "xlsx",
            ("Объект", "№ задачи", "Работа"),
            ("Стойка слева", "Т9_1", "Датчик настроен"),
            ("Стойка справа", "Т9_1", "Датчик настроен"),
        )
        self.assertEqual([c["code"] for c in audit(report)], ["task_duplicate"])

    def test_explicit_task_number_is_separate_from_object_and_generic_id(self):
        header = ("ID", "Работа", "№ задачи", "Объект")
        plan = table(
            "specification", "xlsx", header, ("Т7", "Настроить датчик", "52", "Юг")
        )
        for code, place, expected in (
            ("Т7", "Юг", "covered"),
            ("Т9", "Юг", "manual"),
            ("Т7", "Север", "manual"),
        ):
            with self.subTest(code=code, place=place):
                fact = table(
                    "report", "xlsx", header, (code, "Датчик настроен", "52", place)
                )
                (item,) = audit(plan, fact)
                self.assertEqual(item["verdict"], expected)

    def test_unnumbered_rows_and_sheet_boundaries_preserve_the_real_repeat(self):
        header = ("ID", "Работа", "Объект")
        report = table(
            "report",
            "xlsx",
            header,
            ("б/н", "Датчик настроен", "Рама левая"),
            ("б/н", "Датчик настроен", "Рама правая"),
        )
        sheet = table(
            "report", "xlsx", ("Объект", "Работа"), ("Рама правая", "Датчик настроен")
        )
        for row in sheet.fragments:
            row.location = row.location.replace("Лист", "Выезд")
            for part in (row, *row.cells):
                part.id = part.id.replace("report:", "report:2:")
        report.fragments.extend(sheet.fragments)
        (item,) = audit(report)
        self.assertEqual(
            (item["code"], item["verdict"]), ("task_duplicate", "conflict")
        )
        self.assertEqual(item["source"], "report:B3")
        self.assertIn("report:2:B2", item["evidence"])

    def test_table_denial_is_local_to_the_full_code(self):
        for layout in ("xlsx", "\t", " | ", "   ", "flat"):
            for heading in ("ID", "Объект", "Идентификатор объекта"):
                for denied in ("Р4_08", "Р4_09"):
                    with self.subTest(layout=layout, heading=heading, denied=denied):
                        plan = table(
                            "specification",
                            layout,
                            ("Операция", heading),
                            ("Настроить датчик", "Р4_08"),
                        )
                        fact = table(
                            "report",
                            layout,
                            (heading, "Работа"),
                            (denied, "Датчик не настроен"),
                            ("Р4_08", "Датчик настроен"),
                        )
                        checks = audit(plan, fact)
                        verdicts = [c["verdict"] for c in checks]
                        if denied == "Р4_08":
                            self.assertIn("conflict", verdicts)
                            self.assertNotIn("covered", verdicts)
                        else:
                            self.assertEqual(verdicts, ["covered"])

    def test_spaced_id_and_empty_middle_column_do_not_detach_the_code(self):
        for layout in ("xlsx", "\t", " | "):
            with self.subTest(layout=layout):
                header = ("Работа", "Категория", "ID")
                plan = table(
                    "specification", layout, header, ("Настроить датчик", "", "012 Р")
                )
                fact = table(
                    "report",
                    layout,
                    header,
                    ("Датчик настроен", "", "012 Р"),
                    ("Датчик не настроен", "", "12 Р"),
                )
                (item,) = audit(plan, fact)
                self.assertEqual(item["verdict"], "covered")
                self.assertIn("012 Р", item["explanation"])

    def test_known_object_matches_before_an_unqualified_row(self):
        header = ("Работа", "Объект")
        plan = table("specification", "xlsx", header, ("Настроить датчик", "Запад"))
        fact = table(
            "report",
            "xlsx",
            header,
            ("Датчик настроен", ""),
            ("Датчик настроен", "Запад"),
        )
        (item,) = audit(plan, fact)
        self.assertEqual(item["verdict"], "covered")
        self.assertIn("report:A3", item["evidence"])

    def test_denial_in_prose_is_scoped_even_if_the_suffix_is_numeric(self):
        for marker in ("№", "ID ", "с кодом ", ""):
            for first, other in (("Л7_205", "Л7_206"), ("23-А/Д.08", "23-А/Д.8")):
                for denied in (first, other):
                    with self.subTest(marker=marker, first=first, denied=denied):
                        plan = paragraphs(
                            "specification", f"Настроить датчик {marker}{first}."
                        )
                        fact = paragraphs(
                            "report",
                            f"Датчик {marker}{first} настроен.",
                            f"Датчик {marker}{denied} не настроен.",
                        )
                        (item,) = audit(plan, fact)
                        same = denied == first
                        self.assertEqual(
                            item["verdict"], "conflict" if same else "covered"
                        )
                        self.assertEqual(
                            item["evidence"], ["report:2" if same else "report:1"]
                        )

    def test_foreign_denial_alone_does_not_prove_a_conflict_or_completion(self):
        plan = paragraphs("specification", "Настроить датчик №В4_19.")
        fact = paragraphs("report", "Датчик №В4_18 не настроен.")
        self.assertFalse(any(c["verdict"] != "manual" for c in audit(plan, fact)))

    def test_code_can_be_the_only_object_or_have_only_numeric_parts(self):
        for target in ("RX_03", "шкаф 112_03"):
            for denied in (target, target[:-1] + "4"):
                with self.subTest(target=target, denied=denied):
                    plan = paragraphs("specification", f"Проверить {target}.")
                    fact = paragraphs(
                        "report",
                        f"{target.capitalize()} проверен.",
                        f"{denied.capitalize()} не проверен.",
                    )
                    (item,) = audit(plan, fact)
                    self.assertEqual(
                        item["verdict"], "conflict" if denied == target else "covered"
                    )

    def test_marked_codes_keep_all_parts_across_typographic_hyphens(self):
        for expected, confirmed, denied in (
            ("ГС_Л", "ГС_Л", "ГС_Д"),
            ("ГС4\u201007", "ГС4-07", "ГС4\u201008"),
            ("Н9\u201202", "Н9-02", "Н9\u201203"),
        ):
            with self.subTest(expected=expected):
                plan = paragraphs("specification", f"Настроить датчик №{expected}.")
                report = paragraphs(
                    "report",
                    f"Датчик №{confirmed} настроен.",
                    f"Датчик №{denied} не настроен.",
                )
                (item,) = audit(plan, report)
                self.assertEqual(item["verdict"], "covered")
                self.assertEqual(item["evidence"], ["report:1"])

    def test_changed_number_in_a_positive_claim_is_still_a_mismatch(self):
        plan = paragraphs("specification", "Настроить датчик №В4_19.")
        fact = paragraphs("report", "Датчик №В4_18 настроен.")
        (item,) = audit(plan, fact)
        self.assertEqual(item["verdict"], "conflict")

    def test_numbered_continuation_does_not_override_another_object(self):
        plan = paragraphs("specification", "Задача №Ю2_6. Настроить датчик №В4_19.")
        for code in ("В4_19", "В4_18"):
            with self.subTest(code=code):
                fact = paragraphs(
                    "report",
                    "Задача №Ю2_6. Датчик №В4_19 настроен.",
                    f"Датчик №{code} не настроен.",
                )
                (item,) = audit(plan, fact)
                self.assertEqual(
                    item["verdict"], "conflict" if code == "В4_19" else "covered"
                )

    def test_without_identifiers_works_and_denials_still_match(self):
        plan = table(
            "specification", "xlsx", ("Работа", "Примечание"), ("Настроить датчик", "")
        )
        for label, expected in (
            ("Датчик настроен", "covered"),
            ("Датчик не настроен", "conflict"),
        ):
            with self.subTest(label=label):
                (item,) = audit(plan, paragraphs("report", label + "."))
                self.assertEqual(item["verdict"], expected)


class RuleDisputeTests(unittest.TestCase):
    def tools(self, *inputs):
        documents = {doc.role: doc for doc in inputs}
        tools = SemanticAuditTools(documents, run_rules(documents))
        tools.read.update(tools.refs)
        return tools

    def test_extra_row_keeps_search_scope_without_disputing_matching_tasks(self):
        plan = table(
            "specification",
            "xlsx",
            ("ID", "Операция"),
            ("Ф8_061", "Проверить вентиль"),
            ("Ф8_062", "Настроить датчик"),
        )
        report = table(
            "report",
            "xlsx",
            ("Работа", "ID"),
            ("Датчик настроен", "Ф8_062"),
            ("Вентиль проверен", "Ф8_063"),
            ("Вентиль проверен", "Ф8_061"),
        )
        tools = self.tools(plan, report)
        for source, evidence in (
            ("specification:2", "report:4"),
            ("specification:3", "report:2"),
        ):
            tools.record_comparison(
                {"source": source, "verdict": "covered", "evidence": [evidence]}
            )
            self.assertEqual(tools.decisions[source]["verdict"], "covered")
        self.assertTrue(tools.disputed("specification:2", ["report:3"]))
        result = tools.result({})
        (extra,) = [item for item in result["findings"] if item["code"] == "task_extra"]
        self.assertEqual(extra["type"], "conflict")
        self.assertEqual(
            extra["sources"], ["report:A3", "specification:B2", "specification:B3"]
        )
        (comparison,) = [
            item for item in result["comparisons"] if item.get("code") == "task_extra"
        ]
        self.assertEqual(comparison["source"], "report:A3")
        self.assertEqual(comparison["evidence"], extra["sources"][1:])

    def test_extra_in_prose_precedes_the_requested_work(self):
        tools = self.tools(
            paragraphs("application", "Проверить запорный клапан."),
            paragraphs(
                "report",
                "Дополнительно установлен радиатор.",
                "Запорный клапан проверен.",
            ),
        )
        (extra,) = [f for f in tools.baseline["findings"] if f["code"] == "task_extra"]
        self.assertEqual(extra["sources"], ["report:1", "application:1"])
        self.assertFalse(tools.disputed("application:1", ["report:2"]))

    def test_extra_does_not_clear_a_real_denial_or_missing_task(self):
        plan = paragraphs(
            "specification",
            "Задача № 349. Проверить вентиль.",
            "Задача № 587. Настроить датчик.",
        )
        for status, code in (
            ((), "task_missing"),
            (("Задача № 587. Датчик не настроен.",), "task_scope"),
        ):
            with self.subTest(code=code):
                report = paragraphs(
                    "report",
                    "Задача № 550. Двигатель установлен.",
                    "Задача № 349. Вентиль проверен.",
                    *status,
                )
                tools = self.tools(plan, report)
                hard = {
                    f["code"]
                    for f in tools.baseline["findings"]
                    if f["type"] != "manual"
                }
                self.assertEqual(hard, {"task_extra", code})
                self.assertEqual(tools.rule_disputes, {"specification:2"})

    def test_both_duplicate_rows_remain_disputed(self):
        plan = table(
            "application",
            "xlsx",
            ("№ задачи", "Работа"),
            ("Л-571", "Проверить привод"),
            ("Л-571", "Проверить привод"),
            ("Л-572", "Собрать стеллаж"),
        )
        report = table(
            "report",
            "xlsx",
            ("Работа", "ID"),
            ("Стеллаж собран", "Л-572"),
            ("Привод проверен", "Л-571"),
            ("Двигатель установлен", "Л-573"),
        )
        tools = self.tools(plan, report)
        self.assertEqual(tools.rule_disputes, {"application:2", "application:3"})
