import unittest

from auditor.documents import Document
from auditor.rules import run_rules
from auditor.rules_narrative import extract
from tests.test_rules import budget_row, text_document
from tests.test_text_consistency import audit, checks


class ConditionIntegrationTests(unittest.TestCase):
    task = "Задание № Ф-316. "

    def test_explicit_omission_has_one_specific_explanation(self):
        result = audit(
            self.task + "В инструкцию включить схему входа.",
            self.task + "В инструкцию не включена схема входа.",
        )
        self.assertEqual(checks(result), [("conflict", "specification:1", "report:1")])
        (finding,) = result.findings
        self.assertIn("составе результата", finding["explanation"])
        self.assertEqual(finding["explanation"], result.comparisons[0]["explanation"])

    def test_only_the_conflicting_detail_supplies_evidence(self):
        requirement = (
            self.task + "Создать план питомника. В план не включать зимние секции."
        )
        rows = [self.task + "Создан план питомника.", "В план включены зимние секции."]
        result = audit(requirement, rows, requirement)
        self.assertEqual(checks(result), [("conflict", "specification:1", "report:2")])
        (finding,) = result.findings
        self.assertEqual(finding["sources"], ["specification:1", "report:2"])
        self.assertIn("В план не включать зимние секции", finding["explanation"])
        self.assertIn(rows[1].rstrip("."), finding["explanation"])

    def test_selection_is_scoped_to_the_requirement_and_its_destination(self):
        reply = self.task + "На панели выведены замеры 9-го диапазона."
        for value in ("шестого", "6-го"):
            requirement = (
                self.task + f"На панели выводить только замеры {value} диапазона."
            )
            with self.subTest(value=value):
                result = audit(None, reply, requirement)
                self.assertEqual(
                    checks(result), [("conflict", "application:1", "report:1")]
                )
                for other in (
                    reply.replace("Ф-316", "Ф-361"),
                    reply.replace("панели", "стенде"),
                    reply.replace("замеры", "отсчёты"),
                    reply.replace("9-го", "6-го"),
                ):
                    self.assertNotIn(
                        "conflict", [c[0] for c in checks(audit(requirement, other))]
                    )

    def test_same_task_number_does_not_override_the_table_object(self):
        header = "Номер задачи | Объект | Описание работы"
        plan = [header, "Х-94 | Западный склон | Выгрузить справочник без индексов."]
        for site, kind in (("Западный склон", "conflict"), ("Южный склон", "manual")):
            rows = [header, f"Х-94 | {site} | Выгружен справочник с индексами."]
            self.assertEqual(
                checks(audit(plan, rows)), [(kind, "specification:2", "report:2")]
            )

    def test_condition_conflict_preserves_price_and_independent_findings(self):
        plan = self.task + "Вывести только заезды с допуском."
        report = self.task + "Выведены заезды без допуска."
        result = run_rules(
            {
                "application": text_document("application", plan),
                "specification": text_document("specification", plan),
                "report": text_document(
                    "report", report, "Задание № П-52. Спица заменена."
                ),
                "budget": Document(
                    "budget",
                    "Расчёт",
                    [
                        budget_row(
                            1,
                            {
                                "A": "Наименование",
                                "B": "Кол-во",
                                "C": "Цена",
                                "D": "Сумма, руб.",
                            },
                        ),
                        budget_row(2, {"A": "Оформление", "B": 4, "C": 730, "D": 3120}),
                    ],
                ),
            }
        )
        self.assertCountEqual(
            [
                (f["code"], f["type"])
                for f in result["findings"]
                if f["code"] in {"task_scope", "task_extra", "budget_product"}
            ],
            [
                ("task_scope", "conflict"),
                ("task_extra", "conflict"),
                ("budget_product", "amount"),
            ],
        )
        (price,) = [
            row for row in result["calculations"] if row["code"] == "budget_product"
        ]
        self.assertEqual(price["delta"], "200.00")

    def test_checklist_keeps_one_formal_conflict_despite_positive_replies(self):
        from tests.test_qwen_checklist import unanimous
        from tests.test_qwen_cycle import semantic

        plan = self.task + "Выгрузить справочник без индексов."
        rows = [self.task + "Выгружен справочник с индексами."]
        result, _ = unanimous(plan, rows, "Состав выгрузки соблюдён?")
        self.assertEqual(
            [
                (f["type"], f["sources"])
                for f in result["findings"]
                if f["code"] == "task_scope"
            ],
            [("conflict", ["specification:1", "report:1"])],
        )
        self.assertNotIn("covered", [s["verdict"] for s in semantic(result)])


