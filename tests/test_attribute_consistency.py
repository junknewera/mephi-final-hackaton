import unittest

from auditor.documents import Document, Fragment
from auditor.rules import run_rules


def deadlines(application, report, specification=(), *, page=None):
    docs = {
        role: Document(
            role,
            role,
            [
                Fragment(f"{role}:{n}", "", part, page=page)
                for n, part in enumerate(parts, 1)
            ],
        )
        for role, parts in (
            ("application", application),
            ("specification", specification),
            ("report", report),
        )
        if parts
    }
    return [
        item
        for item in run_rules(docs)["comparisons"]
        if item["code"] == "task_deadline"
    ]


class OperationDatePositionTests(unittest.TestCase):
    task = "Сфотографировать экспонат с подсветкой."
    term = "Срок завершения работ: 9 августа."
    summary = "Работы завершены 7 августа."

    @staticmethod
    def dated(body, day, front):
        return f"{day} {body}." if front else f"{body.capitalize()} {day}."

    def test_move_either_date_without_changing_deadline_or_evidence(self):
        order = [self.task, "Подготовить каталог.", self.term]
        for exact, other, verdict in (
            (11, 6, "conflict"),
            (6, 11, "manual"),
            (6, 5, "covered"),
        ):
            for reverse in (False, True):
                baseline = None
                for first, second in (
                    (True, True),
                    (True, False),
                    (False, True),
                    (False, False),
                ):
                    rows = [
                        self.dated(
                            "экспонат сфотографирован с подсветкой",
                            f"{exact} августа",
                            first,
                        ),
                        self.dated(
                            "экспонат сфотографирован без подсветки",
                            f"{other} августа",
                            second,
                        ),
                    ]
                    if reverse:
                        rows.reverse()
                    with self.subTest(rows=rows):
                        (item,) = deadlines(order, [*rows, self.summary])
                        self.assertEqual(item["verdict"], verdict)
                        self.assertEqual(item["source"], "application:3")
                        if verdict == "conflict":
                            self.assertEqual(
                                item["evidence"],
                                [
                                    "application:1",
                                    "report:2" if reverse else "report:1",
                                ],
                            )
                        baseline = baseline or item
                        self.assertEqual(item, baseline)

    def test_two_required_variants_in_one_paragraph(self):
        order = [self.task, "Сфотографировать экспонат без подсветки.", self.term]
        for front in (False, True):
            early = self.dated(
                "мастер сфотографировал экспонат с подсветкой", "06.08.2034", front
            )
            late = self.dated(
                "мастер сфотографировал экспонат без подсветки", "11.08.2034", not front
            )
            for row in (f"{early} {late}", f"{late} {early}"):
                with self.subTest(row=row):
                    (item,) = deadlines(order, [self.summary, row])
                    self.assertEqual(item["verdict"], "conflict")
                    self.assertEqual(item["evidence"], ["application:2", "report:2"])
                    self.assertIn("11.08.2034", item["explanation"])

    def test_isolated_operation_has_the_same_sources_at_either_edge(self):
        order = [self.task, "Подготовить каталог.", self.term]
        for day, verdict in (("11 августа", "conflict"), ("6 августа", "manual")):
            with self.subTest(day=day):
                front, back = [
                    deadlines(
                        order,
                        [
                            self.dated(
                                "экспонат сфотографирован с подсветкой", day, position
                            )
                        ],
                    )
                    for position in (True, False)
                ]
                self.assertEqual(front[0]["verdict"], verdict)
                self.assertEqual(front, back)

    def test_trailing_date_must_belong_to_an_unqualified_statement_of_fact(self):
        order = [self.task, "Подготовить каталог.", self.term]
        for row in (
            "По плану экспонат сфотографирован с подсветкой 11 августа.",
            "Экспонат будет сфотографирован с подсветкой 11 августа.",
            "Экспонат сфотографирован с подсветкой к 11 августа.",
            "Экспонат сфотографирован с подсветкой, акт от 11 августа.",
            "Экспонат сфотографирован с подсветкой по заявке от 11 августа.",
            "Экспонат сфотографирован с подсветкой, затем оформлен протокол 11 августа.",
            "Экспонат сфотографирован с подсветкой не полностью 11 августа.",
            "Экспонат сфотографирован с подсветкой 11 августа, если верить протоколу.",
            "Экспонат сфотографирован с подсветкой 11 августа или 12 августа.",
            "Экспонат сфотографирован с подсветкой повторно 11 августа.",
        ):
            with self.subTest(row=row):
                (item,) = deadlines(order, [row])
                self.assertEqual(item["verdict"], "manual")


class DeadlinePriorityTests(unittest.TestCase):
    term = "Срок завершения работ: 14 марта."
    summary = "Работы завершены 12 марта."

    def test_repeat_only_qualifies_the_second_predicate(self):
        order = ["Заменить фильтр и проверить клапан.", self.term]
        for second in ("повторно проверил клапан", "дважды проверил клапан"):
            fact = f"16 марта мастер заменил фильтр и {second}."
            for rows in ([self.summary, fact], [fact, self.summary]):
                with self.subTest(rows=rows):
                    (item,) = deadlines(order, rows)
                    self.assertEqual(item["verdict"], "conflict")
                    self.assertEqual(
                        item["evidence"],
                        ["application:1", f"report:{rows.index(fact) + 1}"],
                    )
        (item,) = deadlines(
            order,
            [
                self.summary,
                "16 марта мастер осмотрел корпус и повторно проверил клапан.",
            ],
        )
        self.assertEqual(item["verdict"], "covered")

    def test_exact_conditions_select_the_required_operation_in_either_order(self):
        first = "Испытать насос с нагрузкой."
        second = "Испытать насос без нагрузки."
        for tasks in ([first, second], [second, first]):
            for request, condition in (
                (first, "с нагрузкой"),
                (second, "без нагрузки"),
            ):
                report = [self.summary, f"16 марта испытан насос {condition}."]
                with self.subTest(tasks=tasks, report=report):
                    (item,) = deadlines([*tasks, self.term], report)
                    self.assertEqual(item["verdict"], "conflict")
                    self.assertEqual(item["source"], "application:3")
                    self.assertEqual(
                        item["evidence"],
                        [f"application:{tasks.index(request) + 1}", "report:2"],
                    )

    def test_exact_report_date_wins_over_a_partial_match(self):
        order = ["Испытать насос с нагрузкой.", "Заменить фильтр.", self.term]
        exact = "16 марта испытан насос с нагрузкой."
        other = "11 марта испытан насос без нагрузки."
        for rows in ([other, exact], [exact, other]):
            with self.subTest(rows=rows):
                (item,) = deadlines(order, [*rows, self.summary])
                self.assertEqual(item["verdict"], "conflict")
                self.assertEqual(
                    item["evidence"],
                    ["application:1", f"report:{rows.index(exact) + 1}"],
                )

    def test_disputed_late_date_cannot_be_settled_by_the_summary(self):
        for tasks, facts in (
            (
                ["Испытать насос с нагрузкой.", "Испытать насос без нагрузки."],
                ["16 марта испытан насос."],
            ),
            (
                ["Испытать насос в ангаре.", "Заменить фильтр."],
                ["16 марта испытан насос."],
            ),
            (
                ["Испытать насос.", "Заменить фильтр."],
                ["11 марта испытан насос.", "16 марта испытан насос."],
            ),
        ):
            with self.subTest(tasks=tasks, facts=facts):
                (item,) = deadlines([*tasks, self.term], [self.summary, *facts])
                self.assertEqual(item["verdict"], "manual")
                self.assertIn("report:1", item["evidence"])
                self.assertIn(f"report:{len(facts) + 1}", item["evidence"])


class OperationMembershipTests(unittest.TestCase):
    order = (
        "Напечатать двенадцать афиш с рамкой и оформить витрину.",
        "Срок окончания работ: 23 сентября.",
    )

    def test_deadline_and_result_conditions_are_independent(self):
        for phrase in (
            "напечатано 12 афиш",
            "мастер распечатал двенадцать афиш с рамкой",
            "двенадцать афиш отпечатаны без рамки",
        ):
            for day, expected in ((21, "manual"), (26, "conflict")):
                with self.subTest(phrase=phrase, day=day):
                    (item,) = deadlines(self.order, [f"{day} сентября {phrase}."])
                    self.assertEqual(item["verdict"], expected)
                    self.assertEqual(item["source"], "application:2")
                    self.assertIn("report:1", item["evidence"])
                    if expected == "conflict":
                        self.assertEqual(
                            item["evidence"], ["application:1", "report:1"]
                        )

    def test_changed_condition_is_still_checked_separately(self):
        docs = {
            role: Document(
                role,
                role,
                [Fragment(f"{role}:{i}", "", text) for i, text in enumerate(parts, 1)],
            )
            for role, parts in (
                ("application", self.order),
                ("report", ["26 сентября напечатано 12 афиш без рамки."]),
            )
        }
        issues = {
            i["code"]
            for i in run_rules(docs)["comparisons"]
            if i["verdict"] == "conflict"
        }
        self.assertTrue({"task_scope", "task_deadline"} <= issues)

    def test_unrelated_or_uncertain_event_does_not_prove_lateness(self):
        for statement in (
            "напечатано 12 открыток",
            "напечатано 12 макетов афиш",
            "напечатано 11 афиш",
            "напечатаны афиши",
            "напечатано 12 афиш в фойе",
            "напечатано 12 афиш с доработкой",
            "повторно напечатали 12 афиш с рамкой",
            "заново напечатали двенадцать афиш с рамкой",
            "мастер переделал 12 афиш",
            "для печати 12 афиш подготовлены материалы",
            "мастер планировал напечатать 12 афиш",
            "частично напечатано 12 афиш",
            "напечатано 12 афиш или 12 открыток",
        ):
            with self.subTest(statement=statement):
                (item,) = deadlines(self.order, [f"26 сентября {statement}."])
                self.assertEqual(item["verdict"], "manual")

    def test_same_operation_cannot_acquire_a_second_completion_date(self):
        early = "20 сентября мастер напечатал двенадцать афиш с рамкой."
        late = "26 сентября отпечатано 12 афиш."
        for rows in ([early, late], [late, early]):
            with self.subTest(rows=rows):
                (item,) = deadlines(self.order, rows)
                self.assertEqual(item["verdict"], "manual")
                self.assertCountEqual(item["evidence"], ["report:1", "report:2"])

    def test_relaxed_condition_must_not_select_an_arbitrary_operation(self):
        a = "Проверить шесть микрофонов с чехлами."
        b = "Проверить шесть микрофонов без чехлов."
        for rows in ([a, b], [b, a]):
            order = [*rows, "Установить колонки.", "Срок завершения работ: 3 февраля."]
            (item,) = deadlines(order, ["5 февраля проверено 6 микрофонов."])
            self.assertEqual(item["verdict"], "manual")


