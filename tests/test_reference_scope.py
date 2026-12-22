import unittest

from auditor.documents import Document, Fragment
from auditor.rules import Result
from auditor.rules_budget import Budget, Entry
from auditor.rules_core import Field
from auditor.rules_narrative import actions_of, check_narrative, extract
from auditor.rules_tasks import check_tasks, different_identity
from auditor.rules_tasks_extract import Work, read_works


def document(role, *lines):
    parts = [Fragment(f"{role}:{n}", role, line) for n, line in enumerate(lines, 1)]
    return Document(role, role, parts)


def compare(request, *reports):
    documents = {
        "specification": document("specification", request),
        "report": document("report", *reports),
    }
    result = Result(documents)
    check_tasks(result, documents)
    check_narrative(result, None, documents)
    return [
        (item["verdict"], item["evidence"])
        for item in result.comparisons
        if item["code"] == "task_scope"
    ]


class ReferenceScopeTests(unittest.TestCase):
    def test_document_and_equipment_numbers_are_not_comparable(self):
        for before, after in (
            ("по договору № df-83", "по заявке № ф7"),
            ("по заявке № р-51", "микроскоп ж4_8"),
            ("по договору № 8-л", "микроскоп № ф4"),
            ("по договору # az/9", "телескоп # 8-к"),
            ("по задаче # 8-к", "телескоп # 8-к/1"),
        ):
            with self.subTest(before=before, after=after):
                left = Work(before, (), "prose")
                right = Work(after, (), "prose")
                self.assertFalse(different_identity(left, right))
                self.assertFalse(different_identity(right, left))

    def test_document_context_does_not_hide_denial(self):
        self.assertIn(
            ("conflict", ["report:1"]),
            compare(
                "По договору № СР-81 проверить витрину.",
                "Витрина Т9 не проверена.",
            ),
        )
        self.assertEqual(
            compare("По договору № СР-81 проверить витрину.", "Витрина Т9 проверена."),
            [("manual", ["report:1"])],
        )

    def test_application_reference_survives_description_cleanup(self):
        request = "Проверить привод № Г7_03 по заявке № М-89."
        good = "Привод № Г7_03 по заявке № М-89 проверен."
        foreign = "Привод № Г7_03 по заявке № М-90 не проверен."
        self.assertEqual(compare(request, foreign), [])
        self.assertEqual(compare(request, foreign, good), [("covered", ["report:2"])])

    def test_leading_reference_does_not_turn_a_predicate_into_a_header(self):
        plan = "По заявке № П-58 проверить постамент A4."
        good = "По заявке № П-58 постамент A4 проверен."
        denial = "По заявке № П-58 постамент A4 не проверен."
        self.assertEqual(compare(plan, good), [("covered", ["report:1"])])
        self.assertEqual(compare(plan, denial), [("conflict", ["report:1"])])
        for line in (
            "По заявке № П-58",
            "По заявке № П-58 проверка постамента A4.",
            "По заявке № П-58 стоимость проверки постамента A4.",
        ):
            with self.subTest(line=line):
                parsed = read_works(document("specification", line))
                self.assertEqual(parsed.works, [])
                self.assertEqual(
                    [field.value for field in parsed.applications], ["п-58"]
                )

    def test_reference_position_does_not_change_the_object(self):
        for request in (
            "По договору № АБ/81 проверить шлюз.",
            "Проверить шлюз по договору № АБ/81.",
            "Проверить шлюз по договору # АБ/81.",
        ):
            for denial in (
                "Шлюз Т9 не проверен.",
                "Шлюз по заявке № В-93 не проверен.",
                "По заявке № В-93 шлюз не проверен.",
                "По заявке № В-93 не проверен шлюз.",
            ):
                with self.subTest(request=request, denial=denial):
                    self.assertEqual(
                        compare(request, denial), [("conflict", ["report:1"])]
                    )
            with self.subTest(request=request):
                self.assertEqual(
                    compare(request, "Шлюз по заявке № В-93 проверен."),
                    [("manual", ["report:1"])],
                )

    def test_reordered_table_keeps_code_separate_from_contract(self):
        request = (
            "Код объекта | Работа\nУ7/1.05 | Проверить турникет по договору № Г-66"
        )
        header = "Работа | Код объекта\n"
        denial = "Турникет по договору № Г-66 не проверен | "
        good = "Турникет по договору № Г-66 проверен | У7/1.05"
        self.assertEqual(
            compare(request, header + denial + "У7/1.06\n" + good),
            [("covered", ["report:1"])],
        )
        self.assertEqual(
            compare(request, header + denial + "У7/1.05"), [("conflict", ["report:1"])]
        )

    def test_both_object_and_document_can_distinguish_nearby_operations(self):
        request = "Проверить привод № Г7_03 по договору № М-89."
        good = "Привод № Г7_03 по договору № М-89 проверен."
        for foreign in (
            "Привод № Г7_04 по договору № М-89 не проверен.",
            "Привод № Г7_03 по договору № М-90 не проверен.",
            "Привод № М-89 по договору № Г7_03 не проверен.",
        ):
            with self.subTest(foreign=foreign):
                self.assertEqual(
                    compare(request, foreign, good), [("covered", ["report:2"])]
                )
        denial = "Привод № Г7_03 по договору № М-89 не проверен."
        self.assertEqual(compare(request, denial), [("conflict", ["report:1"])])

    def test_distinct_qualifications_are_not_equivalent(self):
        request = "Проверить привод № Г7 с профилем H98."
        changed = "Привод № Г7 с профилем R71"
        self.assertNotIn(
            ("conflict", ["report:1"]), compare(request, changed + " не проверен.")
        )
        self.assertEqual(
            compare(request, changed + " проверен."), [("manual", ["report:1"])]
        )

    def test_reference_cannot_consume_an_equal_object_number(self):
        request = "По договору № Л-64 проверить отсек Л-64."
        foreign = "Отсек Л-65 не проверен."
        self.assertEqual(compare(request, foreign), [])
        self.assertIn(
            ("conflict", ["report:1"]), compare(request, "Отсек Л-64 не проверен.")
        )

    def test_shared_term_can_suggest_a_budget_pair_but_cannot_prove_it(self):
        name = "Сборка элементов Z35"
        row = Fragment("budget:1", "budget", name)
        item = Entry(name, Field(), Field(), Field(), None, row)
        budget = Budget([item], Field(), [])
        for report, expected in (
            ("Конструкции Z35 собраны.", ["manual"]),
            ("Конструкции Z35 не собраны.", ["manual"]),
            ("Конструкции Z36 собраны.", []),
            ("Конструкции Z35 очищены.", []),
            ("Конструкции по договору № Z35 собраны.", []),
            ("Конструкции № Z35 собраны.", []),
            ("Конструкции собраны на площадке Z35.", []),
        ):
            with self.subTest(report=report):
                docs = {"report": document("report", report)}
                result = Result(docs)
                check_narrative(result, budget, docs)
                self.assertEqual(
                    [item["verdict"] for item in result.comparisons], expected
                )

    def test_full_bare_codes_still_separate_nearby_objects(self):
        for denial, expected in (("GX_067", "conflict"), ("GX_068", "covered")):
            with self.subTest(denial=denial):
                checks = compare(
                    "Проверить маяк GX_067.",
                    "Маяк GX_067 проверен.",
                    f"Маяк {denial} не проверен.",
                )
                self.assertEqual([status for status, _ in checks], [expected])

    def test_change_in_marked_reference_is_still_checked(self):
        self.assertIn(
            ("conflict", ["report:1"]),
            compare("Проверить договор № АГ9.", "Договор № АГ8 проверен."),
        )


