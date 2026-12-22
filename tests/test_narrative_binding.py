import unittest

from auditor.documents import Document, Fragment
from auditor.rules import run_rules
from auditor.rules_narrative import extract
from auditor.rules_tasks_extract import completion_issue
from tests.test_text_consistency import audit, checks


class TableMeasureTests(unittest.TestCase):
    def compare(self, requested, reported, expected, *, denial=False):
        def sheet(role, parameters, description):
            rows = []
            columns = [("№ задачи", "Я-087/2"), ("Операция", description), *parameters]
            for i, entries in enumerate(zip(*columns, strict=True), 1):
                cells = [
                    Fragment(f"{role}:{chr(65 + j)}{i}", "лист", text)
                    for j, text in enumerate(entries)
                ]
                rows.append(
                    Fragment(f"{role}:{i}", f"лист, строка {i}", "", cells=cells)
                )
            return Document(role, role, rows)

        result = run_rules(
            {
                "specification": sheet(
                    "specification", requested, "Настроить приёмник"
                ),
                "report": sheet(
                    "report",
                    reported,
                    "Приёмник не настроен" if denial else "Приёмник настроен",
                ),
            }
        )
        scope = [item for item in result["comparisons"] if item["code"] == "task_scope"]
        self.assertEqual([item["verdict"] for item in scope], [expected])
        item = scope[0]
        return {item["source"], *item["evidence"]}, item["explanation"]

    def test_scale_in_the_header_or_the_cell_remains_bound_to_its_title(self):
        for first, last in (
            (("Порог", "36 мВ"), ("Порог", "36 МВ")),
            (("Порог, мВ", "36"), ("Порог (МВ)", "36")),
            (("Порог [мВ]", "36"), ("Порог", "38 мВ")),
        ):
            with self.subTest(first=first, last=last):
                refs, message = self.compare([first], [last], "manual")
                for role in ("specification", "report"):
                    self.assertTrue({role + ":B2", role + ":C1", role + ":C2"} <= refs)
                for part in first + last:
                    self.assertIn(part, message)
        self.compare([("Интервал", "12 мс")], [], "manual")
        incomplete, _ = self.compare(
            [("Интервал", "12 мс")], [("Интервал", "12")], "manual"
        )
        self.assertIn("report:C2", incomplete)
        self.compare(
            [("Порог", "36 мВ")], [("Порог", "36 МВ")], "conflict", denial=True
        )

    def test_columns_move_and_units_convert_without_exchanging_roles(self):
        source = [("Вход, мВ", "1900"), ("Выход", "3,2 В")]
        target = [("Выход [мВ]", "3200"), ("Вход", "1,9 В")]
        refs, message = self.compare(source, target, "covered")
        for header, value in source + target:
            self.assertIn(header, message)
            self.assertIn(value, message)
        self.assertTrue(
            {"specification:C2", "specification:D2", "report:C2", "report:D2"} <= refs
        )
        self.compare(source, [("Вход", "3,2 В"), ("Выход", "1,9 В")], "manual")
        self.compare(source, [("Вход", "1,9 В"), ("Запас", "3,2 В")], "manual")
        self.compare([("Зазор (мм)", "48 мм")], [("Зазор, см", "4,8 см")], "covered")
        self.compare([("Зазор (мм)", "48 мм")], [("Зазор, см", "48 мм")], "manual")

    def test_independent_fields_are_not_measurements(self):
        first = [
            ("Ставка", "480"),
            ("Часы", "4"),
            ("Дата выполнения", "12.06.2032"),
            ("Код партии", "42МВ"),
        ]
        last = [
            ("Ставка", "580"),
            ("Часы", "6"),
            ("Дата выполнения", "13.06.2032"),
            ("Код партии", "42мВ"),
        ]
        refs, _ = self.compare(
            [("Размах", "54 мВ"), *first], [("Размах", "54 МВ"), *last], "manual"
        )
        self.assertEqual(
            refs,
            {
                role + ":" + cell
                for role in ("specification", "report")
                for cell in ("B2", "C1", "C2")
            },
        )