class FrontDatedOperationTests(unittest.TestCase):
    order = ("Подключить датчик и проверить реле.", "Срок завершения работ: 17 июля.")

    def test_one_required_operation_proves_lateness_but_not_completion(self):
        for day, expected in ((14, "manual"), (17, "manual"), (19, "conflict")):
            for operation in (
                "техник подключил датчик",
                "проверено реле",
                "реле проверено",
            ):
                fact = f"{day} июля {operation}."
                for report in ([fact, "Подпись."], ["Подпись.", fact]):
                    with self.subTest(report=report):
                        (item,) = deadlines(self.order, report)
                        self.assertEqual(item["verdict"], expected)
                        self.assertEqual(item["source"], "application:2")
                        self.assertIn(
                            f"report:{report.index(fact) + 1}", item["evidence"]
                        )
                        if expected == "conflict":
                            self.assertIn("application:1", item["evidence"])
                            self.assertIn(f"{day}.07", item["explanation"])
                            self.assertIn("17.07", item["explanation"])

    def test_active_subject_and_coordinated_actions_keep_the_front_date(self):
        order = ["Собрать шкаф и установить полки, срок окончания 08.03.2036."]
        for actions in (
            "собрала шкаф и установила полки",
            "установила полки и собрала шкаф",
        ):
            for report in (
                [f"10.03.2036 бригада {actions}."],
                ["10 марта 2036 года", f"бригада {actions}."],
            ):
                with self.subTest(report=report):
                    (item,) = deadlines(order, report, page=1)
                    self.assertEqual(item["verdict"], "conflict")
                    self.assertEqual(
                        item["evidence"],
                        [f"report:{i + 1}" for i in range(len(report))],
                    )
                    self.assertIn("10.03.2036", item["explanation"])

    def test_date_belongs_only_to_its_statement_regardless_of_order(self):
        early = "13 июля подключён датчик."
        late = "21 июля мастер проверил реле."
        for rows in ([early, late], [late, early]):
            for report in (rows, [" ".join(rows)]):
                with self.subTest(report=report):
                    (item,) = deadlines(self.order, report)
                    self.assertEqual(item["verdict"], "conflict")
                    self.assertIn("21.07", item["explanation"])
                    self.assertNotIn("13.07", item["explanation"])
                    if len(report) == 2:
                        self.assertEqual(
                            item["evidence"],
                            ["application:1", f"report:{rows.index(late) + 1}"],
                        )

    def test_completion_must_be_explicit_and_concern_the_required_subject(self):
        for fact in (
            "19 июля техник намерен проверить реле.",
            "19 июля реле должно быть проверено.",
            "19 июля по плану подключён датчик.",
            "19 июля техник проверял реле.",
            "19 июля проверено реле?",
            "19 июля реле проверено ранее.",
            "19 июля техник проверил реле лишь частично.",
            "19 июля подключено 45% датчиков.",
            "19 июля техник не проверил реле.",
            "19 июля техник проверил оборудование.",
            "19 июля техник проверил датчик и подключил реле.",
            "19 июля техник закончил проверку.",
            "19 июля мастер проверил. Реле готово.",
            "19 июля мастер подключил датчик и проверил реле в другой лаборатории.",
            "19 июля техник подключил датчик № 48 и проверил реле.",
            "19 июля мастер сообщил, что проверил реле.",
            "19 июля оформлен акт после того как проверено реле.",
            "19 июля бригада составила акт, затем проверила реле.",
            "19 июля готов акт и реле проверено.",
            "19 июля составлен протокол; проверено реле.",
            "19 июля подписан акт. Мастер проверил реле.",
            "Акт от 19 июля. Подключён датчик.",
            "19 июля подписан акт, что реле проверено.",
            "Подключён датчик. 19 июля выставлен счёт.",
            "19 июля по задаче № Д_42 подключён датчик.",
            "Задача № Д_42. 19 июля мастер подключил датчик.",
            "19 июля 2030 года мастер подключил датчик. 15 июля 2030 года мастер подключил датчик.",
        ):
            with self.subTest(fact=fact):
                (item,) = deadlines(self.order, [fact])
                self.assertEqual(item["verdict"], "manual")

    def test_only_the_dated_predicate_can_prove_lateness(self):
        order = [
            "Необходимо окрасить раму, затем установить стекло.",
            "Срок выполнения работ: 11 ноября.",
        ]
        for report, expected in (
            (["10 ноября рама окрашена. Затем установлено стекло."], "manual"),
            (["10 ноября рама окрашена. 12 ноября установлено стекло."], "conflict"),
            (["10 ноября установлено стекло. 9 ноября рама окрашена."], "manual"),
            (
                [
                    "10 ноября рама окрашена. 12 ноября оформлен акт. Стекло установлено."
                ],
                "manual",
            ),
            (["12 ноября рама окрашена и установлено стекло."], "conflict"),
        ):
            with self.subTest(report=report):
                (item,) = deadlines(order, report)
                self.assertEqual(item["verdict"], expected)

    def test_common_subject_and_shared_object_need_an_explicit_pair(self):
        order = ["Собрать и покрасить шкаф.", "Срок окончания работ: 8 мая."]
        for statement, expected in (
            ("бригада собрала и покрасила шкаф", "conflict"),
            ("бригада собрала и покрасила стеллаж", "manual"),
            ("бригада собрала и покрасила", "manual"),
        ):
            with self.subTest(statement=statement):
                (item,) = deadlines(order, [f"11 мая {statement}."])
                self.assertEqual(item["verdict"], expected)

    def test_match_place_and_complete_identifier_and_preserve_year(self):
        order = [
            "Подключить датчик № Р_07 в мастерской и проверить реле.",
            "Срок выполнения всех работ: 30 декабря 2035 года.",
        ]
        for date, place, code, expected in (
            ("3 января 2036", "мастерской", "Р_07", "conflict"),
            ("3 января 2035", "мастерской", "Р_07", "manual"),
            ("3 января", "мастерской", "Р_07", "manual"),
            ("3 января 2036", "подвале", "Р_07", "manual"),
            ("3 января 2036", "мастерской", "Р_7", "manual"),
            ("3 января 2036", "мастерской", "Р-07", "manual"),
        ):
            report = [f"{date} механик подключил датчик № {code} в {place}."]
            with self.subTest(report=report):
                (item,) = deadlines(order, report)
                self.assertEqual(item["verdict"], expected)

    def test_quoted_term_is_separate_from_the_date_of_a_required_operation(self):
        report = ["В заявке срок завершения работ: 22 июля.", "20 июля проверено реле."]
        items = deadlines(self.order, report)
        self.assertCountEqual(
            [(i["verdict"], i["evidence"]) for i in items],
            [("conflict", ["report:1"]), ("conflict", ["application:1", "report:2"])],
        )

    def test_numeric_location_keeps_leading_zeroes(self):
        order = [
            "Настроить принтер в кабинете 034 и заменить картридж.",
            "Срок завершения работ: 6 июня.",
        ]
        for room, expected in (
            ("034", "conflict"),
            ("34", "manual"),
            ("035", "manual"),
        ):
            with self.subTest(room=room):
                (item,) = deadlines(
                    order, [f"8 июня настроен принтер в кабинете {room}."]
                )
                self.assertEqual(item["verdict"], expected)

    def test_coordinated_actions_keep_their_own_ids(self):
        order = [
            "Снять плафон № А-18 и установить светильник № А-81.",
            "Срок окончания работ: 6 июня.",
        ]
        for first, second, expected in (
            ("А-18", "А-81", "conflict"),
            ("А-81", "А-18", "manual"),
        ):
            with self.subTest(first=first):
                (item,) = deadlines(
                    order,
                    [
                        f"8 июня мастер снял плафон № {first} и установил светильник № {second}."
                    ],
                )
                self.assertEqual(item["verdict"], expected)

    def test_overall_end_does_not_hide_a_late_required_operation(self):
        summary = "Работы завершены 16 июля."
        for day, expected in ((14, "covered"), (19, "conflict")):
            operation = f"{day} июля мастер подключил датчик."
            for report in ([summary, operation], [operation, summary]):
                with self.subTest(report=report):
                    (item,) = deadlines(self.order, report)
                    self.assertEqual(item["verdict"], expected)
                    fact = summary if expected == "covered" else operation
                    self.assertIn(f"report:{report.index(fact) + 1}", item["evidence"])