class PredicateIdentityTests(unittest.TestCase):
    prefixes = ("", "Задание № В-582. ")

    def test_task_label_preserves_negative_and_positive_predicates(self):
        for prefix in self.prefixes:
            for requirement, subject, result in (
                ("Измерить зазор", "Зазор", "измерен"),
                ("Откалибровать дозатор", "Дозатор", "откалиброван"),
                ("Снять табличку", "Табличка", "снята"),
                ("Подготовить аннотацию", "Аннотация", "подготовлена"),
            ):
                for modifier, verdict in (
                    ("", "covered"),
                    ("не ", "conflict"),
                    ("ещё не ", "conflict"),
                    ("будет ", "manual"),
                ):
                    with self.subTest(
                        prefix=prefix, requirement=requirement, modifier=modifier
                    ):
                        audit_result = audit(
                            prefix + requirement + ".",
                            prefix + subject + " " + modifier + result + ".",
                        )
                        self.assertEqual(
                            checks(audit_result),
                            [(verdict, "specification:1", "report:1")],
                        )
        for prefix in self.prefixes:
            refused = audit(
                prefix + "Отполировать грань.", prefix + "Грань не отполирована."
            )
            self.assertEqual(
                checks(refused), [("conflict", "specification:1", "report:1")]
            )

    def test_unrelated_negation_does_not_change_the_result(self):
        for prefix in self.prefixes:
            for other in (
                "Дозатор № Ш-12 не откалиброван.",
                "Кронштейн не измерен.",
                "Дозатор № Ш-21 не измерен.",
            ):
                with self.subTest(prefix=prefix, other=other):
                    result = audit(
                        prefix + "Откалибровать дозатор № Ш-21.",
                        [prefix + "Дозатор № Ш-21 откалиброван.", other],
                    )
                    self.assertEqual(
                        checks(result), [("covered", "specification:1", "report:1")]
                    )

    def test_homogeneous_ids_do_not_depend_on_the_first_number(self):
        for prefix in self.prefixes:
            for a, b in (("Ш-21", "Ш-12"), ("508", "503")):
                for labels in (
                    f"дозаторы № {a} и № {b}",
                    f"дозатор № {b} и дозатор № {a}",
                    f"дозаторы № {b}, № {a}",
                ):
                    plan = prefix + f"Откалибровать {labels}."
                    for first, second in ((a, b), (b, a)):
                        with self.subTest(plan=plan, first=first):
                            for report in (
                                f"Откалиброваны дозаторы № {first} и № {second}.",
                                f"Дозаторы № {first}, № {second} откалиброваны.",
                            ):
                                result = audit(plan, prefix + report)
                                self.assertEqual(
                                    checks(result),
                                    [("covered", "specification:1", "report:1")],
                                )
                                self.assertFalse(result.findings)
                            part = audit(
                                plan, prefix + f"Дозатор № {first} откалиброван."
                            )
                            self.assertEqual(
                                checks(part),
                                [("manual", "specification:1", "report:1")],
                            )
                            self.assertIn(
                                second, part.findings[0]["explanation"].upper()
                            )

    def test_adjacent_markers_still_delimit_identifiers(self):
        for prefix in self.prefixes:
            plan = prefix + "Настроить приводы №75,№12,№43."
            for listing, expected in (
                ("№43,№75,№12", "covered"),
                ("№43,№12", "manual"),
            ):
                with self.subTest(prefix=prefix, listing=listing):
                    result = audit(plan, prefix + f"Настроены приводы {listing}.")
                    self.assertEqual([row[0] for row in checks(result)], [expected])

    def test_separate_statements_must_resolve_each_id(self):
        for prefix in self.prefixes:
            plan = prefix + "Проверить шпиндели № А-75 и № А-57."
            for status, verdict in (
                ("проверен", "covered"),
                ("не проверен", "conflict"),
                ("измерен", "manual"),
            ):
                statements = ["Шпиндель № А-75 проверен.", f"Шпиндель № А-57 {status}."]
                for rows in (statements, statements[::-1]):
                    with self.subTest(prefix=prefix, rows=rows):
                        result = audit(plan, [prefix + rows[0], rows[1]])
                        self.assertEqual([row[0] for row in checks(result)], [verdict])
                        self.assertFalse(checks(result, "task_missing"))
                        self.assertIn(
                            f"report:{rows.index(statements[1]) + 1}", checks(result)[0]
                        )
                        if verdict == "covered":
                            self.assertCountEqual(
                                checks(result)[0][2:], ["report:1", "report:2"]
                            )

    def test_codes_cannot_migrate_between_actions_or_objects(self):
        for prefix in self.prefixes:
            for request, report in (
                (
                    "Проверить привод № И-42 и настроить привод № И-24.",
                    "Привод № И-24 проверен и привод № И-42 настроен.",
                ),
                (
                    "Проверить привод № И-42 и ролик № И-24.",
                    "Ролик № И-42 и привод № И-24 проверены.",
                ),
            ):
                with self.subTest(prefix=prefix, request=request):
                    result = audit(prefix + request, prefix + report)
                    self.assertTrue(checks(result))
                    self.assertNotIn("covered", [row[0] for row in checks(result)])

    def test_multiple_missing_ids_and_shared_modifiers(self):
        for prefix in self.prefixes:
            request = prefix + "Измерить оси № 32 и № 79."
            part = audit(request, prefix + "Ось № 32 измерена.")
            self.assertEqual([c[0] for c in checks(part)], ["manual"])
            denied = audit(request, prefix + "Оси № 79 и № 32 не измерены.")
            self.assertEqual([c[0] for c in checks(denied)], ["conflict"])
            self.assertIn("не измерены", denied.findings[0]["explanation"])
        for prefix in self.prefixes:
            request = prefix + "Осмотреть боковые люки № Д/76, № Д/15 и № Д/27."
            part = audit(request, prefix + "Боковой люк № Д/76 осмотрен.")
            self.assertNotIn("covered", [row[0] for row in checks(part)])
            for remaining in ("Д/15", "Д/27"):
                self.assertIn(
                    remaining,
                    " ".join(item["explanation"] for item in part.findings).upper(),
                )
            complete = audit(
                request, prefix + "Боковые люки № Д/15, № Д/27 и № Д/76 осмотрены."
            )
            self.assertEqual(
                checks(complete), [("covered", "specification:1", "report:1")]
            )

    def test_ordered_operations_on_named_objects_are_not_a_set(self):
        for prefix in self.prefixes:
            request = prefix + "Проверить клапан № Ф/31, затем измерить зазор № Ф/12."
            for first, last, kind in (
                ("Клапан № Ф/31 проверен", "зазор № Ф/12 измерен", "covered"),
                ("Зазор № Ф/12 измерен", "клапан № Ф/31 проверен", "conflict"),
            ):
                with self.subTest(prefix=prefix, first=first):
                    result = audit(request, prefix + f"{first}, затем {last}.")
                    self.assertEqual([row[0] for row in checks(result)], [kind])