class NumeralTests(unittest.TestCase):
    def test_cardinal_forms_do_not_split_the_action(self):
        for phrase in (
            "семнадцать макетов",
            "девять корзин",
            "двести этикеток",
            "на тридцати участках",
            "в шестидесяти точках",
            "в шести отсеках",
        ):
            with self.subTest(phrase=phrase):
                actions = actions_of(f"проверить {phrase}", "specification")
                self.assertEqual([match[0] for match in actions], ["проверить"])

    def test_real_infinitives_are_preserved(self):
        text = "перенести девятнадцать ящиков и пересчитать содержимое"
        self.assertEqual(
            [m[0] for m in actions_of(text, "application")],
            ["перенести", "пересчитать"],
        )

    def test_quantity_does_not_create_an_uncertain_second_action(self):
        plan = "Проверить освещение на тридцати участках."
        (item,) = extract(document("specification", plan))
        self.assertFalse(item.uncertain)
        self.assertIn("тридцати", item.text)
        self.assertEqual(
            compare(plan, "Освещение проверено на тридцати участках."),
            [("covered", ["report:1"])],
        )
        self.assertIn(
            ("manual", ["report:1"]),
            compare(plan, "Освещение проверено на двадцати участках."),
        )

    def test_changed_quantity_does_not_become_a_confirmation(self):
        plan = "Собрать семнадцать макетов."
        self.assertEqual(
            compare(plan, "Семнадцать макетов собраны."), [("covered", ["report:1"])]
        )
        self.assertEqual(
            compare(plan, "Пятнадцать макетов собраны."), [("manual", ["report:1"])]
        )
        self.assertEqual(compare(plan, "Макеты собраны."), [("manual", ["report:1"])])
        self.assertNotIn(
            "covered",
            [
                status
                for status, _ in compare(
                    plan, "Макеты собраны.", "Собрали восемнадцать макетов."
                )
            ],
        )

    def test_numbered_work_also_requires_count_evidence(self):
        plan = "Задача № 17. Собрать семнадцать макетов."
        for report in ("Макеты собраны.", "Собраны шестнадцать макетов."):
            with self.subTest(report=report):
                self.assertEqual(
                    compare(plan, "Задача № 17. " + report), [("manual", ["report:1"])]
                )

    def test_denial_of_a_counted_operation_is_retained(self):
        checks = compare("Осмотреть двадцать оград.", "Двадцать оград не осмотрены.")
        self.assertEqual(checks, [("conflict", ["report:1"])])