class CompletionScopeTests(unittest.TestCase):
    order = ("Задача № В-82. Сверить координаты. Срок выполнения: 18 июля.",)

    def test_partial_result_on_either_side_of_date(self):
        for day in (16, 20):
            date = f"{day} июля"
            for extent in (
                "частично",
                "не в полном объёме",
                "на 72 %",
                "на 99,5 процента",
            ):
                for phrase in (
                    f"{extent} {date}",
                    f"{date}, {extent}",
                    f"{date} ({extent})",
                ):
                    report = [f"Задача № В-82. Работы выполнены {phrase}."]
                    with self.subTest(report=report):
                        (item,) = deadlines(self.order, report)
                        self.assertEqual(item["verdict"], "manual")
                        self.assertEqual(item["source"], "application:1")
                        self.assertEqual(item["evidence"], ["report:1"])
                        self.assertIn("частич", item["explanation"])

    def test_readiness_belongs_to_the_dated_record_across_a_wrap(self):
        date = "Дата выполнения: 16 июля."
        for status in (
            "Статус: выполнено частично.",
            "Готовность: 58%.",
            "Выполнено 36 % работ.",
            "Процент выполненных работ: 67,5 %.",
        ):
            for pair in ((date, status), (status, date)):
                report = ["Задача № В-82. Сверка координат.", *pair]
                with self.subTest(report=report):
                    (item,) = deadlines(self.order, report, page=1)
                    self.assertEqual(item["verdict"], "manual")
                    self.assertEqual(item["evidence"], ["report:2", "report:3"])

    def test_full_completion_and_unrelated_measurements(self):
        for day, expected in ((18, "covered"), (19, "conflict")):
            for phrase in (
                f"Работы выполнены полностью {day} июля.",
                f"Работы на 100% выполнены {day} июля.",
                f"Работы выполнены {day} июля на 100,0 %.",
                f"Работы выполнены {day} июля, погрешность 0,7 %.",
                f"Влажность 62 %. Дата выполнения: {day} июля.",
                f"Дата выполнения: {day} июля. Масштаб уменьшен на 40 %.",
                f"Дата выполнения: {day} июля. 15% стоимости оплачено.",
                f"Работы выполнены {day} июля. Частично оплачены материалы.",
            ):
                with self.subTest(phrase=phrase):
                    (item,) = deadlines(self.order, [f"Задача № В-82. {phrase}"])
                    self.assertEqual(item["verdict"], expected)

    def test_status_qualifies_the_result_only(self):
        for status, expected in (
            ("выполнено только на 65%", "manual"),
            ("но лишь частично", "manual"),
            ("готовность работ 7%", "manual"),
            ("результат частичный", "manual"),
            ("55% работ выполнено", "manual"),
            ("работы выполнены на 95%", "manual"),
            ("на 74% объёма задания", "manual"),
            ("55% работников получили допуск", "covered"),
            ("готовность к погрузке 55%", "covered"),
            ("оплата частичная", "covered"),
        ):
            with self.subTest(status=status):
                row = f"Задача № В-82. Дата выполнения: 14 июля, {status}."
                (item,) = deadlines(self.order, [row])
                self.assertEqual(item["verdict"], expected)

    def test_degree_before_predicate_is_bound_to_work(self):
        order = ["Срок выполнения всех работ: 18 июля."]
        for extent, expected in (
            ("частично", "manual"),
            ("на 26 %", "manual"),
            ("полностью", "covered"),
            ("на 100 %", "covered"),
        ):
            with self.subTest(extent=extent):
                (item,) = deadlines(order, [f"Работы {extent} выполнены 17 июля."])
                self.assertEqual(item["verdict"], expected)

    def test_progress_does_not_replace_later_completion_or_invent_a_term(self):
        progress = "Работы выполнены 16 июля на 42 %."
        done = "Работы завершены 20 июля."
        for pair in ((progress, done), (done, progress)):
            report = ["Задача № В-82. Сверка координат.", *pair]
            with self.subTest(report=report):
                (item,) = deadlines(self.order, report)
                self.assertEqual(item["verdict"], "conflict")
                self.assertEqual(item["evidence"], [f"report:{report.index(done) + 1}"])
        self.assertEqual(deadlines(["Сверить координаты."], [progress]), [])

    def test_work_share_and_final_date_are_separate_events(self):
        for earlier in (
            "Работы выполнены 17 июля на 64 % от общего объёма.",
            "Готовность 48 %. Работы выполнены 17 июля.",
            "Дата выполнения: 17 июля. Выполнено 82% работ.",
            "Дата выполнения: 17 июля, готовность 76%.",
        ):
            row = f"Задача № В-82. {earlier}"
            with self.subTest(row=row):
                (partial,) = deadlines(self.order, [row])
                self.assertEqual(partial["verdict"], "manual")
                (late,) = deadlines(self.order, [row, "Дата завершения: 21 июля."])
                self.assertEqual(late["verdict"], "conflict")
                self.assertEqual(late["evidence"], ["report:2"])

    def test_foreign_number_cannot_supply_a_completion_or_a_quoted_term(self):
        for left, right in (
            ("DL_007", "DK_007"),
            ("83_Г", "83_Д"),
            ("Ш_12", "Ш-12"),
            ("Р-38", "Р-39"),
            ("ЭК_Ю", "ЭК_З"),
            ("ЭК_Ю", "ЭК-Ю"),
        ):
            for a, b in ((left, right), (right, left)):
                for claim in (
                    "Дата выполнения: 11 марта.",
                    "Срок выполнения по заявке: 19 марта.",
                ):
                    source = [f"Задача № {a}. Срок выполнения: 15 марта."]
                    report = [f"Задача № {b}. {claim}"]
                    with self.subTest(source=source, report=report):
                        (item,) = deadlines(source, report)
                        self.assertEqual(item["verdict"], "manual")
                        self.assertEqual(item["evidence"], ["report:1"])

    def test_number_above_separate_field_stays_significant(self):
        source = ["Задание № Ф_081. Уточнить границы.", "Срок выполнения: 8 августа."]
        for number, expected in (
            ("Ф_081", "covered"),
            ("Р_081", "manual"),
            ("Ф_81", "manual"),
        ):
            with self.subTest(number=number):
                (item,) = deadlines(
                    source,
                    [
                        f"Задание № {number}. Уточнение границ.",
                        "Дата выполнения: 7 августа.",
                    ],
                )
                self.assertEqual(item["verdict"], expected)

    def test_foreign_progress_cannot_hide_a_late_matching_result(self):
        source = ["Задача № SK_81. Срок выполнения: 12 октября."]
        late = "Задача № SK_81. Дата выполнения: 14 октября."
        other = "Задача № SK_18. Дата выполнения: 10 октября, частично."
        for report in ([late, other], [other, late]):
            with self.subTest(report=report):
                (item,) = deadlines(source, report)
                self.assertEqual(item["verdict"], "conflict")
                self.assertEqual(item["evidence"], [f"report:{report.index(late) + 1}"])

    def test_partial_and_late_results_keep_their_own_numbers(self):
        order = [
            "Задача № М_02. Срок выполнения: 9 августа.",
            "Задача № М_03. Срок выполнения: 13 августа.",
        ]
        rows = [
            "Задача № М_02. Дата выполнения: 8 августа, готовность 34 %",
            "Задача № М_03. Дата выполнения: 15 августа.",
        ]
        for records in (rows, rows[::-1]):
            for report in (records, [" ".join(records)]):
                with self.subTest(report=report):
                    items = deadlines(order, report, page=1)
                    self.assertCountEqual(
                        [(r["source"], r["verdict"]) for r in items],
                        [("application:1", "manual"), ("application:2", "conflict")],
                    )


class NamedPlaceTests(unittest.TestCase):
    order = ("Срок выполнения всех работ: 22 июня.",)
    rows = ("Задача № 73. Шторы развешены.", "Задача № 84. Свет настроен.")

    def test_place_name_typography_does_not_change_the_total(self):
        for left, right in ("«»", '""', "„“", "“”", "‹›", "‘’", "''"):
            for place, title in (
                ("в выставочном зале", "Линия-7"),
                ("на площадке", "Новый проект"),
                ("в доме культуры", "Два берега"),
                ("в кинозале", "Завершили полёт"),
                ("в клубе", "В плане"),
            ):
                for day, expected in ((20, "covered"), (24, "conflict")):
                    summary = [
                        f"Работы {place} {left}{title}{right}",
                        f"завершены {day} июня.",
                    ]
                    for report in (
                        [*summary, *self.rows],
                        [*reversed(self.rows), *summary],
                    ):
                        with self.subTest(report=report):
                            (item,) = deadlines(self.order, report, page=1)
                            self.assertEqual(item["verdict"], expected)
                            self.assertEqual(item["source"], "application:1")
                            self.assertEqual(
                                item["evidence"],
                                [f"report:{report.index(s) + 1}" for s in summary],
                            )

    def test_named_place_does_not_extend_the_scope_of_a_date(self):
        for statement in (
            'Работы по настройке в студии "Окно" выполнены',
            "Работы на первом этапе «Свет» завершены",
            "Работы в плане «Обновление» завершены",
            'Все работы в смете "Обновление" выполнены',
            "Все работы по смете «Высота» завершены",
            "По плану все работы в студии «Юг» завершены",
            "Работы в студии «Юг» по первой задаче завершены",
            'Работы в студии «Юг" завершены',
            'Работы в студии "" завершены',
        ):
            for day in (19, 25):
                line = f"{statement} {day} июня."
                with self.subTest(line=line):
                    (item,) = deadlines(self.order, [line, *self.rows])
                    self.assertEqual(item["verdict"], "manual")
                    self.assertEqual(item["evidence"], ["report:1"])

    def test_planned_completion_is_still_a_quote_not_an_actual_date(self):
        stated = "Работы в мастерской «Круг» должны быть завершены 25 июня."
        actual = 'Все работы в мастерской "Круг" выполнены 20 июня.'
        for report in ([stated, actual, *self.rows], [*self.rows, actual, stated]):
            with self.subTest(report=report):
                items = deadlines(self.order, report)
                self.assertCountEqual(
                    [(i["verdict"], i["evidence"]) for i in items],
                    [
                        ("conflict", [f"report:{report.index(stated) + 1}"]),
                        ("covered", [f"report:{report.index(actual) + 1}"]),
                    ],
                )

    def test_planning_document_alone_does_not_confirm_a_date(self):
        for context in ("в плане", "в смете", "по смете"):
            line = f"Все работы {context} «Оборудование» завершены 21 июня."
            with self.subTest(line=line):
                (item,) = deadlines(self.order, [line])
                self.assertEqual(item["verdict"], "manual")
                self.assertEqual(item["evidence"], ["report:1"])

    def test_quoted_local_place_and_incompatible_whole_dates(self):
        partial = 'Задача № 73. Работы в зале "Ирис" завершены 19 июня.'
        total = "Работы в зале «Ирис» завершены 23 июня."
        for rows in ([partial, self.rows[1]], [self.rows[1], partial]):
            with self.subTest(rows=rows):
                (review,) = deadlines(self.order, rows)
                self.assertEqual(review["verdict"], "manual")
                (late,) = deadlines(self.order, [total, *rows])
                self.assertEqual(late["verdict"], "conflict")
                self.assertEqual(late["evidence"], ["report:1"])
                (mixed,) = deadlines(
                    self.order,
                    [total, *rows, 'Работы в зале "Ирис" выполнены 20 июня.'],
                )
                self.assertEqual(mixed["verdict"], "manual")
                self.assertEqual(mixed["evidence"], ["report:1", "report:4"])

    def test_repeated_dates_under_each_row_remain_local(self):
        first = [self.rows[0], "Работы в зале «Восток» завершены 20 июня."]
        second = [self.rows[1], 'Работы в зале "Запад" завершены 21 июня.']
        for rows in (first + second, second + first):
            for report in (rows, [" ".join(rows)], [" ".join(rows[:2]), *rows[2:]]):
                with self.subTest(report=report):
                    (item,) = deadlines(self.order, report, page=1)
                    self.assertEqual(item["verdict"], "manual")