class AccessBindingTests(unittest.TestCase):
    task = "Задание № Т-238. "

    def test_explicit_target_of_the_right_and_group_qualifier_take_precedence(self):
        requirement = (
            self.task
            + "Выдать группе курсантов Б доступ к реестру. Изменять данные этой группе запрещено."
        )
        for label, target, conflict in (
            ("Б", "реестра", True),
            ("Б", "опросника", False),
            ("В", "реестра", False),
        ):
            with self.subTest(label=label, target=target):
                reply = (
                    self.task
                    + f"Группе курсантов {label} открыт доступ к реестру с правом изменять записи {target}."
                )
                result = audit(requirement, reply)
                self.assertEqual(
                    any(c[0] == "conflict" for c in checks(result)), conflict
                )

    def test_infinitive_complement_keeps_the_resource_and_recipient(self):
        context = self.task + "Группе лаборантов предоставлен доступ к атласу."
        for requirement in (
            self.task + "Группе лаборантов запрещено изменять данные атласа.",
            [
                self.task + "Выдать группе лаборантов доступ к атласу.",
                "Запретить этой группе изменять данные.",
            ],
        ):
            for permission, conflict in (
                ("Этой группе выданы права изменить записи атласа.", True),
                ("Группе лаборантов разрешено изменять записи в атласе.", True),
                ("Этой группе выданы права изменить записи учебника.", False),
                ("Группе редакторов разрешено изменять записи атласа.", False),
                ("Выданы регистраторам права редактирования записей атласа.", False),
                ("Этой группе не выданы права изменить записи атласа.", False),
            ):
                with self.subTest(requirement=requirement, permission=permission):
                    result = audit(requirement, [context, permission])
                    self.assertEqual(
                        [c[0] for c in checks(result) if c[0] == "conflict"],
                        ["conflict"] if conflict else [],
                    )

    def test_dative_recipient_controls_the_following_group_reference(self):
        requirement = [
            self.task + "Предоставить читателям доступ к каталогу.",
            "Редактирование этой группе запрещено.",
        ]
        for who, resource, conflict in (
            ("Читателям", "каталогу", True),
            ("Регистраторам", "каталогу", False),
            ("Читателям", "календарю", False),
        ):
            with self.subTest(who=who, resource=resource):
                rows = [
                    self.task + f"{who} предоставлен доступ к {resource}.",
                    "Этой группе выданы права редактирования записей.",
                ]
                result = audit(requirement, rows)
                self.assertEqual(
                    [c for c in checks(result) if c[0] == "conflict"],
                    [
                        (
                            "conflict",
                            "specification:1",
                            "specification:2",
                            "report:1",
                            "report:2",
                        )
                    ]
                    if conflict
                    else [],
                )

    def test_group_reference_and_editing_target_are_distinct(self):
        requirement = [
            self.task + "Выдать группе геологов доступ к журналу скважин.",
            "Редактирование этой группе запрещено.",
        ]
        first = self.task + "Группе геологов предоставлен доступ к журналу скважин."
        last = "Этой группе выданы права редактирования записей журнала скважин."
        for rows in (
            [first, last],
            [self.task + "Создана группа геологов.", last],
            [first + " " + last],
            [
                first,
                "Этой группе выданы права",
                "редактирования записей журнала скважин.",
            ],
        ):
            with self.subTest(rows=rows):
                result = audit(requirement, rows)
                self.assertEqual(
                    checks(result),
                    [
                        (
                            "conflict",
                            "specification:1",
                            "specification:2",
                            *(f"report:{n + 1}" for n in range(len(rows))),
                        )
                    ],
                )
        for rows in (
            [first],
            [first, "Этой группе права редактирования не выданы."],
            [first, "Право редактирования записей журнала скважин."],
            [first, last.replace("Этой группе", "Группе геодезистов")],
            [first.replace("геологов", "геодезистов"), last],
            [first, last.replace("скважин", "бурения")],
            [first.replace("скважин", "бурения"), last.replace("скважин", "бурения")],
            [self.task + "Права редактирования выданы этой группе."],
        ):
            with self.subTest(rows=rows):
                self.assertNotIn(
                    "conflict", [row[0] for row in checks(audit(requirement, rows))]
                )

    def test_named_group_and_implicit_object_of_permission(self):
        requirement = (
            self.task
            + "Предоставить группе «Переводчики» доступ к указателю. Этой группе запрещено изменять данные."
        )
        first = self.task + "Группе «Переводчики» предоставлен доступ к указателю."
        grant = "Этой группе выдали право изменять записи."
        for rows, expected in (
            ([first, grant], True),
            ([first], False),
            ([first.replace("Переводчики", "Рецензенты"), grant], False),
            ([first.replace("указателю", "календарю"), grant], False),
            ([first, "Этой группе право изменять записи не предоставлено."], False),
        ):
            with self.subTest(rows=rows):
                self.assertEqual(
                    any(c[0] == "conflict" for c in checks(audit(requirement, rows))),
                    expected,
                )


class StageEvidenceTests(unittest.TestCase):
    def test_implicit_subject_does_not_cross_a_task_boundary(self):
        for statement in ("Затем снят.", "Затем не снят."):
            result = audit(
                "Установить и снять павильон.",
                [
                    "Павильон установлен.",
                    "Задание № С-41. График подготовлен.",
                    statement,
                ],
            )
            self.assertFalse({"covered", "conflict"} & {c[0] for c in checks(result)})

    def test_completed_reverse_operations_in_distinct_sentences(self):
        for first, last, one, two in (
            ("Установить", "снять", "Монтажники установили навес.", "Они сняли навес."),
            ("Снять", "установить", "Монтажники сняли навес.", "Они установили навес."),
            (
                "Создать",
                "удалить",
                "Редакторы создали раздел.",
                "Редакторы удалили раздел.",
            ),
            (
                "Удалить",
                "создать",
                "Редакторы удалили раздел.",
                "Редакторы создали раздел.",
            ),
        ):
            subject = one.split()[-1]
            for requirement in (
                f"{first} и {last} {subject}",
                f"{first} {subject[:-1]} и {last} {subject}",
            ):
                for rows in ([one, two], [two, one], [one + " " + two]):
                    with self.subTest(requirement=requirement, rows=rows):
                        result = audit(requirement, rows)
                        self.assertEqual(
                            checks(result),
                            [
                                (
                                    "covered",
                                    "specification:1",
                                    *(f"report:{n + 1}" for n in range(len(rows))),
                                )
                            ],
                        )
                        self.assertFalse(result.findings)

    def test_sentence_connector_is_evidence_of_order_not_a_subject(self):
        request = "Установить навес, затем снять навес."
        for first, last, expected in (
            ("Навес установили.", "Затем навес сняли.", "covered"),
            ("Навес установлен.", "Затем навес снят.", "covered"),
            ("Навес установлен.", "Затем снят.", "covered"),
            ("Навес установлен.", "Затем его сняли.", "covered"),
            ("Навес установлен.", "Затем не снят.", "conflict"),
            ("Навес снят.", "Затем навес установлен.", "conflict"),
            ("Навес сняли.", "Затем навес установили.", "conflict"),
            ("Навес сняли.", "Навес установили.", "manual"),
        ):
            for report in ([first, last], [first + " " + last]):
                with self.subTest(report=report):
                    result = audit(request, report)
                    self.assertFalse(checks(result, "task_missing"))
                    self.assertEqual([row[0] for row in checks(result)], [expected])

    def test_second_operation_cannot_borrow_the_first_result(self):
        plan = "Установить и снять навес."
        first = "Рабочие установили навес."
        for second, code, verdict in (
            ("Рабочие не сняли навес.", "task_scope", "conflict"),
            ("Навес будет снят.", "task_scope", "manual"),
            ("Бригада отказалась снять навес.", "task_scope", "conflict"),
            ("Рабочие сняли ограждение.", "task_scope", "manual"),
            (first, "task_missing", "missing"),
            ("Навес установлен.", "task_missing", "missing"),
            ("", "task_missing", "missing"),
        ):
            for rows in ([first, second], [second, first]):
                with self.subTest(rows=rows):
                    result = audit(plan, [line for line in rows if line])
                    self.assertEqual(
                        [(c["code"], c["verdict"]) for c in result.comparisons],
                        [(code, verdict)],
                    )


