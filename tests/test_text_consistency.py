import unittest

from auditor.documents import Document, Fragment
from auditor.rules import Result
from auditor.rules_narrative import check_narrative, extract
from auditor.rules_tasks import check_tasks
from auditor.rules_tasks_extract import read_works


def audit(plan, report, application=None):
    docs = {}
    for role, lines in (
        ("specification", plan),
        ("report", report),
        ("application", application),
    ):
        if lines is None:
            continue
        if isinstance(lines, str):
            lines = [lines]
        parts = [Fragment(f"{role}:{n}", role, text) for n, text in enumerate(lines, 1)]
        docs[role] = Document(role, role, parts)
    result = Result(docs)
    check_tasks(result, docs)
    check_narrative(result, None, docs)
    return result


def checks(result, code="task_scope"):
    return [
        (item["verdict"], item["source"], *item["evidence"])
        for item in result.comparisons
        if item["code"] == code
    ]


class DocumentHeadingTests(unittest.TestCase):
    def test_wrapped_heading_and_following_job_have_separate_roles(self):
        result = audit(
            None,
            "Звонок не проверен.",
            "Заявка на обслуживание\n№ М-24 от 10.02.2031\nПроверить звонок.",
        )
        parsed = read_works(result.documents["application"])
        self.assertEqual([item.value for item in parsed.applications], ["м-24"])
        self.assertEqual(
            [work.description for work in parsed.works], ["проверить звонок"]
        )
        self.assertEqual(checks(result), [("conflict", "application:1", "report:1")])

    def test_isolated_dated_number_is_not_a_job_in_either_document(self):
        for header in (
            "№ ОП_27/5 от 17.04.2029",
            "№318-Л от 2030-02-11.",
            "№ Д.72 от 9 сентября 2028 года",
            "№ 405 от 6 мая 2029 г.",
            "№ В‑057 от 19\u00a0января\u00a02030\u00a0г.",
        ):
            with self.subTest(header=header):
                result = audit(
                    [header, "Измерить толщину мембраны."],
                    [header, "Толщина мембраны измерена."],
                )
                self.assertEqual(
                    checks(result), [("covered", "specification:2", "report:2")]
                )
                for doc in result.documents.values():
                    (work,) = read_works(doc).works
                    self.assertFalse(work.number)
                    self.assertFalse(work.completed)

    def test_a_reference_does_not_consume_the_following_requirement(self):
        for separator in (". ", " - ", "; ", ": ", "\n", "   ", "\t"):
            with self.subTest(separator=separator):
                result = audit(
                    "№ О-91 от 12.03.2031" + separator + "Проверить дорожку.",
                    "Дорожка не проверена.",
                )
                self.assertEqual(
                    checks(result), [("conflict", "specification:1", "report:1")]
                )
                (work,) = read_works(result.documents["specification"]).works
                self.assertFalse(work.number)
                self.assertEqual(work.description, "проверить дорожку")

    def test_an_explicit_task_retains_its_own_number_and_deadline(self):
        for prefix in (
            "№ К-88",
            "№ К-88.",
            "Задача № К-88 от 03.02.2029.",
            "Номер задачи: К-88.",
        ):
            with self.subTest(prefix=prefix):
                result = audit(
                    f"{prefix} До 18.02.2029 проверить шестерню.",
                    "Задача № К-88. Шестерня проверена 19.02.2029.",
                )
                (work,) = read_works(result.documents["specification"]).works
                self.assertEqual(
                    (work.number.value, work.description),
                    ("к-88", "проверить шестерню"),
                )
                self.assertEqual(
                    checks(result, "task_deadline"),
                    [("conflict", "specification:1", "report:1")],
                )

    def test_reference_task_and_order_numbers_play_different_roles(self):
        result = audit(
            "№ 604 от 30.05.2032: Задача № П-31. Проверить заказ № С-84.",
            "№ 711 от 01.06.2032: Задача № П-31. Заказ № С-48 проверен.",
        )
        self.assertEqual(checks(result), [("manual", "specification:1", "report:1")])
        for role, order in (("specification", "с-84"), ("report", "с-48")):
            (work,) = read_works(result.documents[role]).works
            self.assertEqual(work.number.value, "п-31")
            self.assertEqual(work.codes, {order})

    def test_a_wrapped_title_keeps_the_request_number(self):
        title, header = "Заявка на ремонт", "№ 8 от 02.03.2032"
        for application, refs in (
            (title + "\n" + header, ("application:1",)),
            ([title, header], ("application:1", "application:2")),
        ):
            for number, verdict in (("68", "conflict"), ("8", "covered")):
                with self.subTest(application=application, number=number):
                    result = audit(None, f"По заявке № {number}.", application)
                    self.assertEqual(
                        checks(result, "application_ref"),
                        [(verdict, *refs, "report:1")],
                    )
                    self.assertFalse(read_works(result.documents["application"]).works)

    def test_title_does_not_hide_a_separate_required_task(self):
        result = audit(
            None,
            "Задача № 17. Шнур измерен.",
            [
                "Заявка на настройку",
                "№ Л-61 от 05.03.2031",
                "Задача № 17. Измерить шнур.",
                "Задача № 29. Проверить изоляцию.",
            ],
        )
        self.assertEqual(
            checks(result, "task_missing"), [("missing", "application:4", "report:1")]
        )
        self.assertFalse(any("application:2" in row[1:] for row in checks(result)))
        other = audit(
            None, "По заявке № 27.", ["Заявка по договору", "№ 28 от 12.08.2031"]
        )
        self.assertEqual(checks(other, "application_ref"), [])

    def test_dated_heading_does_not_mask_real_numbered_and_tabular_jobs(self):
        result = audit(
            [
                "№ Б-29 от 21.01.2031",
                "№ Б-29. Проверить муфту.",
                "Крайний срок: 12.03.2031.",
            ],
            "Номер задачи | Работа | Дата выполнения\nБ-29 | Муфта проверена | 13.03.2031",
            "Заявка на обслуживание № Б-29 от 21.01.2031",
        )
        self.assertEqual(checks(result, "task_duplicate"), [])
        self.assertEqual(
            checks(result, "task_deadline"),
            [("conflict", "specification:3", "report:1")],
        )
        self.assertEqual(
            [x.value for x in read_works(result.documents["application"]).applications],
            ["б-29"],
        )

    def test_preposition_in_real_work_and_reference_number_survive(self):
        result = audit(
            "№ 53. Очистить желоб от налёта до 26.08.2030.",
            [
                "По заявке № ИН/85 от 15.07.2030",
                "№ 53. Желоб от налёта очищен. Дата выполнения 25.08.2030.",
            ],
            "Заявка № ИН/58 от 15.07.2030",
        )
        self.assertEqual(
            checks(result, "application_ref"),
            [("conflict", "application:1", "report:1")],
        )
        self.assertEqual(
            checks(result, "task_deadline"),
            [("covered", "specification:1", "report:2")],
        )
        (work,) = read_works(result.documents["specification"]).works
        self.assertEqual(work.description, "очистить желоб от налета")