class CollectiveCompletionTests(unittest.TestCase):
    order = ("Срок окончания всех работ: 17 сентября.",)
    rows = ("Задача № 31. Ограждение укреплено.", "Задача № 65. Ступени заменены.")
    with_terms = (
        "Задача № 31. Укрепить ограждение. Срок выполнения: 12 сентября.",
        "Задача № 65. Заменить ступени. Срок выполнения: 16 сентября.",
        *order,
    )

    def test_completion_field_or_place_before_and_after_the_list(self):
        labels = (
            "Дата выполнения:",
            "Дата завершения -",
            "Фактическая дата окончания работ:",
            "Работы во внутреннем дворе завершены",
            "Работы на смотровой площадке выполнены",
            "Работы в переходе окончены",
        )
        for label in labels:
            for day, expected in ((17, "covered"), (19, "conflict")):
                date = f"{day} сентября."
                for rows in (self.rows, self.rows[::-1]):
                    for before in (False, True):
                        parts = (label, date)
                        lines = parts + rows if before else rows + parts
                        for separate in (True, False):
                            report = lines if separate else ["\n".join(lines)]
                            evidence = ["report:1"]
                            if separate:
                                evidence = (
                                    ["report:1", "report:2"]
                                    if before
                                    else ["report:3", "report:4"]
                                )
                            with self.subTest(report=report):
                                (item,) = deadlines(self.order, report, page=1)
                                self.assertEqual(item["verdict"], expected)
                                self.assertEqual(item["source"], "application:1")
                                self.assertEqual(item["evidence"], evidence)
                                self.assertIn(f"{day}.09", item["explanation"])

    def test_header_does_not_replace_each_tasks_own_date(self):
        rows = [
            self.rows[0] + " Дата выполнения: 14 сентября.",
            self.rows[1] + " Дата выполнения: 15 сентября.",
        ]
        for header in (
            "Дата завершения: 17 сентября.",
            "Работы в сквере завершены 17 сентября.",
        ):
            for records in (rows, rows[::-1]):
                for report in ([header, *records], [*records, header]):
                    with self.subTest(report=report):
                        items = deadlines(self.with_terms, report, page=1)
                        self.assertCountEqual(
                            [(r["source"], r["verdict"], r["evidence"]) for r in items],
                            [
                                (
                                    f"application:{n}",
                                    verdict,
                                    [f"report:{report.index(text) + 1}"],
                                )
                                for n, (text, verdict) in enumerate(
                                    zip(
                                        [*rows, header],
                                        ("conflict", "covered", "covered"),
                                    ),
                                    1,
                                )
                            ],
                        )

    def test_one_entry_or_non_execution_date_is_not_the_total(self):
        for line in (
            "Поручни в холле установлены 13 сентября.",
            "Работы по разметке завершены 13 сентября.",
            "Работы на этапе № 7 выполнены 13 сентября.",
            "Работы в части ремонта завершены 13 сентября.",
            "Работы на первом этапе выполнены 13 сентября.",
            "Дата выполнения задания: 13 сентября.",
            "Дата завершения работы: 13 сентября.",
            "Дата подписания: 13 сентября.",
            "Дата заявления: 13 сентября.",
            "Дата отправки: 13 сентября.",
        ):
            for report in ([line, *self.rows], [*self.rows, line]):
                with self.subTest(report=report):
                    (item,) = deadlines(self.order, report)
                    self.assertEqual(item["verdict"], "manual")

    def test_single_dated_row_stays_local_with_or_without_a_header(self):
        for label in ("Дата выполнения:", "Работы в сквере завершены"):
            dated = self.rows[0] + f" {label} 13 сентября."
            for rows in ([dated, self.rows[1]], [self.rows[1], dated]):
                with self.subTest(rows=rows):
                    (review,) = deadlines(self.order, rows)
                    self.assertEqual(review["verdict"], "manual")
                    self.assertEqual(
                        review["evidence"], [f"report:{rows.index(dated) + 1}"]
                    )
                    (late,) = deadlines(
                        self.order, ["Работы завершены 20 сентября.", *rows]
                    )
                    self.assertEqual(late["verdict"], "conflict")
                    self.assertEqual(late["evidence"], ["report:1"])

    def test_conflicting_totals_cite_both_sides_of_the_list(self):
        totals = [
            "Дата завершения: 15 сентября.",
            "Работы в саду завершены 19 сентября.",
        ]
        for first, last in (totals, totals[::-1]):
            report = [first, "Дата отправки: 21 сентября.", *self.rows, last]
            with self.subTest(report=report):
                (item,) = deadlines(self.order, report)
                self.assertEqual(item["verdict"], "manual")
                self.assertEqual(item["evidence"], ["report:1", "report:5"])
                self.assertIn("неоднозначно", item["explanation"])
                (inline,) = deadlines(self.order, [" ".join(report)])
                self.assertEqual(inline["verdict"], "manual")

    def test_inline_summary_follows_a_complete_list_but_not_just_a_number(self):
        for field in ("Дата завершения:", "Дата выполнения работ:"):
            date = f"{field} 18 сентября."
            for entries in (self.rows, self.rows[::-1]):
                for rows, expected in (
                    (entries, "conflict"),
                    ([entries[0], "Задача № 72."], "manual"),
                ):
                    report = " ".join([*rows, date])
                    with self.subTest(report=report):
                        (item,) = deadlines(self.order, [report])
                        self.assertEqual(item["verdict"], expected)

    def test_summary_is_never_the_date_of_an_undated_last_task(self):
        summary = "Дата выполнения: 17 сентября."
        for rows in (self.rows, self.rows[::-1]):
            for report in ([summary, *rows], [*rows, summary]):
                with self.subTest(report=report):
                    items = deadlines(self.with_terms, report)
                    (actual,) = [r for r in items if r["verdict"] != "manual"]
                    self.assertEqual(
                        (actual["source"], actual["verdict"]),
                        ("application:3", "covered"),
                    )
                    (manual,) = [r for r in items if r["verdict"] == "manual"]
                    self.assertEqual(
                        {manual["source"], *manual["evidence"]},
                        {
                            "application:1",
                            "application:2",
                            *(f"report:{report.index(row) + 1}" for row in rows),
                        },
                    )

    def test_individual_predicates_keep_their_own_dates_next_to_a_total(self):
        order = [
            "Задача № 18. Установить поручень. Срок выполнения: 13 сентября.",
            "Задача № 29. Подготовить трафарет. Срок выполнения: 15 сентября.",
            *self.order,
        ]
        rows = [
            "Задача № 18. Поручень установлен 14 сентября.",
            "Задача № 29. Трафарет подготовлен 15 сентября.",
        ]
        summary = "Работы на террасе завершены 16 сентября."
        for entries in (rows, rows[::-1]):
            for report in ([summary, *entries], [*entries, summary]):
                with self.subTest(report=report):
                    items = deadlines(order, report)
                    self.assertCountEqual(
                        [(r["source"], r["verdict"], r["evidence"]) for r in items],
                        [
                            (
                                "application:1",
                                "conflict",
                                [f"report:{report.index(rows[0]) + 1}"],
                            ),
                            (
                                "application:2",
                                "covered",
                                [f"report:{report.index(rows[1]) + 1}"],
                            ),
                            (
                                "application:3",
                                "covered",
                                [f"report:{report.index(summary) + 1}"],
                            ),
                        ],
                    )

    def test_conflicting_local_dates_survive_a_clear_total(self):
        rows = [
            self.rows[0]
            + " Дата выполнения: 13 сентября. Дата завершения: 10 сентября.",
            self.rows[1] + " Дата выполнения: 15 сентября.",
        ]
        for records in (rows, rows[::-1]):
            report = [*records, "Дата окончания работ: 17 сентября."]
            with self.subTest(report=report):
                items = deadlines(self.with_terms, report)
                self.assertEqual(
                    {i["verdict"] for i in items if i["source"] == "application:1"},
                    {"manual"},
                )
                self.assertEqual(
                    [i["verdict"] for i in items if i["source"] == "application:3"],
                    ["covered"],
                )

    def test_header_execution_is_separate_from_administrative_dates(self):
        extras = [
            "Дата заявления: 10 сентября.",
            "Подписано 14 сентября.",
            "Дата отправки: 20 сентября.",
        ]
        for prefix in (extras, extras[::-1]):
            report = [
                *prefix,
                "Работы в помещении архива выполнены 19 сентября.",
                *self.rows,
            ]
            with self.subTest(report=report):
                (item,) = deadlines(self.order, report)
                self.assertEqual(item["verdict"], "conflict")
                self.assertEqual(item["evidence"], ["report:4"])