class RephrasedWorkTests(unittest.TestCase):
    def test_remaining_result_can_support_review_but_never_confirm(self):
        first = "Датчик откалиброван."
        for request, other in (
            ("изготовить кожух", "Корпус создан."),
            ("герметизировать бочку № Р-36", "Ёмкость № Р-36 изолирована."),
        ):
            for requirement in (
                "Откалибровать датчик и " + request + ".",
                request.capitalize() + " и откалибровать датчик.",
            ):
                for rows in ([first, other], [other, first]):
                    with self.subTest(requirement=requirement, rows=rows):
                        result = audit(requirement, rows)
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
                        explanation = result.findings[0]["explanation"].lower()
                        self.assertIn(request.lower(), explanation)
                        self.assertIn(other.rstrip(".").lower(), explanation)

    def test_only_a_plausible_unallocated_result_blocks_a_missing_finding(self):
        first = "Датчик откалиброван."
        for requirement, other in (
            ("изготовить кожух", ""),
            ("изготовить кожух", first),
            ("изготовить кожух", "Рычаг осмотрен."),
            ("изготовить кожух", "Дополнительно создан стеллаж."),
            ("изготовить кожух", "Датчик создан."),
            ("изготовить кожух № К-32", "Корпус № К-23 создан."),
            ("герметизировать бочку № Р-36", "Ёмкость № Р-38 изолирована."),
        ):
            with self.subTest(requirement=requirement, other=other):
                result = audit(
                    "Откалибровать датчик и " + requirement + ".",
                    [first, other] if other else [first],
                )
                self.assertEqual(
                    [row[0] for row in checks(result, "task_missing")], ["missing"]
                )
                self.assertFalse(checks(result))
        used = audit(
            "Откалибровать датчик и изготовить кожух. Создать корпус.",
            [first, "Корпус создан."],
        )
        self.assertEqual([row[0] for row in checks(used, "task_missing")], ["missing"])