class IndirectEvidenceTests(unittest.TestCase):
    def test_a_repeated_predicate_with_a_modifier_is_not_a_second_result(self):
        result = audit(
            "Осмотреть макет и сфотографировать макет.",
            ["Макет осмотрен.", "Осмотрен фотографический макет."],
        )
        self.assertEqual(len(checks(result, "task_missing")), 1)

    def test_an_ordinal_or_a_longer_list_keeps_the_unassigned_result(self):
        other = "Прикрепили вывеску."
        for request in (
            ["Позиция 3. Измерить каркас.", "Позиция 4. Закрепить табличку."],
            "Измерить каркас, проверить розетку и закрепить табличку.",
        ):
            result = audit(request, ["Каркас измерен.", other, "Розетка проверена."])
            self.assertFalse(checks(result, "task_missing"))
            self.assertIn(
                (
                    "manual",
                    "specification:2"
                    if isinstance(request, list)
                    else "specification:1",
                    "report:2",
                ),
                checks(result),
            )
            self.assertIn(other[:-1], result.findings[0]["explanation"])
            absent = audit(request, ["Каркас измерен.", "Розетка проверена."])
            self.assertEqual(len(checks(absent, "task_missing")), 1)

    def test_independent_result_with_a_related_action_or_derived_word(self):
        for request, found, other in (
            (
                "Измерить каркас и закрепить табличку.",
                "Каркас измерен.",
                "Прикрепили вывеску.",
            ),
            (
                "Осмотреть макет и сфотографировать макет.",
                "Макет осмотрен.",
                "С макета снято фотографическое изображение.",
            ),
        ):
            for rows in ([found, other], [other, found]):
                with self.subTest(rows=rows):
                    result = audit(request, rows)
                    self.assertFalse(checks(result, "task_missing"))
                    self.assertEqual(
                        checks(result),
                        [
                            (
                                "manual",
                                "specification:1",
                                f"report:{rows.index(other) + 1}",
                            )
                        ],
                    )
                    self.assertIn(other[:-1], result.findings[0]["explanation"])
            for extra in (
                "",
                found,
                "Поручень демонтирован.",
                "Дополнительно прикрепили вывеску.",
            ):
                with self.subTest(request=request, extra=extra):
                    result = audit(request, [found, extra] if extra else [found])
                    self.assertEqual(
                        [c[0] for c in checks(result, "task_missing")], ["missing"]
                    )


class ComparisonClauseTests(unittest.TestCase):
    def test_a_reference_is_not_a_separate_operation(self):
        request = "Изготовить стеллаж, как в описании проекта."
        result = audit(request, "Стеллаж изготовлен.")
        self.assertFalse(checks(result, "task_missing"))
        self.assertEqual(checks(result), [("manual", "specification:1", "report:1")])
        self.assertIn("как в описании проекта", result.findings[0]["explanation"])
        for request in (
            "Изготовить стеллаж, как в описании проекта, и проверить опоры.",
            "Изготовить стеллаж и проверить опоры.",
        ):
            missing = audit(request, "Стеллаж изготовлен.")
            self.assertEqual(
                [c[0] for c in checks(missing, "task_missing")], ["missing"]
            )
            self.assertIn(
                "проверить опоры",
                next(
                    f["explanation"]
                    for f in missing.findings
                    if f["code"] == "task_missing"
                ),
            )
            complete = audit(
                request, "Стеллаж изготовлен, как в описании проекта. Опоры проверены."
            )
            self.assertFalse(checks(complete, "task_missing"))


class LocalComparison(unittest.TestCase):
    def compare(self, task, report, expected):
        for prefix in ("", "Задание № Ф-063/2. "):
            with self.subTest(prefix=prefix, report=report):
                result = audit(prefix + task, prefix + report)
                self.assertEqual(
                    checks(result), [(expected, "specification:1", "report:1")]
                )
                self.assertFalse(checks(result, "task_missing"))