class WorkAnchorTests(unittest.TestCase):
    def test_equal_counts_do_not_link_different_subjects(self):
        for quantity in ("14", "четырнадцать", "26"):
            plan = [
                "Позиция 1. Установить 14 антенн связи.",
                f"Позиция 2. Изготовить {quantity} плакатов.",
            ]
            for order in (plan, plan[::-1]):
                for report in (
                    ["На крыше установлены 14 антенн.", "Проверена опора."],
                    ["Проверена опора.", "Установлены четырнадцать антенн на крыше."],
                ):
                    with self.subTest(order=order, report=report):
                        result = audit(order, report)
                        target = f"specification:{order.index(plan[1]) + 1}"
                        (row,) = checks(result, "task_missing")
                        self.assertEqual(row[:2], ("missing", target))
                        self.assertFalse(any(c[1] == target for c in checks(result)))

    def test_shared_subject_with_a_different_or_unknown_action_needs_review(self):
        plan = "Позиция 8. Изготовить 23 флажка."
        for text in ("Флажки проверены.", "Флажки на складе."):
            with self.subTest(text=text):
                result = audit(plan, ["Проверены 23 стойки.", text])
                self.assertEqual(checks(result, "task_missing"), [])
                self.assertEqual(
                    checks(result), [("manual", "specification:1", "report:2")]
                )
        for report in (
            ["Изготовлено 23 флажка.", "Проверены 23 стойки."],
            ["Проверены 23 стойки.", "Изготовлено 23 флажка."],
        ):
            with self.subTest(report=report):
                result = audit(plan, report)
                self.assertFalse(result.findings)
                self.assertEqual([row[0] for row in checks(result)], ["covered"])