class SharedObjectTests(unittest.TestCase):
    def test_completion_must_govern_the_operation_itself(self):
        requirement = "Измерить и проверить панель."
        first = "Панель измерена."
        for last in (
            "Проверка панели.",
            "План проверки панели завершён.",
            "Схема проверки панели завершена.",
        ):
            for rows in ([first, last], [last, first]):
                with self.subTest(rows=rows):
                    result = audit(requirement, rows)
                    self.assertFalse(checks(result, "task_missing"))
                    self.assertEqual(
                        checks(result),
                        [
                            (
                                "manual",
                                "specification:1",
                                f"report:{rows.index(last) + 1}",
                            )
                        ],
                    )
        completed = audit(requirement, [first, "Проверка панели завершена."])
        self.assertEqual(
            checks(completed), [("covered", "specification:1", "report:1", "report:2")]
        )
        omitted = audit(requirement, [first, "Схема проверки счётчика завершена."])
        self.assertEqual(
            [row[0] for row in checks(omitted, "task_missing")], ["missing"]
        )

    def test_explicit_results_in_separate_fragments_keep_both_references(self):
        requirement = "Втулку № К/64 измерить и отшлифовать."
        reports = ["Втулка № К/64 измерена.", "Втулка № К/64 отшлифована."]
        for rows in (reports, reports[::-1]):
            with self.subTest(rows=rows):
                result = audit(requirement, rows)
                (comparison,) = checks(result)
                self.assertEqual(comparison[:2], ("covered", "specification:1"))
                self.assertCountEqual(comparison[2:], ["report:1", "report:2"])
        mixed = audit(requirement, [reports[0], "Втулка № К/46 отшлифована."])
        self.assertEqual([row[0] for row in checks(mixed)], ["manual"])

    def test_identity_survives_a_pronoun_and_a_compound_conjunction(self):
        plan = "Измерить втулку № Л-02 и отшлифовать её."
        for report in (
            "Втулка № Л-02 измерена и затем отшлифована.",
            "Отшлифована и измерена втулка № Л-02.",
        ):
            result = audit(plan, report)
            self.assertEqual(
                checks(result), [("covered", "specification:1", "report:1")]
            )

    def test_one_subject_at_either_edge_with_reordered_predicates(self):
        for request in (
            "Измерить кассету и опломбировать кассету.",
            "Кассету измерить и опломбировать.",
            "Опломбировать и измерить кассету.",
        ):
            for report in (
                "Измерена и опломбирована кассета.",
                "Опломбирована и измерена кассета.",
                "Кассета опломбирована и измерена.",
            ):
                with self.subTest(request=request, report=report):
                    result = audit(request, report)
                    self.assertFalse(result.findings)
                    self.assertEqual(
                        checks(result), [("covered", "specification:1", "report:1")]
                    )

    def test_a_shared_identifier_follows_the_noun_across_a_line_break(self):
        for request in (
            "Ротор № А9/42 измерить и отполировать.",
            "Измерить и отполировать ротор № А9/42.",
            "Измерить ротор № А9/42 и отполировать ротор № А9/42.",
        ):
            with self.subTest(request=request):
                result = audit(request, ["Отполирован", "и измерен ротор № А9/42."])
                self.assertEqual(
                    checks(result),
                    [("covered", "specification:1", "report:1", "report:2")],
                )
                for doc in result.documents.values():
                    first, second = extract(doc)
                    self.assertEqual(first.codes, {"а9/42"})
                    self.assertEqual(second.codes, first.codes)
                    self.assertEqual(first.objects, second.objects)

    def test_the_negation_is_local_to_its_predicate(self):
        for request in (
            "Панель № Y-73 проверить и отшлифовать.",
            "Отшлифовать и проверить панель № Y-73.",
        ):
            for report in (
                "Не отшлифована и проверена панель № Y-73.",
                "Проверена и не отшлифована панель № Y-73.",
                "Панель № Y-73 проверена и не отшлифована.",
            ):
                with self.subTest(request=request, report=report):
                    result = audit(request, report)
                    self.assertEqual(
                        checks(result), [("conflict", "specification:1", "report:1")]
                    )
                    self.assertFalse(checks(result, "task_missing"))
                    self.assertIn(
                        "не отшлифована", result.findings[0]["explanation"].lower()
                    )

    def test_two_identifiers_cannot_jointly_satisfy_one_request(self):
        for request in (
            "Ротор № Т83 измерить и проверить.",
            "Проверить и измерить ротор № Т83.",
            "Ротор № Т83 измерить и отполировать.",
        ):
            second = "отполирован" if "отполировать" in request else "проверен"
            for report in (
                f"Ротор № Т83 измерен и ротор № Т38 {second}.",
                f"Ротор № Т38 {second} и ротор № Т83 измерен.",
            ):
                with self.subTest(request=request, report=report):
                    result = audit(request, report)
                    self.assertEqual(
                        checks(result), [("manual", "specification:1", "report:1")]
                    )
                    self.assertFalse(checks(result, "task_missing"))

    def test_opposing_evidence_belongs_to_the_same_identifier_only(self):
        plan = "Кассету № В-59 измерить и опломбировать."
        good = "Измерена и опломбирована кассета № В-59."
        for code, verdict in (("В-59", "conflict"), ("В-95", "covered")):
            denial = f"Кассета № {code} не опломбирована."
            for rows in ([good, denial], [denial, good]):
                with self.subTest(rows=rows):
                    result = audit(plan, rows)
                    evidence = denial if verdict == "conflict" else good
                    self.assertEqual(
                        checks(result),
                        [
                            (
                                verdict,
                                "specification:1",
                                f"report:{rows.index(evidence) + 1}",
                            )
                        ],
                    )

    def test_uncertain_predicate_and_real_omission_are_distinct(self):
        plan = "Полотно измерить и отшлифовать."
        result = audit(plan, "Частично отшлифовано и измерено полотно.")
        self.assertEqual(checks(result), [("manual", "specification:1", "report:1")])
        self.assertFalse(checks(result, "task_missing"))
        omitted = audit(plan, "Полотно измерено.")
        self.assertFalse(checks(omitted))
        self.assertEqual(
            checks(omitted, "task_missing"),
            [("missing", "specification:1", "report:1")],
        )

    def test_unbound_predicate_cannot_choose_between_objects(self):
        result = audit(
            "Измерить и проверить калибр № К-18.",
            "Измерен калибр № К-18, проверен и отполирован калибр № К-19.",
        )
        self.assertFalse(checks(result, "task_missing"))
        self.assertNotIn("covered", [row[0] for row in checks(result)])
        self.assertNotIn("conflict", [row[0] for row in checks(result)])