class LocalCompletionTests(LocalComparison):
    def test_percent_of_work_with_date_and_percent_as_a_property(self):
        for claim in (
            "прозрачность выдержана на 64%",
            "яркость увеличена на 41 %",
            "содержание соли определено на уровне 27 %",
        ):
            with self.subTest(claim=claim):
                self.assertIsNone(completion_issue(claim))
        for line in (
            "Привод установлен 13 июля на 64 %.",
            "Привод установлен на 64% 13 июля.",
            "13 июля привод установлен на 64%.",
        ):
            self.assertEqual(completion_issue(line.lower()), "manual")
            self.compare("Установить привод.", line, "manual")

    def test_a_result_qualified_by_a_duty_or_fraction_is_not_complete(self):
        for task, report in (
            ("Проверить вентиль.", "Вентиль должен быть проверен."),
            ("Проверить 16 втулок.", "Проверены не все 16 втулок."),
            ("Проверить восемь зажимов.", "Не все восемь зажимов проверены."),
            ("Настроить антенну.", "Антенна должна быть настроена."),
            ("Установить привод.", "Привод установлен на 68 %."),
            ("Установить привод.", "Привод установлен на 99,5%."),
        ):
            self.compare(task, report, "manual")

    def test_complete_results_and_unrelated_percentages(self):
        for report in (
            "Привод установлен.",
            "Привод установлен на 100 %.",
            "Привод установлен с КПД 68 %.",
            "Привод установлен. Расход уменьшился на 68 %.",
        ):
            self.compare("Установить привод.", report, "covered")
        self.compare("Проверить 16 втулок.", "Проверены все 16 втулок.", "covered")
        self.compare("Проверить вентиль.", "Вентиль не проверен.", "conflict")


class DirectionalIdentityTests(LocalComparison):
    def test_the_return_leg_cannot_disprove_the_outbound_leg(self):
        out = "Датчик № К-71 заменён на датчик № М-45"
        back = "Датчик № М-45 заменён на датчик № К-71"
        request = "Заменить датчик № К-71 на датчик № М-45, затем заменить датчик № М-45 на датчик № К-71."
        self.compare(request, out + ", затем " + back.lower() + ".", "covered")
        self.compare(request, back + ", затем " + out.lower() + ".", "conflict")
        self.compare(
            "Заменить датчик № К-71 на датчик № М-45.",
            "Датчики № М-45 и № К-71 заменены.",
            "manual",
        )

    def test_location_can_move_but_cannot_trade_identity_with_the_object(self):
        task = "Проверить сканер № М-089 в павильоне № Д-52."
        self.compare(task, "Сканер № Д-52 в павильоне № М-089 проверен.", "conflict")
        self.compare(task, "В павильоне № Д-52 проверен сканер № М-089.", "covered")
        self.compare(task, "В павильоне № М-089 проверен сканер № Д-52.", "conflict")

    def test_origin_and_target_are_not_a_list(self):
        for mark in ("№ ", ""):
            a, b = mark + "С-007/2", mark + "К-370"
            task = f"Заменить датчик {a} на датчик {b}."
            self.compare(task, f"Датчик {a} заменён на датчик {b}.", "covered")
            self.compare(task, f"Датчик {b} заменён на датчик {a}.", "conflict")
        self.compare("Заменить № 57 на № 83.", "Заменён № 83 на № 57.", "conflict")
        self.compare(
            "Заменить датчики № 57 и № 83.", "Датчики № 83 и № 57 заменены.", "covered"
        )


class MeasurementScopeTests(LocalComparison):
    def test_prefix_case_matters_in_the_original_quote(self):
        task = "Установить излучатель № И-005/7 мощностью 23 мВт."
        report = "Излучатель № И-005/7 мощностью 23 МВт установлен."
        self.compare(task, report, "manual")
        self.compare(task, report.replace("МВт", "мВт"), "covered")
        self.compare(task, report.replace("установлен", "не установлен"), "conflict")
        result = audit("Задача № Ж-355/4. " + task, "Задача № Ж-355/4. " + report)
        for value in ("23 мВт", "23 МВт", "И-005/7", "Ж-355/4"):
            self.assertIn(value, result.findings[0]["explanation"])

    def test_an_explicit_role_conflict_takes_precedence(self):
        self.compare(
            "Установить лампу 17 МВт без кожуха.",
            "Лампа 17 мВт установлена с кожухом.",
            "conflict",
        )
        self.compare(
            "Заменить модуль № 18 на модуль № 97 мощностью 51 мВт.",
            "Модуль № 97 заменён на модуль № 18 мощностью 51 МВт.",
            "conflict",
        )