class StageTests(unittest.TestCase):
    def test_future_plural_does_not_count_as_a_short_passive(self):
        for line in ("Механизмы запустят.", "Пружины заменят.", "Кабели подсоединят."):
            with self.subTest(line=line):
                result = audit(None, line)
                self.assertFalse(extract(result.documents["report"]))

    def test_short_passive_does_not_make_another_stage_ambiguous(self):
        plan = "Установить козырёк 5 июля. Снять козырёк 9 июля."
        good = audit(plan, "Козырёк снят 9 июля. Козырёк установлен 5 июля.")
        self.assertFalse(good.findings)
        bad = audit(plan, "Козырёк снят 5 июля. Козырёк установлен 9 июля.")
        self.assertEqual([row[0] for row in checks(bad)], ["conflict", "conflict"])

    def test_fronted_time_phrase_still_belongs_to_the_same_stage(self):
        plan = ["Установить антенну в среду.", "Демонтировать антенну в пятницу."]
        first, second = (
            "В среду антенна установлена.",
            "В пятницу антенна демонтирована.",
        )
        self.assertFalse(audit(plan, [second, first]).findings)
        repeated = audit(plan, ["В пятницу антенна установлена.", first])
        self.assertIn(("conflict", "specification:2", "report:1"), checks(repeated))

    def test_an_independent_later_stage_does_not_contradict_earlier_work(self):
        create = "Создать каталог 16.03.2033."
        remove = "Удалить каталог 20.03.2033."
        done = "Каталог создан 16 марта 2033 года."
        undone = "Каталог удалён 20 марта 2033 года."
        for plan in ([create], [create, remove], [remove, create]):
            for report in ([done, undone], [undone, done]):
                with self.subTest(plan=plan, report=report):
                    result = audit(plan, report)
                    self.assertFalse(result.findings)
                    self.assertEqual(len(checks(result)), len(plan))

    def test_repeated_operation_does_not_cover_the_reverse_stage(self):
        for first, last in (("9 ноября", "17 ноября"), ("в субботу", "в воскресенье")):
            plan = [f"Установить стеллаж {first}.", f"Демонтировать стеллаж {last}."]
            good = f"Стеллаж установлен {first}."
            again = f"Стеллаж установлен {last}."
            correct = f"Стеллаж демонтирован {last}."
            for report in ([again, good], [good, again]):
                with self.subTest(report=report):
                    result = audit(plan, report)
                    (conflict,) = result.findings
                    self.assertEqual(conflict["type"], "conflict")
                    self.assertEqual(
                        conflict["sources"],
                        ["specification:2", f"report:{report.index(again) + 1}"],
                    )
                    self.assertIn(last, conflict["explanation"])
                    self.assertFalse(audit(plan, [correct, good]).findings)

    def test_wrong_order_in_time_and_same_day_denial_are_real_conflicts(self):
        plan = ["Установить парус 3 июня.", "Демонтировать парус 8 июня."]
        swapped = audit(
            plan, ["Парус демонтирован 3 июня.", "Парус установлен 8 июня."]
        )
        self.assertCountEqual(
            checks(swapped),
            [
                ("conflict", "specification:1", "report:1"),
                ("conflict", "specification:2", "report:2"),
            ],
        )
        denied = audit(
            plan[0], ["Парус установлен 3 июня.", "Парус не установлен 3 июня."]
        )
        self.assertIn(("conflict", "specification:1", "report:2"), checks(denied))