class ListAndOrderTests(unittest.TestCase):
    def test_a_final_plural_predicate_applies_to_the_entire_list(self):
        for plan in ("Проверить отчёты и ведомости.", "Проверить ведомости и отчёты."):
            for full in (
                "Отчёты и ведомости проверены.",
                "Проверены ведомости и отчёты.",
            ):
                with self.subTest(plan=plan, full=full):
                    self.assertEqual(
                        checks(audit(plan, full)),
                        [("covered", "specification:1", "report:1")],
                    )
            for changed in ("Отчёты и табели проверены.", "Табели и отчёты проверены."):
                with self.subTest(plan=plan, changed=changed):
                    result = audit(plan, changed)
                    self.assertEqual(
                        checks(result), [("manual", "specification:1", "report:1")]
                    )
                    self.assertFalse(checks(result, "task_missing"))
            denied = audit(plan, "Отчёты проверены, а ведомости не проверены.")
            self.assertEqual(
                checks(denied), [("conflict", "specification:1", "report:1")]
            )

    def test_one_predicate_must_account_for_every_object(self):
        for request in ("Проверить барабаны и шкивы.", "Проверить шкивы и барабаны."):
            for report in ("Шкивы проверены.", "Барабаны проверены."):
                with self.subTest(request=request, report=report):
                    result = audit(request, report)
                    self.assertEqual(
                        checks(result, "task_missing"),
                        [("missing", "specification:1", "report:1")],
                    )
                    self.assertFalse(checks(result))
                    self.assertIn(
                        "шкивы" if "Барабаны" in report else "барабаны",
                        result.findings[0]["explanation"].lower(),
                    )
            for report in (
                "Барабаны и шкивы проверены.",
                "Проверены шкивы и барабаны.",
            ):
                with self.subTest(request=request, report=report):
                    result = audit(request, report)
                    self.assertEqual(
                        checks(result), [("covered", "specification:1", "report:1")]
                    )
                    self.assertFalse(result.findings)
            denied = audit(request, ["Шкивы проверены.", "Барабаны не проверены."])
            self.assertEqual(
                checks(denied), [("conflict", "specification:1", "report:2")]
            )
            changed = audit(request, ["Шкивы проверены.", "Кронштейны проверены."])
            self.assertEqual(
                checks(changed), [("manual", "specification:1", "report:2")]
            )

    def test_explicit_order_is_a_requirement_but_an_unordered_list_is_not(self):
        first = "Проверить кожух, затем измерить кожух."
        last = "Кожух измерен, затем проверен."
        for plan, report, verdict in (
            (first, last, "conflict"),
            (first, "Кожух проверен, затем измерен.", "covered"),
            (first, "Кожух измерен и проверен.", "manual"),
            ("Измерить кожух, затем проверить кожух.", last, "covered"),
            ("Проверить и измерить кожух.", last, "covered"),
        ):
            with self.subTest(plan=plan, report=report):
                result = audit(plan, report)
                self.assertEqual(
                    checks(result), [(verdict, "specification:1", "report:1")]
                )
                self.assertFalse(checks(result, "task_missing"))
                if verdict != "covered":
                    self.assertIn("поряд", result.findings[0]["explanation"].lower())

    def test_reverse_actions_match_their_own_stages_first(self):
        for plan, report in (
            (
                "Смонтировать и демонтировать настил.",
                "Настил смонтирован и демонтирован.",
            ),
            ("Установить и снять декорации.", "Декорации установлены и сняты."),
            ("Создать и удалить каталог.", "Каталог удалён и создан."),
        ):
            with self.subTest(plan=plan):
                result = audit(plan, report)
                self.assertEqual(
                    checks(result), [("covered", "specification:1", "report:1")]
                )
                self.assertFalse(result.findings)
        alone = "Создать каталог."
        for report in (
            ["Каталог создан.", "Каталог удалён."],
            ["Каталог удалён.", "Каталог создан."],
        ):
            self.assertFalse(audit(alone, report).findings)
        self.assertEqual(
            checks(audit(alone, "Каталог удалён.")),
            [("conflict", "specification:1", "report:1")],
        )
        omitted = audit("Смонтировать и демонтировать настил.", "Настил смонтирован.")
        self.assertEqual(
            checks(omitted, "task_missing"),
            [("missing", "specification:1", "report:1")],
        )

    def test_dates_in_headers_go_with_their_own_stage_only(self):
        plan = ["14 сентября", "Создать каталог.", "18 сентября", "Удалить каталог."]
        first = ["14 сентября:", "Каталог создан."]
        last = ["18 сентября:", "Каталог удалён."]
        for rows in (first + last, last + first):
            with self.subTest(rows=rows):
                self.assertFalse(audit(plan, rows).findings)
        again = audit(plan, ["18 сентября:", "Каталог создан.", *first])
        (finding,) = again.findings
        self.assertEqual(finding["type"], "conflict")
        self.assertEqual(
            set(finding["sources"]),
            {"specification:3", "specification:4", "report:1", "report:2"},
        )
        swapped = audit(
            plan, ["18 сентября:", "Каталог создан.", "14 сентября:", "Каталог удалён."]
        )
        self.assertEqual([row[0] for row in checks(swapped)], ["conflict", "conflict"])

    def test_labelled_stages_and_table_dates_stay_local(self):
        table = "Работа | Плановая дата\nУстановить скульптуру | 12.02.2031\nСнять скульптуру | 15.02.2031"
        headers = [
            "Монтаж - 12.02.2031",
            "Установить скульптуру.",
            "Демонтаж - 15.02.2031",
            "Снять скульптуру.",
        ]
        for plan in (headers, table):
            for first, last, expected in (
                ("снята", "установлена", []),
                ("установлена", "снята", ["conflict", "conflict"]),
            ):
                rows = f"Дата выполнения | Работа\n15.02.2031 | Скульптура {first}\n12.02.2031 | Скульптура {last}"
                with self.subTest(plan=plan, rows=rows):
                    result = audit(plan, rows)
                    self.assertEqual(
                        [c[0] for c in checks(result) if c[0] != "covered"], expected
                    )
        result = audit(
            headers, ["12.02.2031:", "Скульптура установлена.", "Скульптура снята."]
        )
        one, two = extract(result.documents["report"])
        self.assertIsNotNone(one.day)
        self.assertIsNone(two.day)
        self.assertEqual(two.refs, ("report:3",))

    def test_chronology_uses_dated_actions_not_the_order_of_fragments(self):
        plan = "Осмотреть постамент, затем измерить постамент."
        for day, expected in ((2, "covered"), (8, "conflict"), (6, "manual")):
            reports = [f"Постамент осмотрен {day} марта.", "Постамент измерен 6 марта."]
            for rows in (reports, reports[::-1]):
                with self.subTest(rows=rows):
                    result = audit(plan, rows)
                    (comparison,) = checks(result)
                    self.assertEqual(comparison[0], expected)
                    self.assertCountEqual(comparison[2:], ["report:1", "report:2"])
                    for row in rows:
                        self.assertIn(
                            f"«{row.rstrip('.')}»", result.comparisons[0]["explanation"]
                        )