class QuantityOwnerTests(unittest.TestCase):
    plan = "Установить семь светильников."
    short = "Установил светильники."

    def test_a_second_actor_or_a_restricted_total_needs_its_own_evidence(self):
        for other in (
            "Стажёры установили семь светильников.",
            "Арендатором установлено семь светильников.",
            "Семь светильников установлены электриками.",
            "В столовой установлено семь светильников.",
            "В феврале установлено семь светильников.",
            "В 2032 установлено семь светильников.",
        ):
            for rows in (
                [self.short, other],
                [other, self.short],
                [self.short + " " + other],
            ):
                with self.subTest(rows=rows):
                    result = audit(self.plan, rows)
                    self.assertEqual(
                        checks(result),
                        [
                            (
                                "manual",
                                "specification:1",
                                f"report:{rows.index(other) + 1}"
                                if other in rows
                                else "report:1",
                            )
                        ],
                    )
                    self.assertIn(other[:-1], result.findings[0]["explanation"])

    def test_neutral_total_and_independent_check_are_preserved(self):
        for line in (
            "Всего установлено семь светильников.",
            "Установлено семь светильников.",
        ):
            self.assertEqual(
                checks(audit(self.plan, [self.short, line])),
                [("covered", "specification:1", "report:2")],
            )
        result = audit(
            self.plan + " Проверить кабель.",
            self.short + " Стажёры установили семь светильников. Кабель проверен.",
        )
        self.assertCountEqual([c[0] for c in checks(result)], ["manual", "covered"])
        self.assertIn(
            "кабел",
            next(
                c["explanation"]
                for c in result.comparisons
                if c["verdict"] == "covered"
            ).lower(),
        )


class ActiveCoordinationTests(unittest.TestCase):
    task = "Измерить гильзу и упаковать гильзу."

    def test_fronted_object_is_shared_only_by_compatible_predicates(self):
        for request, report in (
            (self.task, "Гильзу измерили и упаковали."),
            (self.task, "Гильзу упаковали и измерили."),
            (self.task, ["Гильзу измерили", "и упаковали."]),
            (self.task, "Гильза измерена и упакована."),
            (
                "Отшлифовать пластину и отполировать пластину.",
                "Пластину отшлифовали и отполировали.",
            ),
            (
                "Закрепить флажок № Л-34 и снять флажок № Л-34.",
                "Флажок № Л-34 закрепили и сняли.",
            ),
        ):
            with self.subTest(report=report):
                result = audit(request, report)
                self.assertFalse(result.findings)
                self.assertEqual([c[0] for c in checks(result)], ["covered"])

    def test_missing_and_local_negation_survive_sharing(self):
        for report, code, kind in (
            ("Гильзу измерили.", "task_missing", "missing"),
            ("Гильзу измерили и не упаковали.", "task_scope", "conflict"),
            ("Гильзу не измерили и упаковали.", "task_scope", "conflict"),
            ("Гильзу измерили и кольцо упаковали.", "task_scope", "manual"),
            ("Гильзу измерили и упаковали кольцо.", "task_scope", "manual"),
            ("Гильзу измерили и упаковали частично.", "task_scope", "manual"),
        ):
            with self.subTest(report=report):
                result = audit(self.task, report)
                self.assertEqual([c[0] for c in checks(result, code)], [kind])
                self.assertNotIn("covered", [c[0] for c in checks(result)])

    def test_explicit_sequence_is_not_an_unordered_pair(self):
        for plan, first, last in (
            (
                "Подключить модем, затем отключить модем.",
                "Модем подключили",
                "отключили",
            ),
            (
                "Загрузить модуль, затем выгрузить модуль.",
                "Модуль загрузили",
                "выгрузили",
            ),
            (
                "Снять двигатель, затем установить двигатель.",
                "Двигатель сняли",
                "установили",
            ),
            ("Подвести кабель, затем отвести кабель.", "Кабель подвели", "отвели"),
        ):
            for report in (f"{first}, затем {last}.", [first + ".", f"Затем {last}."]):
                with self.subTest(plan=plan, report=report):
                    result = audit(plan, report)
                    self.assertFalse(checks(result, "task_missing"))
                    self.assertEqual([c[0] for c in checks(result)], ["covered"])
        plan = "Подключить модем, затем отключить модем."
        for report, kind in (
            ("Модем отключили, затем подключили.", "conflict"),
            ("Модем подключили, затем не отключили.", "conflict"),
            ("Модем подключили и отключили.", "manual"),
            ("Модем подключён. Затем модем отключён.", "covered"),
        ):
            with self.subTest(report=report):
                result = audit(plan, report)
                self.assertFalse(checks(result, "task_missing"))
                self.assertEqual([c[0] for c in checks(result)], [kind])