class CoordinatedWorkTests(unittest.TestCase):
    def test_shared_subject_needs_agreement_and_no_contrary_evidence(self):
        request = "Измерить глубиномер и проверить глубиномер."
        mismatch = audit(request, "Глубиномер измерен и проверена.")
        self.assertEqual(checks(mismatch), [("manual", "specification:1", "report:1")])
        for order in (
            ["Глубиномер измерен и проверен.", "Глубиномер не проверен."],
            ["Глубиномер не проверен.", "Глубиномер измерен и проверен."],
        ):
            with self.subTest(order=order):
                result = audit(request, order)
                self.assertEqual(
                    checks(result),
                    [
                        (
                            "conflict",
                            "specification:1",
                            f"report:{order.index('Глубиномер не проверен.') + 1}",
                        )
                    ],
                )

    def test_shared_subject_survives_three_verbs_but_not_a_new_subject(self):
        plan = "Измерить плату, проверить плату и упаковать плату."
        done = audit(plan, "Плата упакована, проверена и измерена.")
        self.assertEqual(checks(done), [("covered", "specification:1", "report:1")])
        self.assertFalse(done.findings)
        denied = audit(plan, "Плата измерена, проверена и не упакована.")
        self.assertEqual(checks(denied), [("conflict", "specification:1", "report:1")])
        other = audit(plan, "Плата измерена, проверена и упаковка выполнена.")
        self.assertEqual(checks(other), [("manual", "specification:1", "report:1")])
        self.assertFalse(checks(other, "task_missing"))

    def test_two_predicates_keep_their_one_subject_and_all_sources(self):
        for request in (
            "Измерить плату и упаковать плату.",
            "Упаковать плату и измерить плату.",
        ):
            for report in (
                "Плата измерена и упакована.",
                "Плата упакована и измерена.",
                ["Плата измерена", "и упакована."],
            ):
                with self.subTest(request=request, report=report):
                    result = audit(request, report)
                    self.assertFalse(result.findings)
                    refs = (
                        ("report:1",)
                        if isinstance(report, str)
                        else ("report:1", "report:2")
                    )
                    self.assertEqual(
                        checks(result), [("covered", "specification:1", *refs)]
                    )

    def test_omitted_and_denied_predicates_are_distinct(self):
        plan = "Измерить пластину и отполировать пластину."
        for report, code, issue in (
            ("Пластина измерена.", "task_missing", "missing"),
            ("Пластина измерена и не отполирована.", "task_scope", "conflict"),
            ("Пластина измерена и частично отполирована.", "task_scope", "manual"),
            ("Пластина измерена и подложка отполирована.", "task_scope", "manual"),
        ):
            with self.subTest(report=report):
                result = audit(plan, report)
                self.assertIn(
                    (issue, "specification:1", "report:1"), checks(result, code)
                )
                self.assertFalse(any(row[0] == "covered" for row in checks(result)))

    def test_unmatched_subject_with_a_compatible_predicate_is_reviewed(self):
        plan = "Проверить мотор и окрасить решётку."
        for action in ("Ограда окрашена.", "Ограда покрашена."):
            for report in ([action, "Мотор проверен."], ["Мотор проверен.", action]):
                with self.subTest(report=report):
                    result = audit(plan, report)
                    self.assertEqual(checks(result, "task_missing"), [])
                    self.assertEqual(
                        checks(result),
                        [
                            (
                                "manual",
                                "specification:1",
                                f"report:{report.index(action) + 1}",
                            )
                        ],
                    )
                    self.assertIn("ограда", result.findings[0]["explanation"].lower())
        omitted = audit(plan, ["Мотор проверен.", "Цепь установлена."])
        self.assertEqual(
            checks(omitted, "task_missing"),
            [("missing", "specification:1", "report:1")],
        )

    def test_one_checked_action_for_the_whole_enumeration(self):
        for request, report in (
            ("Проверить клапан и пружину.", "Клапан и пружина проверены."),
            ("Измерить длину и ширину здания.", "Ширина здания и длина измерены."),
            (
                "Проверить корпус и крепления корпуса.",
                "Корпус и крепления корпуса проверены.",
            ),
        ):
            with self.subTest(report=report):
                result = audit(request, report)
                self.assertEqual(
                    checks(result), [("covered", "specification:1", "report:1")]
                )
                self.assertFalse(result.findings)

    def test_incomplete_or_disputed_enumeration_stays_open(self):
        request = "Проверить клапан и пружину."
        for report, code, issue in (
            ("Клапан проверен.", "task_missing", "missing"),
            ("Клапан смазан, пружина проверена.", "task_scope", "manual"),
            ("Клапан проверен, пружина не проверена.", "task_scope", "conflict"),
            ("Клапан и пружина не проверены.", "task_scope", "conflict"),
        ):
            with self.subTest(report=report):
                result = audit(request, report)
                self.assertIn(
                    (issue, "specification:1", "report:1"), checks(result, code)
                )
                self.assertNotIn("covered", [row[0] for row in checks(result)])

    def test_only_the_disputed_sentence_loses_coverage(self):
        result = audit(
            "Проверить фильтр и корпус. Измерить давление.",
            "Фильтр проверен. Давление измерено.",
        )
        self.assertEqual(
            checks(result, "task_missing"), [("missing", "specification:1", "report:1")]
        )
        self.assertEqual(checks(result), [("covered", "specification:1", "report:1")])
        self.assertIn(
            "давление",
            next(
                row["explanation"]
                for row in result.comparisons
                if row["code"] == "task_scope"
            ),
        )

    def test_denial_of_a_different_code_cannot_follow_the_pronoun(self):
        result = audit(
            "Собрать 17 парусов ZX8 и передать их в клуб.",
            ["Собрано семнадцать парусов ZX8.", "Паруса ZX9 в клуб не переданы."],
        )
        self.assertNotIn("conflict", [row[0] for row in checks(result)])

    def test_recipient_mention_is_not_proof_of_absence_or_delivery(self):
        plan = "Собрать 17 парусов и передать их в клуб."
        ready = "Собрано семнадцать парусов."
        result = audit(plan, [ready, "Снаряжение принято клубом."])
        self.assertEqual(checks(result, "task_missing"), [])
        self.assertEqual(checks(result), [("manual", "specification:1", "report:2")])
        omitted = audit(plan, [ready, "Инструмент возвращён мастеру."])
        self.assertEqual(
            checks(omitted, "task_missing"),
            [("missing", "specification:1", "report:1")],
        )
        denied = audit(plan, [ready, "Паруса в клуб не переданы."])
        self.assertEqual(checks(denied), [("conflict", "specification:1", "report:2")])