class DeadlineConsistencyTests(unittest.TestCase):
    def test_summary_does_not_require_a_date_per_record(self):
        order = [
            "Задача № 86. Напечатать брошюры.",
            "Задача № 39. Проверить ведомости.",
            "Срок окончания работ: 24 августа.",
        ]
        rows = ["Задача № 86. Брошюры напечатаны.", "Задача № 39. Ведомости проверены."]
        for day, expected in ((21, "covered"), (26, "conflict")):
            for entries in (rows, rows[::-1]):
                for phrase in ("Работы выполнены", "Окончены работы"):
                    date = f"{day} августа."
                    summary = f"{phrase} {date}"
                    layouts = (
                        ([*entries, summary], ["report:3"]),
                        ([" ".join([*entries, summary])], ["report:1"]),
                        (
                            [
                                "\n".join(
                                    [*(s.rstrip(".") for s in entries), phrase, date]
                                )
                            ],
                            ["report:1"],
                        ),
                        (
                            [*entries, *phrase.split(), date],
                            ["report:3", "report:4", "report:5"],
                        ),
                        ([summary, *entries], ["report:1"]),
                    )
                    for report, refs in layouts:
                        with self.subTest(report=report):
                            (item,) = deadlines(order, report, page=1)
                            self.assertEqual(item["verdict"], expected)
                            self.assertEqual(item["source"], "application:3")
                            self.assertEqual(item["evidence"], refs)
                            self.assertIn(f"{day}.08", item["explanation"])

    def test_dated_operation_is_not_a_summary_of_an_undated_list(self):
        order = ["Срок завершения всех заданий: 18 июня."]
        rows = ["Задача № 37. Полотно раскроено.", "Задача № 48. Края обработаны."]
        for entries in (rows, rows[::-1]):
            for phrase in (
                "Обработка окончена",
                "Замеры выполнены",
                "Работа выполнена",
                "Работы по раскрою выполнены",
                "По задаче № 37 работы выполнены",
            ):
                for day in (16, 20):
                    report = [*entries, phrase, f"{day} июня."]
                    with self.subTest(report=report):
                        (item,) = deadlines(order, report, page=1)
                        self.assertEqual(item["verdict"], "manual")
                        self.assertIn("report:4", item["evidence"])
                        self.assertIn("всего объёма", item["explanation"])

    def test_two_distinct_totals_remain_ambiguous_after_reordering(self):
        order = ["Срок завершения всех заданий: 18 июня."]
        rows = ["Задача № 37. Полотно раскроено.", "Задача № 48. Края обработаны."]
        totals = ["Работы выполнены 16 июня.", "Работы окончены 20 июня."]
        for summaries in (totals, totals[::-1]):
            with self.subTest(summaries=summaries):
                (item,) = deadlines(order, [*rows, *summaries])
                self.assertEqual(item["verdict"], "manual")
                self.assertEqual(item["evidence"], ["report:3", "report:4"])
                self.assertIn("неоднозначно", item["explanation"])

    def test_partial_date_cannot_confirm_the_list_without_a_nearby_number(self):
        order = [
            "Задача № 54. Нарезать заготовки.",
            "Задача № 67. Собрать рамки.",
            "Срок выполнения работ: 23 января.",
        ]
        rows = ["Задача № 54. Заготовки нарезаны.", "Задача № 67. Рамки собраны."]
        for day in (22, 25):
            operation = f"Нарезка завершена {day} января."
            for report in ([operation, *rows], ["Рамки собраны.", operation]):
                with self.subTest(report=report):
                    (item,) = deadlines(order, report)
                    self.assertEqual(item["verdict"], "manual")
                    self.assertEqual(
                        item["evidence"], [f"report:{report.index(operation) + 1}"]
                    )
                    self.assertIn("всего объёма", item["explanation"])

    def test_summary_is_independent_of_partial_date_coverage(self):
        order = ["Срок завершения всех работ: 23 января."]
        first = "Задача № 54. Заготовки нарезаны. Дата выполнения: 21 января."
        second = "Задача № 67. Рамки собраны."
        for rows in ([first, second], [second, first]):
            with self.subTest(rows=rows):
                (item,) = deadlines(order, [*rows, "Работы выполнены 25 января."])
                self.assertEqual(item["verdict"], "conflict")
                self.assertEqual(item["evidence"], ["report:3"])

    def test_summary_inference_does_not_change_single_task_or_service_deadlines(self):
        for order, report in (
            (
                "Задача № 17. Напечатать эскизы. Срок выполнения работ: 10 апреля.",
                "Работы выполнены 12 апреля.",
            ),
            (
                "Задача № 17. Напечатать эскизы. Срок выполнения работ: 10 апреля.",
                "Дата выполнения работ: 12 апреля.",
            ),
            ("Срок оказания всех услуг: 10 апреля.", "Услуги оказаны 12 апреля."),
        ):
            with self.subTest(order=order, report=report):
                (item,) = deadlines([order], [report])
                self.assertEqual(item["verdict"], "conflict")

    def test_unscoped_completion_field_still_disputes_a_different_summary_date(self):
        for first in ("Дата выполнения: 8 апреля.", "Дата выполнения работ: 8 апреля."):
            (item,) = deadlines(
                ["Срок завершения всех работ: 10 апреля."],
                [first, "Все работы выполнены 12 апреля."],
            )
            self.assertEqual(item["verdict"], "manual")
            self.assertEqual(item["evidence"], ["report:1", "report:2"])

    def test_equal_common_and_local_deadlines_keep_independent_verdicts(self):
        order = [
            "Задача № 54. Нарезать заготовки. Срок выполнения: 23 января.",
            "Задача № 67. Собрать рамки. Срок выполнения: 23 января.",
            "Срок завершения всех работ: 23 января.",
        ]
        rows = [
            "Задача № 54. Заготовки нарезаны. Дата выполнения: 25 января.",
            "Задача № 67. Рамки собраны. Дата выполнения: 21 января.",
        ]
        for records in (rows, rows[::-1]):
            with self.subTest(records=records):
                report = " ".join([*records, "Работы выполнены 25 января."])
                items = deadlines([" ".join(order)], [report], page=1)
                self.assertCountEqual(
                    [r["verdict"] for r in items], ["conflict", "covered", "conflict"]
                )
                (early,) = [r for r in items if r["verdict"] == "covered"]
                self.assertIn("21.01", early["explanation"])
        items = deadlines(
            order,
            [rows[0], "Задача № 67. Рамки собраны.", "Сборка окончена 25 января."],
        )
        (review,) = [r for r in items if r["source"] == "application:3"]
        self.assertEqual(review["verdict"], "manual")
        self.assertIn("report:3", review["evidence"])
        self.assertIn("всего объёма", review["explanation"])

    def test_deadlines_stay_with_their_own_records_across_page_layouts(self):
        order = [
            "Задача № 43. Подготовить макет. Срок выполнения: 14 марта.",
            "Задача № 28. Проверить чертёж. Срок выполнения: 20 марта.",
        ]
        for a, b in ((16, 19), (12, 22), (14, 18), (16, 22)):
            records = [
                f"Задача № 43. Макет подготовлен. Дата выполнения: {a} марта.",
                f"Задача № 28. Чертёж проверен. Дата выполнения: {b} марта.",
            ]
            for reverse in (False, True):
                report = records[::-1] if reverse else records
                for layout in ("paragraphs", "report", "page", "lines", "fields"):
                    plan, done = order, report
                    if layout == "report":
                        done = [" ".join(report)]
                    if layout in ("page", "lines"):
                        separator = " " if layout == "page" else "\n"
                        plan, done = [separator.join(order)], [separator.join(report)]
                    if layout == "fields":
                        plan = [part for row in order for part in row.rsplit(". ", 1)]
                        done = [part for row in report for part in row.rsplit(". ", 1)]
                    with self.subTest(days=(a, b), reverse=reverse, layout=layout):
                        items = deadlines(
                            [], done, plan, page=1 if layout != "paragraphs" else None
                        )
                        self.assertEqual(len(items), 2)
                        for n, (due, fact) in enumerate(((14, a), (20, b))):
                            (item,) = [
                                r for r in items if f"{due}.03" in r["explanation"]
                            ]
                            expected = "conflict" if fact > due else "covered"
                            self.assertEqual(item["verdict"], expected)
                            self.assertIn(f"{fact}.03", item["explanation"])
                            if layout == "paragraphs":
                                self.assertEqual(
                                    item["source"], f"specification:{n + 1}"
                                )
                                self.assertEqual(
                                    item["evidence"],
                                    [f"report:{2 - n if reverse else n + 1}"],
                                )

    def test_local_summary_does_not_override_a_different_work_on_the_same_page(self):
        order = [
            "Задача № 53. Напечатать бланки. Срок выполнения: 10 июля.",
            "Задача № 56. Установить экран. Срок выполнения: 18 июля.",
        ]
        first = "Задача № 53. Бланки напечатаны 12 июля."
        second = "Задача № 56. Экран установлен. Работы завершены 17 июля."
        for lines in ((first, second), (second, first)):
            for plan in (order, [" ".join(order)]):
                with self.subTest(lines=lines, plan=plan):
                    items = deadlines(plan, [" ".join(lines)])
                    self.assertCountEqual(
                        [r["verdict"] for r in items], ["conflict", "covered"]
                    )
                    (late,) = [r for r in items if r["verdict"] == "conflict"]
                    self.assertIn("10.07", late["explanation"])
                    self.assertIn("12.07", late["explanation"])

    def test_paired_verbs_keep_their_dates_when_the_subject_is_not_a_field_name(self):
        order = [
            "Задача № 43. Выполнить подготовку макета до 14 марта.",
            "Задача № 28. Выполнить проверку чертежа до 20 марта.",
        ]
        inline = [
            "Задача № 43. Макет подготовлен 16 марта.",
            "Задача № 28. Чертёж проверен 19 марта.",
        ]
        labeled = [
            "Задача № 43. Макет подготовлен. Дата выполнения: 16 марта.",
            "Задача № 28. Чертёж проверен. Дата выполнения: 19 марта.",
        ]
        for rows in (inline, inline[::-1], labeled, labeled[::-1]):
            for report in (rows, [" ".join(rows)]):
                with self.subTest(report=report):
                    items = deadlines(order, report)
                    self.assertCountEqual(
                        [(r["source"], r["verdict"]) for r in items],
                        [("application:1", "conflict"), ("application:2", "covered")],
                    )

    def test_one_wrapped_date_remains_local_next_to_an_inline_date(self):
        order = [
            "Задача № 43. Подготовить макет. Срок выполнения: 14 марта.",
            "Задача № 28. Проверить чертёж. Срок выполнения: 20 марта.",
        ]
        direct = ["Задача № 43. Макет подготовлен 16 марта."]
        wrapped = ["Задача № 28. Проверка чертежа.", "Работы завершены 19 марта."]
        for report in (direct + wrapped, wrapped + direct):
            with self.subTest(report=report):
                items = deadlines(order, report)
                self.assertCountEqual(
                    [(r["source"], r["verdict"]) for r in items],
                    [("application:1", "conflict"), ("application:2", "covered")],
                )

    def test_unnumbered_local_terms_on_one_page_keep_both_matched_work_dates(self):
        plan = [
            "Подготовить макет. Срок выполнения: 14 марта. Проверить чертёж. Срок выполнения: 20 марта."
        ]
        first, second = "Макет подготовлен 16 марта.", "Чертёж проверен 19 марта."
        for report in ([first, second], [second, first]):
            with self.subTest(report=report):
                items = deadlines(plan, [" ".join(report)])
                self.assertCountEqual(
                    [r["verdict"] for r in items], ["conflict", "covered"]
                )
                (late,) = [r for r in items if r["verdict"] == "conflict"]
                self.assertIn("16.03", late["explanation"])

    def test_explicit_summary_covers_the_whole_list_in_either_position(self):
        for day, expected in ((19, "covered"), (23, "conflict")):
            summary = f"Все работы завершены {day} марта."
            row = "Задача № 12. Изготовлен стенд 16 марта. Задача № 25. Установлена стойка 17 марта."
            for report in (row + " " + summary, summary + " " + row):
                with self.subTest(report=report):
                    (item,) = deadlines(
                        ["Срок завершения всех работ: 21 марта."], [report]
                    )
                    self.assertEqual(item["verdict"], expected)
                    self.assertIn(f"{day}.03", item["explanation"])

    def test_inconclusive_transfer_evidence_still_points_to_the_statement(self):
        plan = ["Срок окончания работ: 12 апреля."]
        for line in (
            "Оттиски переданы редактору.",
            "Дежурный получил папку 10 апреля.",
            "После осмотра исполнитель вернул ключи.",
            "Оба прибора возвращены в хранилище.",
        ):
            for report in ([line, "Примечание."], ["Примечание.", line]):
                with self.subTest(report=report):
                    (item,) = deadlines(plan, report)
                    self.assertEqual(item["verdict"], "manual")
                    self.assertEqual(
                        item["evidence"], [f"report:{report.index(line) + 1}"]
                    )
        (confirmed,) = deadlines(
            plan, ["Оттиски переданы редактору.", "Работы завершены 11 апреля."]
        )
        self.assertEqual(confirmed["verdict"], "covered")
        self.assertEqual(confirmed["evidence"], ["report:2"])

    def test_receipt_is_not_lost_next_to_an_unrelated_date(self):
        order = ["Срок выполнения работ: 20 октября."]
        for rows in (
            ["Механик получил образцы.", "Отчёт сдан 18 октября."],
            ["Отчёт сдан 18 октября.", "Механик получил образцы."],
        ):
            with self.subTest(rows=rows):
                (item,) = deadlines(order, ["Оглавление.", *rows])
                self.assertEqual(item["verdict"], "manual")
                self.assertCountEqual(item["evidence"], ["report:2", "report:3"])
                self.assertIn("передач", item["explanation"])

    def test_delivery_date_alone_is_not_the_date_of_all_work(self):
        for day in (11, 16):
            with self.subTest(day=day):
                message = f"Эскизы переданы в мастерскую {day} июля."
                (review,) = deadlines(
                    ["Срок окончания работ: 14 июля."],
                    ["Примечание.", message],
                )
                self.assertEqual(review["verdict"], "manual")
                self.assertEqual(review["evidence"], ["report:2"])
                (specific,) = deadlines(
                    ["Задача № 16. Передать эскизы. Срок выполнения: 14 июля."],
                    [f"Задача № 16. {message}"],
                )
                self.assertEqual(
                    specific["verdict"], "conflict" if day > 14 else "covered"
                )

    def test_other_task_denial_does_not_cancel_a_late_completion(self):
        plan = [
            "Задача № 72. Уложить паркет. Срок выполнения: 14 марта.",
            "Задача № 73. Проверить проводку. Срок выполнения: 14 марта.",
        ]
        first = "Задача № 72: выполнено 16 марта."
        second = "Задача № 73: работа не выполнена."
        for rows in ([first, second], [second, first]):
            for report in (rows, [" ".join(rows)]):
                with self.subTest(report=report):
                    items = deadlines(plan, report)
                    self.assertCountEqual(
                        [(r["source"], r["verdict"]) for r in items],
                        [("application:1", "conflict"), ("application:2", "manual")],
                    )

    def test_individual_fields_and_an_explicit_total_are_separate(self):
        order = ["Срок завершения всех работ: 18 марта."]
        rows = [
            "Задача № 43. Макет подготовлен. Дата выполнения: 16 марта.",
            "Задача № 28. Чертёж проверен. Дата выполнения: 17 марта.",
        ]
        for date, expected in ((19, "conflict"), (17, "covered")):
            summary = f"Все работы завершены {date} марта."
            for lines in ([summary, *rows], [*rows, summary]):
                with self.subTest(lines=lines):
                    (item,) = deadlines(order, [" ".join(lines)])
                    self.assertEqual(item["verdict"], expected)
                    self.assertIn(f"{date}.03", item["explanation"])

    def test_summary_before_or_after_dated_records_is_not_another_local_date(self):
        order = [
            "Задача № 43. Подготовить макет. Срок выполнения: 14 марта.",
            "Задача № 28. Проверить чертёж. Срок выполнения: 20 марта.",
            "Срок завершения всех работ: 23 марта.",
        ]
        rows = [
            "Задача № 43. Макет подготовлен. Дата выполнения: 16 марта.",
            "Задача № 28. Чертёж проверен. Дата выполнения: 19 марта.",
        ]
        summary = "Работы завершены 21 марта."
        for parts in ([*rows, summary], [summary, *reversed(rows)]):
            for report in (parts, [" ".join(parts)]):
                with self.subTest(report=report):
                    items = deadlines(order, report)
                    self.assertCountEqual(
                        [(r["source"], r["verdict"]) for r in items],
                        [
                            ("application:1", "conflict"),
                            ("application:2", "covered"),
                            ("application:3", "covered"),
                        ],
                    )

    def test_quoted_date_and_actual_completion_have_independent_local_numbers(self):
        plan = [
            "Задача № 18. Срок выполнения: 10 мая. Задача № 26. Срок выполнения: 10 мая."
        ]
        first = (
            "Задача № 18. Срок выполнения по заявке: 12 мая. Дата выполнения: 8 мая."
        )
        second = (
            "Задача № 26. Срок выполнения по заявке: 10 мая. Дата выполнения: 12 мая."
        )
        for rows in ([first, second], [second, first]):
            with self.subTest(rows=rows):
                items = deadlines(plan, [" ".join(rows)])
                self.assertCountEqual(
                    [r["verdict"] for r in items],
                    ["covered", "covered", "conflict", "conflict"],
                )
                conflicts = [
                    r["explanation"] for r in items if r["verdict"] == "conflict"
                ]
                self.assertTrue(
                    any("№ 18" in s and "заявленный" in s for s in conflicts)
                )
                self.assertTrue(any("№ 26" in s and "выполн" in s for s in conflicts))

    def test_one_local_quote_survives_when_the_other_task_only_has_a_fact(self):
        order = [
            "Задача № 43. Подготовить макет. Срок выполнения: 14 марта.",
            "Задача № 28. Проверить чертёж. Срок выполнения: 20 марта.",
        ]
        first = "Задача № 43. Макет подготовлен. Срок выполнения по заявке: 16 марта. Дата выполнения: 12 марта."
        second = "Задача № 28. Чертёж проверен. Дата выполнения: 19 марта."
        for rows in ([first, second], [second, first]):
            for report in (rows, [" ".join(rows)]):
                with self.subTest(report=report):
                    items = deadlines(order, report)
                    self.assertCountEqual(
                        [r["verdict"] for r in items],
                        ["covered", "covered", "conflict"],
                    )
                    (issue,) = [r for r in items if r["verdict"] == "conflict"]
                    self.assertEqual(issue["source"], "application:1")
                    self.assertIn("16.03", issue["explanation"])
                    self.assertIn("заявленный", issue["explanation"])

    def test_change_in_either_direction_is_independent_of_timeliness(self):
        order = ["Настроить подсветку витрин.", "Срок окончания работ — 25.02.2034."]
        for quote, fact, expected in (
            ("25 февраля 2034", "23.02.2034", ["covered", "covered"]),
            ("24 февраля 2034", "23.02.2034", ["conflict", "covered"]),
            ("28 февраля 2034", "23.02.2034", ["conflict", "covered"]),
            ("25 февраля 2034", "26.02.2034", ["covered", "conflict"]),
        ):
            with self.subTest(quote=quote, fact=fact):
                result = deadlines(
                    order,
                    [
                        f"Работы завершены {fact}.",
                        f"Срок выполнения работ по заявке — {quote} года.",
                    ],
                )
                self.assertCountEqual(
                    [(r["source"], r["evidence"], r["verdict"]) for r in result],
                    [
                        ("application:2", ["report:2"], expected[0]),
                        ("application:2", ["report:1"], expected[1]),
                    ],
                )

    def test_common_deadline_across_tasks_is_not_a_local_milestone(self):
        result = deadlines(
            ["Срок завершения всех пяти задач: 16 марта 2030 года."],
            [
                "По заявке срок окончания работ указан как 19.03.2030.",
                "Все работы выполнены 15.03.2030.",
            ],
            [
                "Задача № 41. Оцифровать каталоги.",
                "Задача № 42. Проверить индексы.",
                "Срок выполнения работ: 16.03.2030.",
            ],
        )
        (conflict,) = [r for r in result if r["verdict"] == "conflict"]
        self.assertEqual(conflict["source"], "application:1")
        self.assertEqual(conflict["evidence"], ["report:1"])
        self.assertIn("16.03.2030", conflict["explanation"])
        self.assertIn("19.03.2030", conflict["explanation"])
        self.assertTrue(
            any(
                "report:2" in r["evidence"] and r["verdict"] == "covered"
                for r in result
            )
        )

    def test_separate_submission_and_execution_dates_do_not_compete(self):
        result = deadlines(
            ["Срок завершения работ: 20.01.2032."],
            [
                "Отчёт сдан 28.01.2032.",
                "В заявке указан срок окончания работ: 26.01.2032.",
                "Работы выполнены 18.01.2032.",
            ],
            ["Срок сдачи отчёта: 30.01.2032."],
        )
        self.assertCountEqual(
            [(r["source"], r["evidence"], r["verdict"]) for r in result],
            [
                ("specification:1", ["report:1"], "covered"),
                ("application:1", ["report:2"], "conflict"),
                ("application:1", ["report:3"], "covered"),
            ],
        )

    def test_service_date_is_a_fact_not_a_quote(self):
        for day, verdict in (("02", "covered"), ("09", "conflict")):
            with self.subTest(day=day):
                (item,) = deadlines(
                    ["Срок оказания услуги: 05.05.2031."],
                    [f"Дата оказания услуги — {day}.05.2031."],
                )
                self.assertEqual(item["verdict"], verdict)
                self.assertIn("фактически", item["explanation"].lower())
        (item,) = deadlines(
            ["Срок сдачи отчёта: 05.05.2031."],
            ["Дата выезда: 01.05.2031.", "Дата оказания услуги: 02.05.2031."],
        )
        self.assertEqual(item["verdict"], "manual")
        self.assertEqual(item["evidence"], ["report:2"])

    def test_short_reference_depends_on_how_many_terms_the_cited_source_has(self):
        work = "Срок окончания работ: 23 января."
        handover = "Срок сдачи отчёта: 1 февраля."
        report = [
            "Срок по заявке: 27 января.",
            "Работы выполнены 20 января.",
            "Отчёт сдан 1 февраля.",
        ]
        for order, spec, verdict, refs in (
            ([work], [handover], "conflict", ["report:1"]),
            ([work, handover], [], "manual", ["application:2", "report:1"]),
        ):
            with self.subTest(order=order):
                items = deadlines(order, report, spec)
                self.assertCountEqual(
                    [r["verdict"] for r in items], ["covered", "covered", verdict]
                )
                (issue,) = [r for r in items if r["verdict"] == verdict]
                self.assertEqual(issue["source"], "application:1")
                self.assertEqual(issue["evidence"], refs)

    def test_revision_requires_a_basis_before_deciding_lateness(self):
        for change in (
            "По дополнительному соглашению срок выполнения работ: 17.12.2031.",
            "Стороны согласовали новый срок окончания работ — 17.12.2031.",
            "Срок выполнения работ перенесён на 17.12.2031.",
            "Срок окончания работ изменён по соглашению сторон на 17.12.2031.",
            "Срок окончания работ по соглашению сторон: 17.12.2031.",
            "Новый согласованный срок окончания работ: 17.12.2031.",
            "Срок выполнения работ: 17.12.2031 (перенос согласован сторонами).",
        ):
            with self.subTest(change=change):
                (item,) = deadlines(
                    ["Срок выполнения работ: 12.12.2031."],
                    ["Подготовлен тираж.", change, "Работы завершены 16.12.2031."],
                )
                self.assertEqual(item["verdict"], "manual")
                self.assertIn("report:2", item["evidence"])
                self.assertNotIn("report:1", item["evidence"])
                self.assertIn("измен", item["explanation"].lower())

    def test_revision_does_not_change_what_the_order_originally_said(self):
        result = deadlines(
            ["Срок окончания работ: 02.07.2036."],
            [
                "Срок окончания работ указан в заявке как 05.07.2036.",
                "По соглашению сторон срок продлён до 08.07.2036.",
                "Работы завершены 07.07.2036.",
            ],
        )
        self.assertCountEqual(
            [(r["verdict"], r["evidence"]) for r in result],
            [("conflict", ["report:1"]), ("manual", ["report:2", "report:3"])],
        )

    def test_change_from_one_date_to_another_needs_confirmation(self):
        order = ["Восстановить переплёт.", "Срок окончания работ: 7 апреля."]
        for wording in (
            "Стороны перенесли срок завершения работ с 7 апреля на 14 апреля.",
            "Срок выполнения работ с 7 апреля перенесён на 14 апреля.",
            "Срок окончания работ - 14 апреля по дополнительному соглашению.",
            "Срок выполнения работ - 14 апреля, перенос согласован.",
        ):
            with self.subTest(wording=wording):
                (item,) = deadlines(order, [wording, "Работы выполнены 12 апреля."])
                self.assertEqual(item["verdict"], "manual")
                self.assertEqual(item["source"], "application:2")
                self.assertEqual(item["evidence"], ["report:1", "report:2"])
                self.assertIn("основан", item["explanation"])

    def test_other_agreement_in_same_paragraph_does_not_excuse_late_work(self):
        (item,) = deadlines(
            ["Срок выполнения работ: 7 апреля."],
            [
                "Работы выполнены 12 апреля. По соглашению сторон срок сдачи отчёта - 14 апреля."
            ],
        )
        self.assertEqual(item["verdict"], "conflict")
        self.assertIn("фактически", item["explanation"])

    def test_service_date_explicitly_attributed_to_order_is_a_quote(self):
        items = deadlines(
            ["Срок оказания услуг: 03.02.2031."],
            [
                "В заявке указана дата оказания услуг: 06.02.2031.",
                "Услуги оказаны 01.02.2031.",
            ],
        )
        self.assertCountEqual(
            [(r["verdict"], r["evidence"]) for r in items],
            [("conflict", ["report:1"]), ("covered", ["report:2"])],
        )

    def test_one_operation_does_not_set_the_common_deadline(self):
        items = deadlines(
            ["Срок завершения всех заданий: 08.08.2031."],
            ["Задача № 51. Обжиг плитки. Срок выполнения работ: 05.08.2031."],
        )
        self.assertEqual([r["verdict"] for r in items], ["manual"])
        self.assertIn("report:1", items[0]["evidence"])

    def test_completion_of_one_list_item_cannot_confirm_the_whole_list(self):
        order = [
            "Задача № 6: Проверка сцепления.",
            "Задача № 9: Замена педали.",
            "Срок выполнения работ: 17 апреля.",
        ]
        for done, expected in (
            ("Задача № 6: Проверка сцепления. Дата выполнения: 15 апреля.", "manual"),
            ("Все работы выполнены 15 апреля.", "covered"),
        ):
            with self.subTest(done=done):
                (item,) = deadlines(order, [done])
                self.assertEqual(item["verdict"], expected)
                self.assertEqual(item["source"], "application:3")
                self.assertEqual(item["evidence"], ["report:1"])

    def test_individual_completion_dates_cannot_hide_a_distorted_common_term(self):
        items = deadlines(
            ["Срок окончания работ: 12.02.2034."],
            [
                "Задача № 3. Работы выполнены 09.02.2034.",
                "Задача № 4. Работы выполнены 10.02.2034.",
                "По заявке срок выполнения работ: 16.02.2034.",
            ],
            ["Срок завершения обеих задач: 12.02.2034."],
        )
        (error,) = [item for item in items if item["verdict"] == "conflict"]
        self.assertEqual(error["source"], "application:1")
        self.assertEqual(error["evidence"], ["report:3"])
        (review,) = [item for item in items if item["verdict"] == "manual"]
        self.assertNotIn("report:3", review["evidence"])

    def test_disputed_sources_do_not_imply_a_false_quote(self):
        (item,) = deadlines(
            ["Срок окончания работ: 04.03.2034."],
            ["Вводная часть.", "По заявке срок выполнения работ: 05.03.2034."],
            ["Срок выполнения работ: 06.03.2034."],
        )
        self.assertEqual(item["verdict"], "manual")
        self.assertEqual(
            {item["source"], *item["evidence"]},
            {"specification:1", "application:1", "report:2"},
        )
        self.assertIn("разн", item["explanation"].lower())

    def test_quote_of_an_unavailable_source_stays_unverified(self):
        (item,) = deadlines(
            [],
            ["По заявке срок завершения работ: 12.12.2030."],
            ["Срок завершения работ: 15.12.2030."],
        )
        self.assertEqual(item["verdict"], "manual")
        self.assertIn("заявк", item["explanation"].lower())

    def test_calendar_day_without_year_does_not_invent_a_year(self):
        conflict, covered = deadlines(
            ["Срок завершения работ: 23 января."],
            [
                "Дата выполнения работ: 21 января.",
                "Срок окончания работ в заявке: 27 января.",
            ],
        )
        self.assertEqual(
            (conflict["verdict"], covered["verdict"]), ("conflict", "covered")
        )
        self.assertEqual(conflict["evidence"], ["report:2"])
        self.assertNotRegex(conflict["explanation"], r"\d{4}")

    def test_partial_and_full_original_dates_agree_on_the_same_calendar_day(self):
        items = deadlines(
            ["Срок окончания работ: 23 января."],
            [
                "Работы выполнены 20.01.2033.",
                "По заявке срок завершения работ: 27 января.",
            ],
            ["Срок выполнения работ: 23 января 2033 года."],
        )
        self.assertCountEqual([r["verdict"] for r in items], ["conflict", "covered"])
        (error,) = [item for item in items if item["verdict"] == "conflict"]
        self.assertEqual(error["source"], "application:1")
        self.assertEqual(error["evidence"], ["report:2"])
        self.assertNotIn("2033", error["explanation"])

    def test_different_numbered_tasks_cannot_be_compared_as_one(self):
        (item,) = deadlines(
            ["Задача № 54. Сделать наброски. Срок окончания работ: 11.03.2033."],
            [
                "Задача № 61. Собрать обложку. Срок окончания работ по заявке: 21.03.2033."
            ],
        )
        self.assertEqual(item["verdict"], "manual")
        self.assertIn("задач", item["explanation"].lower())
        self.assertEqual(
            (item["source"], item["evidence"]), ("application:1", ["report:1"])
        )

    def test_independent_task_checks_survive_another_task_in_the_document(self):
        for year in ("", " 2034"):
            with self.subTest(year=year):
                items = deadlines(
                    [],
                    [
                        f"Задача № 22: Замена секций. Дата выполнения: 19 апреля{year}.",
                        f"Задача № 17: Проверка стеллажей. Дата выполнения: 18 апреля{year}.",
                    ],
                    [
                        f"Задача № 17: Проверка стеллажей. Срок выполнения: 17 апреля{year}.",
                        f"Задача № 22: Замена секций. Срок выполнения: 19 апреля{year}.",
                    ],
                )
                self.assertCountEqual(
                    [(r["source"], r["evidence"], r["verdict"]) for r in items],
                    [
                        ("specification:1", ["report:2"], "conflict"),
                        ("specification:2", ["report:1"], "covered"),
                    ],
                )

    def test_date_bound_by_the_task_is_still_valid_without_a_generic_label(self):
        for day, expected in ((19, "conflict"), (15, "covered")):
            with self.subTest(day=day):
                (item,) = deadlines(
                    ["Задача № 23: Изготовить короб. Срок выполнения: 17 апреля."],
                    [f"Задача № 23: Короб изготовлен {day} апреля."],
                )
                self.assertEqual(item["verdict"], expected)
                self.assertEqual(item["evidence"], ["report:1"])

    def test_a_quote_in_the_same_fragment_does_not_replace_a_late_completion(self):
        items = deadlines(
            ["Задача № 17: Проверка стеллажей. Срок выполнения: 17 апреля."],
            [
                "Задача № 17: Проверка стеллажей. Проверка проведена 19 апреля. Срок по заявке: 20 апреля."
            ],
        )
        self.assertEqual([r["verdict"] for r in items], ["conflict", "conflict"])
        self.assertTrue(any("19.04" in r["explanation"] for r in items))
        self.assertTrue(any("20.04" in r["explanation"] for r in items))

    def test_unrelated_operations_with_independent_dates_keep_their_own_checks(self):
        items = deadlines(
            [
                "Выполнить проверку стеллажей до 17 апреля.",
                "Выполнить замену секций до 19 апреля.",
            ],
            [
                "Проверка стеллажей выполнена 18 апреля.",
                "Замена секций выполнена 19 апреля.",
            ],
        )
        self.assertCountEqual(
            [(r["source"], r["evidence"], r["verdict"]) for r in items],
            [
                ("application:1", ["report:1"], "conflict"),
                ("application:2", ["report:2"], "covered"),
            ],
        )

    def test_repeated_field_label_does_not_merge_independent_work_items(self):
        items = deadlines(
            [
                "Подготовить сводку. Срок выполнения: 15 апреля.",
                "Собрать шкаф. Срок выполнения: 18 апреля.",
            ],
            ["Сводка подготовлена 16 апреля.", "Шкаф собран 18 апреля."],
        )
        self.assertCountEqual(
            [(r["source"], r["evidence"], r["verdict"]) for r in items],
            [
                ("application:1", ["report:1"], "conflict"),
                ("application:2", ["report:2"], "covered"),
            ],
        )

    def test_unclear_date_points_to_the_event_instead_of_the_cover(self):
        (item,) = deadlines(
            ["Срок оказания услуг: 23 мая."],
            ["Введение.", "Услуги оказаны в мае."],
        )
        self.assertEqual(item["verdict"], "manual")
        self.assertEqual(item["evidence"], ["report:2"])

    def test_missing_dates_do_not_generate_repeated_reviews_with_unrelated_refs(self):
        (item,) = deadlines(
            ["Срок окончания работ: 17 апреля.", "Срок сдачи отчёта: 19 апреля."],
            ["Оглавление.", "Данные измерений собраны."],
        )
        self.assertEqual(item["verdict"], "manual")
        self.assertEqual(
            {item["source"], *item["evidence"]}, {"application:1", "application:2"}
        )

    def test_deadlines_for_independent_objects_are_compared_by_id_not_order(self):
        result = deadlines(
            [
                "Для объекта № Л-30 срок окончания работ: 13.11.2030.",
                "Для объекта № Р-62 срок окончания работ: 16.11.2030.",
            ],
            [
                "Для объекта № Р-62 срок выполнения работ по заявке: 16.11.2030.",
                "Для объекта № Л-30 срок выполнения работ по заявке: 11.11.2030.",
            ],
        )
        self.assertCountEqual(
            [(r["source"], r["evidence"], r["verdict"]) for r in result],
            [
                ("application:1", ["report:2"], "conflict"),
                ("application:2", ["report:1"], "covered"),
            ],
        )

    def test_two_objects_in_one_paragraph_keep_distinct_discrepancies(self):
        result = deadlines(
            [
                "Для объекта № 3 срок выполнения работ: 10.11.2030. Для объекта № 4 срок выполнения работ: 13.11.2030."
            ],
            [
                "Для объекта № 4 срок окончания работ: 10.11.2030. Для объекта № 3 срок окончания работ: 11.11.2030."
            ],
        )
        self.assertEqual([r["verdict"] for r in result], ["conflict", "conflict"])
        self.assertNotEqual(result[0]["explanation"], result[1]["explanation"])

    def test_wrapped_source_is_part_of_the_evidence_but_not_the_fact(self):
        (item,) = deadlines(
            ["Срок выполнения работ до 18 мая 2036 года."],
            ["Описание поставки.", "По заявке", "срок окончания работ:", "22.05.2036."],
        )
        self.assertEqual(item["verdict"], "conflict")
        self.assertEqual(item["evidence"], ["report:2", "report:3", "report:4"])

    def test_uncertain_quote_does_not_cancel_documented_lateness(self):
        items = deadlines(
            ["Срок выполнения работ: 16.09.2032."],
            [
                "Срок по заявке: 16.09.2032 или 18.09.2032.",
                "Работы завершены 21.09.2032.",
            ],
        )
        self.assertCountEqual(
            [(r["verdict"], r["evidence"]) for r in items],
            [("manual", ["report:1"]), ("conflict", ["report:2"])],
        )

    def test_general_label_and_explicit_object_do_not_duplicate_the_decision(self):
        items = deadlines(
            ["Срок завершения работ: 04.08.2033."],
            [
                "В заявке срок окончания работ: 08.08.2033.",
                "Дата выполнения: 03.08.2033.",
            ],
            ["Срок выполнения: 04.08.2033."],
        )
        self.assertCountEqual(
            [item["verdict"] for item in items], ["conflict", "covered"]
        )

    def test_actual_end_and_submission_are_not_restatements_of_a_due_date(self):
        (item,) = deadlines(
            ["Срок выполнения работ: 08.12.2032."],
            [
                "Фактический срок окончания работ: 02.12.2032.",
                "Отчёт передан 10.12.2032.",
            ],
        )
        self.assertEqual(item["verdict"], "covered")
        self.assertEqual(item["evidence"], ["report:1"])
        self.assertIn("фактически", item["explanation"])