class AlternativeResultTests(unittest.TestCase):
    plan = "Измерить плиту и зачистить поверхность."
    first = "Плита измерена."

    def test_structurally_paired_results_only_support_manual_review(self):
        for second in (
            "Покрытие отшлифовано.",
            "Выполнена шлифовка покрытия.",
            "Шлифовка покрытия завершена.",
        ):
            for rows in ([self.first, second], [second, self.first]):
                with self.subTest(rows=rows):
                    result = audit(self.plan, rows)
                    self.assertFalse(checks(result, "task_missing"))
                    self.assertEqual(
                        checks(result),
                        [
                            (
                                "manual",
                                "specification:1",
                                f"report:{rows.index(second) + 1}",
                            )
                        ],
                    )
                    self.assertIn(second[:-1], result.findings[0]["explanation"])
        result = audit(self.plan, "Плита измерена, покрытие отшлифовано.")
        self.assertEqual(checks(result), [("manual", "specification:1", "report:1")])

    def test_unrelated_or_unfinished_work_cannot_mask_an_omission(self):
        for other in (
            "",
            self.first,
            "Покрытие измерено.",
            "План шлифовки покрытия.",
            "Дополнительно отшлифован поручень.",
            "Схема обработки поручня завершена.",
        ):
            with self.subTest(other=other):
                result = audit(
                    self.plan, [self.first, other] if other else [self.first]
                )
                self.assertEqual(
                    [c[0] for c in checks(result, "task_missing")], ["missing"]
                )
        result = audit(
            "Измерить плиту и зачистить поверхность № Я-81.",
            [self.first, "Покрытие № Я-18 отшлифовано."],
        )
        self.assertTrue(checks(result, "task_missing"))


class NegativeAttributeTests(unittest.TestCase):
    def test_denial_follows_the_component_in_each_passive_order(self):
        for prefix in ("", "Задача № Ж-240. "):
            for report in (
                "На манекене не установлено забрало.",
                "На манекене забрало не установлено.",
                "Забрало на манекене не установлено.",
                "Не установлено забрало на манекене.",
            ):
                for task, kind in (
                    ("Установить манекен.", "manual"),
                    ("Установить манекен без забрала.", "manual"),
                    ("Установить манекен с забралом.", "conflict"),
                    ("Установить забрало на манекене.", "conflict"),
                ):
                    with self.subTest(prefix=prefix, task=task, report=report):
                        result = audit(prefix + task, prefix + report)
                        self.assertEqual(
                            checks(result), [(kind, "specification:1", "report:1")]
                        )

    def test_place_and_required_component_do_not_supplant_the_subject(self):
        for task, report, kind in (
            ("Установить штангу.", "На штанге не установлен упор.", "manual"),
            ("Установить штангу без упора.", "На штанге упор не установлен.", "manual"),
            (
                "Установить штангу с упором.",
                "На штанге упор не установлен.",
                "conflict",
            ),
            (
                "Установить штангу без упора.",
                "В павильоне штанга не установлена.",
                "conflict",
            ),
            (
                "Установить штангу без упора.",
                "В павильоне не установлена штанга.",
                "conflict",
            ),
            (
                "Установить манекен с забралом.",
                "Манекен установлен без забрала.",
                "conflict",
            ),
            (
                "Установить манекен без забрала.",
                "Манекен установлен без забрала.",
                "covered",
            ),
        ):
            with self.subTest(task=task, report=report):
                self.assertEqual(
                    [item[0] for item in checks(audit(task, report))], [kind]
                )

    def test_feature_evidence_can_follow_a_distinct_completed_operation(self):
        prefix = "Задание № Ц-207. "
        for detail, verdict in (
            ("На платформе установлен экран.", "conflict"),
            ("На платформе не установлен экран.", "covered"),
            ("На платформе установлен замок.", "manual"),
        ):
            with self.subTest(detail=detail):
                result = audit(
                    prefix + "Установить платформу без экрана.",
                    [prefix + "Платформа установлена.", detail],
                )
                self.assertEqual(
                    checks(result),
                    [(verdict, "specification:1", "report:1", "report:2")],
                )
        short = audit(
            prefix + "Установить раму без экрана.",
            [prefix + "Рама установлена.", "На раме не установлен экран."],
        )
        self.assertEqual(
            checks(short), [("manual", "specification:1", "report:1", "report:2")]
        )

    def test_location_is_not_the_subject_of_the_denial(self):
        for prefix in ("", "Задание № Ф-58. "):
            task = prefix + "Установить турбину без кожуха."
            for report in (
                "На турбине не установлен кожух.",
                "Кожух на турбине не установлен.",
                "На турбине не установлен датчик.",
            ):
                with self.subTest(prefix=prefix, report=report):
                    result = audit(task, prefix + report)
                    self.assertFalse(
                        {"covered", "conflict"} & {c[0] for c in checks(result)}
                    )
            for report, kind in (
                ("Турбина не установлена.", "conflict"),
                ("Турбина установлена без кожуха.", "covered"),
                ("Турбина установлена с кожухом.", "conflict"),
                ("На турбине установлен кожух.", "conflict"),
            ):
                with self.subTest(prefix=prefix, report=report):
                    result = audit(task, prefix + report)
                    self.assertEqual([c[0] for c in checks(result)], [kind])