class SourceTests(unittest.TestCase):
    def test_a_component_is_not_just_an_extra_modifier(self):
        for request, report in (
            ("Проверить клапан.", "Проверены крепления клапана."),
            ("Собрать стойки.", "Собраны фиксаторы для стоек."),
        ):
            with self.subTest(report=report):
                result = audit(request, report)
                self.assertEqual(
                    checks(result), [("manual", "specification:1", "report:1")]
                )
                self.assertNotIn("specification:1", result.reviewed)

    def test_conflict_cites_original_not_a_repeated_number(self):
        result = audit(
            "Приложение к заявке № С/24.",
            "Заявка № С/42.",
            "Заявка на покос травы № С/24.",
        )
        self.assertEqual(
            checks(result, "application_ref"),
            [("conflict", "application:1", "report:1")],
        )

    def test_additional_detail_does_not_duplicate_a_confirmed_check(self):
        result = audit(
            ["Проверить корпус.", "Собрать стойки.", "Измерить зазоры."],
            [
                "Проверен новый корпус.",
                "Собраны опорные стойки.",
                "Измерены торцевые зазоры.",
            ],
        )
        self.assertEqual([row[0] for row in checks(result)], ["covered"] * 3)
        unresolved = audit("Собрать опорные стойки.", "Собраны стойки.")
        self.assertEqual(
            checks(unresolved), [("manual", "specification:1", "report:1")]
        )
        self.assertNotIn("specification:1", unresolved.reviewed)

    def test_a_common_report_fragment_keeps_the_two_grounds_distinct(self):
        result = audit(
            ["Проверить пропускные клапаны.", "Собрать узкие стойки."],
            "Проверены выпускные клапаны. Собраны широкие стойки.",
        )
        (finding,) = result.findings
        self.assertEqual(
            set(finding["sources"]), {"specification:1", "specification:2", "report:1"}
        )
        for text in (
            "пропускные клапаны",
            "выпускные клапаны",
            "узкие стойки",
            "широкие стойки",
        ):
            self.assertIn(text, finding["explanation"])

    def test_one_uncertainty_lists_all_alternatives_and_their_sources(self):
        result = audit(
            "Проверить зеленые стойки.",
            ["Проверены левые стойки.", "Проверены правые стойки.", "Собраны рамы."],
        )
        self.assertEqual(
            checks(result), [("manual", "specification:1", "report:1", "report:2")]
        )
        (finding,) = result.findings
        self.assertIn("левые стойки", finding["explanation"])
        self.assertIn("правые стойки", finding["explanation"])
        self.assertNotIn("рамы", finding["explanation"])

    def test_application_header_and_annex_are_independent_sources(self):
        for number, verdict in (("И-64/3", "covered"), ("И-64/5", "conflict")):
            with self.subTest(number=number):
                result = audit(
                    "Приложение к заявке № И-64/3",
                    "Основание - заявка № И-64/3.",
                    f"Заявка на благоустройство набережной № {number}",
                )
                self.assertEqual(
                    checks(result, "application_ref"),
                    [(verdict, "application:1", "specification:1", "report:1")],
                )

    def test_plan_disagreement_is_not_overridden_by_the_report(self):
        for report in ("Заявка № А-77.", None):
            with self.subTest(report=report):
                result = audit("По заявке № А-76.", report, "Заявка № А-77.")
                (record,) = checks(result, "application_ref")
                self.assertEqual(
                    record[:3], ("conflict", "application:1", "specification:1")
                )
        self.assertEqual(
            checks(audit("Заявка № А-77.", None, "Заявка № А-77."), "application_ref"),
            [],
        )

    def test_subordinate_contract_number_is_not_a_request_number(self):
        result = audit(None, "Заявка № Л-13.", "Заявка по договору № Л-13.")
        self.assertEqual(checks(result, "application_ref"), [])

    def test_clock_time_and_unrelated_quotes_have_their_own_sources(self):
        result = audit(
            ["Проверить пропускные клапаны.", "Собрать узкие стойки."],
            [
                "С 13:47 до 14:36 проверены выпускные клапаны.",
                "Собраны широкие стойки.",
            ],
        )
        self.assertCountEqual(
            checks(result),
            [
                ("manual", "specification:1", "report:1"),
                ("manual", "specification:2", "report:2"),
            ],
        )
        by_source = {
            item["sources"][0]: item["explanation"] for item in result.findings
        }
        self.assertIn("13:47", by_source["specification:1"])
        self.assertIn("стойки", by_source["specification:2"])

    def test_initials_and_surname_are_part_of_the_handover(self):
        plan = "Передать регистратор Ф. О. Орехову."
        good = audit(plan, "Регистратор передан Ф.О. Орехову.")
        self.assertEqual(checks(good), [("covered", "specification:1", "report:1")])
        for name in ("Ф. А. Титову", "О. Ф. Орехову"):
            with self.subTest(name=name):
                result = audit(plan, f"Регистратор передан {name}.")
                self.assertEqual(
                    checks(result), [("manual", "specification:1", "report:1")]
                )
                self.assertIn("Орехову", result.findings[0]["explanation"])
                self.assertIn(name, result.findings[0]["explanation"])