class LocalEvidenceTests(unittest.TestCase):
    def test_completion_applies_to_the_subject_before_the_status(self):
        for prefix in ("", "Задание № Н-358. "):
            title = prefix + "Калибровка тензометра"
            for ending, verdict in (
                ("завершена, отгрузка частичная.", "covered"),
                ("выполнена на 100 процентов.", "covered"),
                ("начата и завершена.", "covered"),
                ("выполнена на 83 процента.", "manual"),
                ("начата.", "manual"),
            ):
                with self.subTest(prefix=prefix, ending=ending):
                    self.assertEqual(
                        checks(audit(title + ".", title + " " + ending)),
                        [(verdict, "specification:1", "report:1")],
                    )
            for report in (
                "Схема калибровки тензометра завершена.",
                "Калибровка тензометра начата, отгрузка завершена.",
            ):
                self.assertNotIn(
                    "covered",
                    [c[0] for c in checks(audit(title + ".", prefix + report))],
                )

    def test_anaphora_requires_one_finished_export_and_its_own_format(self):
        requirement = "Экспортировать показания в формате GPKG."
        result = "Модуль экспорта показаний реализован."
        for value, verdict in (("GPKG", "covered"), ("KML", "conflict")):
            clause = f"Он формирует файл в формате {value}."
            for report in (
                [result, clause],
                [result + " " + clause],
                [result, "Он формирует", f"файл в формате {value}."],
            ):
                with self.subTest(report=report):
                    audited = audit(requirement, report)
                    self.assertEqual(
                        checks(audited),
                        [
                            (
                                verdict,
                                "specification:1",
                                *(f"report:{n + 1}" for n in range(len(report))),
                            )
                        ],
                    )
        continuation = "Он формирует файл в формате KML."
        for rows in (
            [result, "Этот модуль формирует файл в формате KML."],
            ["Модуль экспорта реализован.", "Он формирует файл в формате KML."],
            ["Выгрузка показаний выполнена.", "Она формирует файл в формате KML."],
        ):
            self.assertEqual(
                checks(audit(requirement, rows)),
                [("conflict", "specification:1", "report:1", "report:2")],
            )
        for report in (
            [result, "Файл с маршрутами в формате KML."],
            [result, "Включён другой процесс.", continuation],
            [result, "Модуль экспорта маршрутов реализован.", continuation],
            [continuation, result],
            ["Модуль экспорта показаний не реализован.", continuation],
            ["План экспорта показаний.", continuation],
            [result, "Он не формирует файл в формате KML."],
            ["Реализован экспорт показаний, файл с маршрутами в формате KML."],
            ["Экспорт маршрутов выполнен в формате KML."],
            ["Выгрузка показаний выполнена.", "Файл с маршрутами в формате KML."],
        ):
            with self.subTest(report=report):
                self.assertFalse(checks(audit(requirement, report)))

    def test_privilege_granted_in_same_task_across_fragments(self):
        prefix = "Задание № Л-812. "
        request = prefix + "Доступ к расписанию только для чтения."
        context = prefix + "Доступ к расписанию предоставлен."
        for restriction in (
            [prefix + "Предоставить доступ к расписанию.", "Редактирование запрещено."],
            [prefix + "Предоставить доступ к расписанию только", "для чтения."],
        ):
            with self.subTest(restriction=restriction):
                result = audit(
                    restriction, [context, "Право на редактирование выдано."]
                )
                self.assertEqual(
                    checks(result),
                    [
                        (
                            "conflict",
                            "specification:1",
                            "specification:2",
                            "report:1",
                            "report:2",
                        )
                    ],
                )
        for rows in (
            [context, "Выдано право редактирования."],
            [prefix + "Доступ к расписанию открыт.", "Право редактирования выдано."],
            [prefix + "Открыт доступ к расписанию на чтение и редактирование."],
            [context, "Выданы права на чтение и редактирование."],
            [context, "С правами чтения и редактирования."],
            [context + " Редактирование разрешено."],
            [context, "Выдано право", "на редактирование."],
            [prefix + "Выдан доступ к расписанию с правом", "редактирования."],
            [prefix + "Разрешено редактирование расписания."],
        ):
            with self.subTest(rows=rows):
                result = audit(request, rows)
                self.assertEqual(
                    checks(result),
                    [
                        (
                            "conflict",
                            "specification:1",
                            *(f"report:{n + 1}" for n in range(len(rows))),
                        )
                    ],
                )
                self.assertIn("редактирован", result.findings[0]["explanation"].lower())
        for rows in (
            [prefix + "Выдан доступ к каталогу с правом редактирования."],
            [context, "Выдано право редактирования каталога."],
            [context, "В каталоге выдано право редактирования."],
            [context, "Выдано право на редактирование", "не было."],
            [context, "Право редактирования не выдано."],
            [context, "Редактирование запрещено."],
            [context, "Запрещено редактирование."],
            [context, "Задание № Л-821. Редактирование разрешено."],
            [
                context,
                "Доступ к каталогу предоставлен.",
                "Выдано право редактирования.",
            ],
        ):
            with self.subTest(rows=rows):
                self.assertNotIn(
                    "conflict", [c[0] for c in checks(audit(request, rows))]
                )

    def test_a_status_with_its_own_subject_does_not_modify_a_neighbor(self):
        requirement = "Проверить вентилятор."
        good = "Вентилятор проверен."
        unrelated = "Статус: тент не установлен."
        for rows in (
            [good, unrelated, "Редуктор проверен."],
            [unrelated, good],
            [good, "Редуктор проверен.", unrelated],
        ):
            with self.subTest(rows=rows):
                result = audit(requirement, rows)
                self.assertEqual(
                    checks(result),
                    [("covered", "specification:1", f"report:{rows.index(good) + 1}")],
                )
                self.assertFalse(result.findings)
        for note in ("Статус: вентилятор не проверен.", "Статус: не выполнено."):
            result = audit(requirement, [good, note])
            self.assertEqual([row[0] for row in checks(result)], ["conflict"])
            self.assertIn("report:2", result.findings[0]["sources"])

    def test_access_mode_and_excluded_permission_are_distinct(self):
        prefix = "Задача № 613. "
        plan = prefix + "Доступ к справочнику только для чтения."
        for mode, conflict in (
            ("Выдан доступ к справочнику без права редактирования.", False),
            ("Право редактирования справочника не предоставлено.", False),
            ("Выдан доступ к справочнику с правом редактирования.", True),
            ("Выдано право редактирования справочника.", True),
        ):
            with self.subTest(mode=mode):
                result = audit(plan, prefix + mode)
                self.assertEqual(
                    any(row[0] == "conflict" for row in checks(result)), conflict
                )

    def test_directions_require_the_complete_destination(self):
        plan = "Задание № 36. Установить знак. Стрелка налево к старому причалу."
        for clause, conflict in (
            ("налево к причалу в бухте", False),
            ("влево к старому причалу", False),
            ("направо к старому причалу", True),
        ):
            other = "направо к старому маяку"
            for parts in ((other, clause), (clause, other)):
                with self.subTest(parts=parts):
                    result = audit(
                        plan,
                        "Задание № 36. Знак установлен. Стрелка "
                        + ", ".join(parts)
                        + ".",
                    )
                    self.assertEqual(
                        any(row[0] == "conflict" for row in checks(result)), conflict
                    )
                    if conflict:
                        self.assertIn(
                            "старому причалу", result.findings[0]["explanation"]
                        )

    def test_format_comes_from_the_export_not_the_next_artifact(self):
        plan = "Экспортировать измерения в формате JSON."
        for actual, unrelated, bad in (
            ("в JSON", "XML", False),
            ("в формате XML", "JSON", True),
        ):
            export = f"Измерения экспортированы {actual}."
            other = f"Файл с эскизами в формате {unrelated}."
            for rows in ([export, other], [other, export]):
                with self.subTest(rows=rows):
                    result = audit(plan, rows)
                    self.assertEqual(
                        any(row[0] == "conflict" for row in checks(result)), bad
                    )
                    self.assertTrue(checks(result))
                    self.assertTrue(
                        all(
                            row[2:] == (f"report:{rows.index(export) + 1}",)
                            for row in checks(result)
                        )
                    )

    def test_title_instruction_and_future_do_not_establish_completion(self):
        for plan, report in (
            ("Проверить вентилятор.", "Проверить вентилятор."),
            ("Проверить вентилятор.", "Схема проверки вентилятора готова."),
            ("Проверить вентилятор.", "План проверки вентилятора завершён."),
            (
                "Проверить вентилятор.",
                "Составление схемы проверки вентилятора завершено.",
            ),
            ("Проверить вентилятор.", "Проверка вентилятора."),
            ("Измерить нагрузку.", "Измерение нагрузки."),
            ("Заменить пружины.", "Пружины заменят."),
            (
                "Экспортировать протокол в формате XML.",
                "Экспортировать протокол в формате XML.",
            ),
        ):
            with self.subTest(report=report):
                result = audit(plan, report)
                self.assertFalse(checks(result))
                self.assertFalse(result.findings)
        for report in (
            "Вентилятор проверен.",
            "Проверка вентилятора завершена.",
            "Вентилятор проверили.",
        ):
            with self.subTest(report=report):
                self.assertEqual(
                    checks(audit("Проверить вентилятор.", report)),
                    [("covered", "specification:1", "report:1")],
                )

    def test_status_column_can_supply_the_outcome_of_a_nominal_row(self):
        plan = "Проверить вентилятор."
        for status, verdict in (("Выполнено", "covered"), ("Не выполнено", "conflict")):
            result = audit(plan, "Работа | Статус\nПроверка вентилятора | " + status)
            self.assertEqual(checks(result), [(verdict, "specification:1", "report:1")])

    def test_actual_subject_mention_precedes_an_unrelated_verb_match(self):
        plan = "Проверить шпиндель и осмотреть маховик."
        note = "Шпиндель находится в цехе."
        rows = ["Маховик осмотрен.", "Проверены барабаны.", note]
        for report in (rows, rows[::-1]):
            result = audit(plan, report)
            self.assertEqual(
                checks(result),
                [("manual", "specification:1", f"report:{report.index(note) + 1}")],
            )
            self.assertIn(note.rstrip("."), result.findings[0]["explanation"])
            self.assertNotIn("барабаны", result.findings[0]["explanation"])