class QuantityEvidenceTests(unittest.TestCase):
    task = "Проверить восемь редукторов."
    short = "Проверил редукторы."

    def test_explicit_total_is_the_evidence(self):
        for task, first, last in (
            (self.task, self.short, "Всего проверено восемь редукторов."),
            ("Настроить 12 маяков.", "Настроил маяки.", "Всего настроено 12 маяков."),
        ):
            for report, ref in (
                ([first, last], "report:2"),
                (first + " " + last, "report:1"),
            ):
                with self.subTest(report=report):
                    result = audit(task, report)
                    self.assertEqual(
                        checks(result), [("covered", "specification:1", ref)]
                    )
                    self.assertIn(
                        last.lower().rstrip("."),
                        result.comparisons[0]["explanation"].lower(),
                    )

    def test_nominal_total_needs_the_local_operation(self):
        for total in (
            "Итог проверки - 8 редукторов.",
            "Результат проверки: восемь редукторов.",
        ):
            result = audit(self.task, [self.short, total])
            self.assertEqual(
                checks(result), [("covered", "specification:1", "report:1", "report:2")]
            )
        for rows in (
            [self.short, "Итог поставки - восемь редукторов."],
            [self.short, "Итог проверки - восемь роторов."],
            [self.short, "Получен наряд.", "Итог проверки - восемь редукторов."],
            [self.short, "Итог проверки - девять редукторов."],
        ):
            with self.subTest(rows=rows):
                self.assertIn("manual", [c[0] for c in checks(audit(self.task, rows))])

    def test_another_count_actor_or_action_does_not_confirm_the_short_statement(self):
        for report in (
            ["Проверил четыре редуктора."],
            ["Проверил четыре редуктора.", "Всего проверено 8 редукторов."],
            [self.short, "Соседней сменой проверено восемь редукторов."],
            [self.short, "Всего проверено восемь роторов."],
            [self.short, "Всего смонтировано восемь редукторов."],
            [self.short, "Всего проверено четыре редуктора."],
            [self.short, "Всего проверено восемь редукторов частично."],
        ):
            with self.subTest(report=report):
                verdicts = [c[0] for c in checks(audit(self.task, report))]
                self.assertIn("manual", verdicts)
                self.assertNotIn("covered", verdicts)

    def test_summary_does_not_override_an_explicit_reservation(self):
        for short, verdict in (
            ("Проверил редукторы частично.", "manual"),
            ("Не проверил редукторы.", "conflict"),
        ):
            for total in (
                "Всего проверено восемь редукторов.",
                "Итог проверки - 8 редукторов.",
            ):
                with self.subTest(short=short, total=total):
                    result = audit(self.task, [short, total])
                    self.assertEqual([c[0] for c in checks(result)], [verdict])
                    self.assertIn("report:1", checks(result)[0])

    def test_two_inconsistent_totals_are_both_evidence(self):
        totals = ["Итог проверки - 8 редукторов.", "Итог проверки - 6 редукторов."]
        for rows in (totals, totals[::-1]):
            result = audit(self.task, [self.short, *rows])
            self.assertEqual(
                checks(result),
                [("manual", "specification:1", "report:1", "report:2", "report:3")],
            )
            for line in totals:
                self.assertIn(line.rstrip("."), result.findings[0]["explanation"])