class QuantityTests(unittest.TestCase):
    def test_conflicting_counts_for_one_noun_are_not_confirmation(self):
        result = audit(
            "Задача № 57. Проверить 12 кабелей.",
            "Задача № 57. Проверены 12 кабелей и 11 кабелей.",
        )
        self.assertEqual(checks(result), [("manual", "specification:1", "report:1")])

    def test_another_operation_cannot_fill_in_a_missing_quantity(self):
        result = audit(
            "Задача № 17. Собрать семнадцать макетов.",
            "Задача № 17. Макеты собраны. Отправлены семнадцать макетов.",
        )
        self.assertEqual(checks(result), [("manual", "specification:1", "report:1")])

    def test_quantity_survives_modifiers_and_notation(self):
        for requested, reported in (
            ("тринадцать медных жетонов", "13 жетонов"),
            ("27 парусных катеров", "двадцать семь катеров"),
            ("восемь полевых кухонь", "восемь кухонь"),
            ("пятнадцать круглых плоских зеркал", "пятнадцать зеркал"),
        ):
            with self.subTest(requested=requested):
                result = audit(
                    f"Задача № Ж-41. Подготовить {requested}.",
                    f"Задача № Ж-41. Подготовлены {reported}.",
                )
                self.assertEqual(
                    checks(result), [("covered", "specification:1", "report:1")]
                )

    def test_explanation_distinguishes_object_and_value(self):
        plan = "Задача № 35. Проверить двенадцать тубусов."
        for report, reason in (
            ("11 тубусов", "количеств"),
            ("двенадцать футляров для тубусов", "предмет"),
            ("двенадцать стеклянных цилиндров", "предмет"),
            ("тубусы", "количеств"),
        ):
            with self.subTest(report=report):
                result = audit(plan, f"Задача № 35. Проверены {report}.")
                self.assertEqual(
                    checks(result), [("manual", "specification:1", "report:1")]
                )
                self.assertIn(reason, result.findings[0]["explanation"].lower())

    def test_numbers_cannot_be_reassigned_to_other_nouns(self):
        plan = "Задача № 61. Подготовить семь катушек и одиннадцать втулок."
        result = audit(plan, "Задача № 61. Подготовлены 11 катушек и 7 втулок.")
        self.assertEqual(checks(result), [("manual", "specification:1", "report:1")])
        self.assertIn("количеств", result.findings[0]["explanation"].lower())

    def test_unnumbered_quantity_with_a_real_difference(self):
        for actual, expected in ((19, "covered"), (18, "manual")):
            with self.subTest(actual=actual):
                result = audit(
                    "Изготовить девятнадцать рулонов.", f"Изготовлено {actual} рулонов."
                )
                self.assertEqual(
                    checks(result), [(expected, "specification:1", "report:1")]
                )