class TransferEvidenceTests(unittest.TestCase):
    def test_supplier_is_determined_by_declarations_in_either_order(self):
        parties = ["Заказчик - архив.", "Исполнитель - типография."]
        for roles in (parties, parties[::-1]):
            for actor in ("Архив", "Заказчик", "Типография", "Исполнитель", "Кафедра"):
                request = f"{actor} предоставит пять рулонов."
                with self.subTest(roles=roles, actor=actor):
                    missing = audit([*roles, request], "Рулоны проверены.")
                    done = audit([*roles, request], "Пять рулонов переданы.")
                    if actor in ("Типография", "Исполнитель"):
                        self.assertEqual([c[0] for c in checks(missing)], ["manual"])
                        self.assertEqual([c[0] for c in checks(done)], ["covered"])
                        if actor == "Типография":
                            self.assertIn(
                                f"specification:{roles.index(parties[1]) + 1}",
                                checks(done)[0],
                            )
                    else:
                        self.assertFalse(checks(missing, "task_missing"))
                        self.assertFalse(checks(done))

    def test_unquantified_delivery_still_requires_performance(self):
        for actor in ("Исполнитель", "Издательство"):
            request = ["Исполнитель: издательство.", f"{actor} предоставит гранки."]
            self.assertEqual(
                [c[0] for c in checks(audit(request, "Гранки проверены."))], ["manual"]
            )
            self.assertEqual(
                [c[0] for c in checks(audit(request, "Гранки переданы."))], ["covered"]
            )
        self.assertFalse(
            checks(
                audit(
                    ["Заказчик: издательство.", "Издательство предоставит гранки."],
                    "Гранки проверены.",
                )
            )
        )

    def test_receipt_is_evidence_even_when_the_recipient_is_unspecified(self):
        plan = "После очистки предоставить восемь оттисков SVG."
        ready = "Оттиски сохранены в SVG."
        for transfer, verdict, reason in (
            ("Переданы 8 файлов.", "covered", "передач"),
            ("Переданы 3 файла.", "manual", "количеств"),
            ("Архивист получил восемь файлов.", "manual", "получени"),
            ("Архивист не получил восемь файлов.", "manual", "отрица"),
        ):
            with self.subTest(transfer=transfer):
                result = audit(plan, [ready, transfer])
                self.assertEqual(
                    checks(result),
                    [(verdict, "specification:1", "report:1", "report:2")],
                )
                message = result.comparisons[0]["explanation"]
                self.assertIn(reason, message.lower())
                self.assertIn(transfer.rstrip("."), message)
        self.assertEqual(
            checks(audit(plan, ready)), [("manual", "specification:1", "report:1")]
        )
        self.assertNotIn(
            "covered",
            [c[0] for c in checks(audit(plan, ["Переданы 8 файлов.", ready]))],
        )