class TransferBindingTests(unittest.TestCase):
    task = "Передать диспетчеру пропуск."

    def test_receipt_is_not_displaced_by_another_handover(self):
        receipt = "Диспетчер получил пропуск."
        for who in ("диспетчеру", "кассиру"):
            other = f"Упаковал ключи и сдал их {who}."
            for rows in ([receipt, other], [other, receipt], [receipt + " " + other]):
                with self.subTest(rows=rows):
                    result = audit(self.task, rows)
                    self.assertEqual(
                        checks(result),
                        [
                            (
                                "covered",
                                "specification:1",
                                f"report:{1 if rows[0].startswith(receipt) else 2}",
                            )
                        ],
                    )
                    self.assertNotIn("ключи", result.comparisons[0]["explanation"])
                    *_, handover = [
                        item
                        for item in extract(result.documents["report"])
                        if item.action == "transfer"
                    ]
                    self.assertIn("ключ", handover.objects)

    def test_weak_handover_and_explicit_refusal_still_count(self):
        for text, expected in (
            ("Сдал диспетчеру ключи.", "manual"),
            ("Сдал кассиру пропуск.", "manual"),
            ("Не сдал диспетчеру пропуск.", "conflict"),
            ("Упаковал ключи и сдал их диспетчеру.", "manual"),
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    checks(audit(self.task, text)),
                    [(expected, "specification:1", "report:1")],
                )

    def test_independent_receipts_have_distinct_evidence(self):
        result = audit(
            [self.task, "Передать механику манометр."],
            ["Механик получил манометр.", "Диспетчер получил пропуск."],
        )
        self.assertCountEqual(
            checks(result),
            [
                ("covered", "specification:1", "report:2"),
                ("covered", "specification:2", "report:1"),
            ],
        )

    def test_receipt_under_another_task_cannot_supply_a_confirmation(self):
        result = audit(
            self.task, "Задача № Ж-94. Оформлена заявка. Диспетчер получил пропуск."
        )
        self.assertNotIn("covered", [row[0] for row in checks(result)])


class PredicateBindingTests(unittest.TestCase):
    task = "Проверить фильтр."

    def test_a_second_predicate_blocks_inheritance_but_a_noun_does_not(self):
        for action in ("согнул", "сушил", "вымыл", "закрыл"):
            with self.subTest(action=action):
                result = audit(self.task, f"Проверил барабан и {action} фильтр.")
                self.assertFalse(
                    any(
                        c.action == "test" and "фильтр" in c.objects
                        for c in extract(result.documents["report"])
                    )
                )
                self.assertNotIn("covered", [c[0] for c in checks(result)])
                self.assertFalse(
                    any(
                        "Действие совпадает" in f["explanation"]
                        for f in result.findings
                    )
                )
        shared = audit(self.task, "Проверил барабан и фильтр.")
        first, last = extract(shared.documents["report"])
        self.assertEqual(first.action, last.action)
        refused = audit(self.task, "Проверил барабан и не проверил фильтр.")
        self.assertEqual(checks(refused), [("conflict", "specification:1", "report:1")])

    def test_frequency_is_not_a_part_of_an_object(self):
        plan = "Проверить фильтр. Проверить шланг."
        for frequency in ("трижды", "многократно"):
            for rows in (
                [f"Проверил фильтр {frequency}.", "Проверил штуцер шланга."],
                [f"Проверил фильтр {frequency}. Проверил штуцер шланга."],
            ):
                with self.subTest(rows=rows):
                    result = audit(plan, rows)
                    self.assertEqual(
                        checks(result),
                        [("manual", "specification:1", f"report:{len(rows)}")],
                    )
                    self.assertNotIn(
                        "фильтр", result.findings[0]["explanation"].lower()
                    )

    def test_part_partial_and_identity_are_not_full_confirmation(self):
        for plan, reply, kind in (
            (self.task, "Проверил фильтр частично.", "manual"),
            (
                "Проверить фильтр насоса.",
                "Проверил крепление фильтра насоса.",
                "manual",
            ),
            ("Проверить фильтр насоса.", "Проверил фильтр станка.", "manual"),
            ("Проверить фильтр № Д-89.", "Проверил фильтр № Д-98.", "conflict"),
            ("Установить насос.", "Снял насос.", "conflict"),
        ):
            with self.subTest(reply=reply):
                self.assertIn(kind, [c[0] for c in checks(audit(plan, reply))])
        self.assertNotIn(
            "conflict",
            [
                c[0]
                for c in checks(audit("Установить насос.", "Снял крепление насоса."))
            ],
        )