class HandoverTests(unittest.TestCase):
    def test_recipient_can_follow_a_counted_handover(self):
        for statement in (
            "Заказчику переданы 6 пропусков.",
            "6 пропусков переданы заказчику.",
        ):
            result = audit("Передать заказчику 6 пропусков.", statement)
            self.assertEqual(
                checks(result), [("covered", "specification:1", "report:1")]
            )
        other = audit(
            "Передать заказчику 6 пропусков.", "6 пропусков переданы диспетчеру."
        )
        self.assertEqual(checks(other), [("manual", "specification:1", "report:1")])

    def test_a_different_intervening_result_cannot_lend_its_delivery(self):
        result = audit(
            "Передать 13 макетов EPS.",
            [
                "Макеты EPS подготовлены.",
                "Детали сохранены в формате SVG.",
                "Передано 13 файлов.",
            ],
        )
        self.assertEqual(checks(result), [("manual", "specification:1", "report:1")])

    plan = "Предоставить восемнадцать карт глубин."
    ready = "Карты глубин подготовлены."

    def test_only_a_unique_adjacent_digital_result_can_explain_a_file_count(self):
        requirement = "После обработки предоставить 13 панорам TIFF."
        ready = "Панорамы сохранены в формате TIFF."
        handed = "Передано тринадцать файлов."
        result = audit(requirement, [ready, handed])
        self.assertEqual(
            checks(result), [("covered", "specification:1", "report:1", "report:2")]
        )
        for report in (
            [handed, ready],
            [ready, "Передано 13 коробок."],
            ["Панорамы сохранены в SVG.", handed],
            ["Схемы сохранены в формате TIFF.", ready, handed],
            [ready, "Проявка завершена.", handed],
            ["Панорамы не сохранены в TIFF.", handed],
        ):
            with self.subTest(report=report):
                result = audit(requirement, report)
                self.assertEqual([row[0] for row in checks(result)], ["manual"])
        short = audit(requirement, [ready, "Передано 10 файлов."])
        self.assertEqual(
            checks(short), [("manual", "specification:1", "report:1", "report:2")]
        )
        self.assertIn("количеств", short.findings[0]["explanation"].lower())
        missing = audit(requirement, [ready])
        self.assertEqual(checks(missing), [("manual", "specification:1", "report:1")])
        self.assertIn("передач", missing.findings[0]["explanation"].lower())

    def test_customer_supplies_are_not_the_contractor_output(self):
        obligation = "Передать 16 панелей."
        incoming = "Для окраски заказчик должен предоставить 16 панелей."
        for plan in ([incoming, obligation], [obligation, incoming]):
            with self.subTest(plan=plan):
                result = audit(plan, "Панели окрашены.")
                self.assertEqual(
                    checks(result),
                    [
                        (
                            "manual",
                            f"specification:{plan.index(obligation) + 1}",
                            "report:1",
                        )
                    ],
                )
        for line in (
            "Заказчиком переданы 16 панелей.",
            "16 панелей переданы заказчиком.",
            "Заказчик передал 16 панелей.",
        ):
            with self.subTest(line=line):
                result = audit(obligation, line)
                self.assertEqual(
                    checks(result), [("manual", "specification:1", "report:1")]
                )
        outgoing = audit(
            "Передать заказчику 16 панелей.", "Заказчику переданы 16 панелей."
        )
        self.assertEqual(checks(outgoing), [("covered", "specification:1", "report:1")])
        self.assertFalse(audit(incoming, "Панели окрашены.").comparisons)

    def test_receipt_requires_the_recipient_and_the_right_set(self):
        plan = "Передать переводчику два сборника."
        for line, verdict in (
            ("Переводчик получил оба сборника.", "covered"),
            ("Оба сборника получил переводчик.", "covered"),
            ("Переводчик не получил оба сборника.", "conflict"),
            ("Корректор получил оба сборника.", "manual"),
            ("Переводчик получил один сборник.", "manual"),
            ("Переводчик получил два футляра для сборников.", "manual"),
        ):
            with self.subTest(line=line):
                result = audit(plan, ["Выпуск завершён.", line])
                self.assertEqual(
                    checks(result), [(verdict, "specification:1", "report:2")]
                )
                self.assertIn(line.rstrip("."), result.comparisons[0]["explanation"])

    def test_direction_precedes_the_passive_predicate_and_count(self):
        result = audit("Предоставить три книги.", "В библиотеку переданы три книги.")
        self.assertEqual(checks(result), [("covered", "specification:1", "report:1")])

    def test_only_a_linked_handover_confirms_the_result(self):
        for verb in ("Передать", "Предоставить"):
            for lines, evidence in (
                ([self.ready, "Переданы 18 карт."], ("report:1", "report:2")),
                ([self.ready + " Переданы 18 карт."], ("report:1",)),
                (["Переданы 18 карт глубин."], ("report:1",)),
            ):
                with self.subTest(verb=verb, lines=lines):
                    result = audit(f"{verb} восемнадцать карт глубин.", lines)
                    self.assertEqual(
                        checks(result), [("covered", "specification:1", *evidence)]
                    )

    def test_unresolved_delivery_stays_open_with_an_explanation(self):
        for lines, reason in (
            ([self.ready], "передач"),
            ([self.ready, "Передано 16 карт."], "количеств"),
            ([self.ready, "Переданы карты."], "количеств"),
            ([self.ready, "Переданы 18 конвертов для карт."], "предмет"),
            ([self.ready, "Переданы 18 карт течений."], "предмет"),
            ([self.ready, "Студия закрыта.", "Переданы 18 карт."], "предмет"),
            ([self.ready, "Возможно, переданы 18 карт."], "передач"),
        ):
            with self.subTest(lines=lines):
                result = audit(self.plan, lines)
                self.assertEqual([row[0] for row in checks(result)], ["manual"])
                self.assertIn(reason, result.findings[0]["explanation"].lower())
                self.assertNotIn("specification:1", result.reviewed)

    def test_an_unrelated_delivery_does_not_supply_the_count(self):
        result = audit(self.plan, [self.ready, "Восемнадцать папок переданы."])
        self.assertEqual(checks(result), [("manual", "specification:1", "report:1")])

    def test_mention_without_a_parsed_predicate_still_has_a_source(self):
        result = audit(self.plan, ["Карты глубин готовы.", "Пересланы 18 папок."])
        self.assertEqual(checks(result), [("manual", "specification:1", "report:1")])
        self.assertIn("Карты глубин готовы", result.findings[0]["explanation"])

    def test_no_confirmation_from_heading_or_competing_previous_items(self):
        for lines in (
            ["Передача 18 карт глубин."],
            ["Подготовлены семнадцать карт глубин.", "Переданы 18 карт."],
            ["Подготовлены карты глубин и карты рифов.", "Переданы 18 карт."],
        ):
            with self.subTest(lines=lines):
                result = audit("Передать восемнадцать карт глубин.", lines)
                self.assertEqual([row[0] for row in checks(result)], ["manual"])
                self.assertNotIn("specification:1", result.reviewed)

    def test_several_possible_objects_do_not_share_a_single_confirmation(self):
        result = audit(
            [self.plan, "Предоставить восемнадцать карт течений."],
            [self.ready, "Карты течений подготовлены.", "Переданы 18 карт."],
        )
        self.assertEqual({row[0] for row in checks(result)}, {"manual"})
        self.assertEqual(
            {row[1] for row in checks(result)}, {"specification:1", "specification:2"}
        )

    def test_denial_is_not_lost_when_requested_and_reported_verbs_differ(self):
        result = audit(self.plan, ["Карты глубин не переданы."])
        self.assertEqual(checks(result), [("conflict", "specification:1", "report:1")])


class StandaloneDeadlineTests(unittest.TestCase):
    def test_only_the_date_has_a_second_source(self):
        plan = ["Задача № 25. Передать контейнер.", "Срок передачи - 14.06.2028."]
        for day, expected in ((13, "covered"), (15, "conflict")):
            with self.subTest(day=day):
                result = audit(
                    plan,
                    f"Задача № 25. Контейнер передан {day}.06.2028. 7 часов. Категория: Б.",
                )
                self.assertEqual(checks(result, "task_hours"), [])
                self.assertEqual(checks(result, "task_category"), [])
                self.assertEqual(
                    checks(result, "task_deadline"),
                    [(expected, "specification:2", "report:1")],
                )

    def test_independent_hours_and_repeat_deadline(self):
        plan = [
            "Задача № 25. Передать контейнер. 11 часов.",
            "Срок передачи - 14.06.2028.",
            "Срок передачи - 14.06.2028.",
        ]
        for hours, expected in ((11, "covered"), (12, "conflict")):
            with self.subTest(hours=hours):
                result = audit(
                    plan, f"Задача № 25. Контейнер передан 14.06.2028. {hours} часов."
                )
                self.assertEqual(
                    checks(result, "task_hours"),
                    [(expected, "specification:1", "report:1")],
                )
                self.assertEqual(len(checks(result, "task_deadline")), 1)
                self.assertTrue(
                    all(
                        c["evidence"] and c["source"] not in c["evidence"]
                        for c in result.comparisons
                    )
                )
