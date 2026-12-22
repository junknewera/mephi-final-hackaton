import unittest

from auditor.rules import run_rules
from tests.test_text_consistency import audit, checks


class WrappedAccessTests(unittest.TestCase):
    task = "Задание № Э-318. "
    plan = task + "Предоставить доступ к путеводителю только для чтения."
    intro = task + "Доступ к путеводителю предоставлен."

    def test_detached_status_modifies_the_permission(self):
        for title, status in (
            ("Выдача права на редактирование", "отменена."),
            ("Назначение прав на изменение", "было отменено."),
            ("Предоставление права редактирования", "не выполнено."),
            ("Права на редактирование", "не выданы."),
        ):
            for rows in (
                [title + " " + status],
                [title, status],
                [title, status.capitalize()],
            ):
                with self.subTest(rows=rows):
                    result = audit(self.plan, [self.intro, *rows])
                    self.assertNotIn("conflict", [c[0] for c in checks(result)])

    def test_grant_and_denial_of_the_requested_access_remain_distinct(self):
        for title, ending in (
            ("Право на изменение", "выдано."),
            ("Назначение прав на редактирование", "завершено."),
            ("Выдача права на изменение", "осуществлена."),
            ("Права на редактирование", "Предоставлены."),
        ):
            with self.subTest(title=title):
                result = audit(self.plan, [self.intro, title, ending])
                self.assertEqual(
                    checks(result),
                    [
                        (
                            "conflict",
                            "specification:1",
                            "report:1",
                            "report:2",
                            "report:3",
                        )
                    ],
                )
        cancelled = audit(self.plan, [self.task + "Доступ к путеводителю", "отменён."])
        self.assertEqual(
            checks(cancelled), [("conflict", "specification:1", "report:1", "report:2")]
        )

    def test_a_status_with_its_own_subject_does_not_cancel_a_grant(self):
        for unrelated in (
            "Резервная выгрузка отменена.",
            "Задача № Ж-94. Работа отменена.",
        ):
            result = audit(
                self.plan, [self.intro, "Право на изменение выдано.", unrelated]
            )
            self.assertEqual(
                checks(result),
                [("conflict", "specification:1", "report:1", "report:2")],
            )


class AccessScopeTests(unittest.TestCase):
    task = "Задание № Ю-62. "
    restriction = "Запретить группе Кураторы изменение экспонатов павильона."

    def compare(self, plan, report, *, conflict, sources=None):
        def numbered(text):
            first, *rest = text if isinstance(text, list) else [text]
            return [self.task + first, *rest]

        result = audit(numbered(plan), numbered(report))
        if not conflict:
            self.assertNotIn("conflict", [row[0] for row in checks(result)])
            return
        refs = sources or ["specification:1", "report:1"]
        self.assertEqual(checks(result), [("conflict", *refs)])
        findings = [
            f
            for f in run_rules(result.documents)["findings"]
            if f["code"] == "task_scope"
        ]
        self.assertEqual(
            [(f["type"], f["sources"]) for f in findings], [("conflict", refs)]
        )

    def test_assignment_in_either_voice_and_word_order(self):
        for name in ("Кураторы", "«Кураторы»"):
            for statement in (
                "Группе Кураторы назначены права на изменение экспонатов павильона.",
                "Группе Кураторы присвоено право редактирования экспонатов павильона.",
                "Право на изменение экспонатов павильона предоставлено группе Кураторы.",
                "Права на редактирование экспонатов павильона группе Кураторы выдали.",
                "Оператор назначил группе Кураторы право изменять экспонаты павильона.",
                "Группа Кураторы получила право на изменение экспонатов павильона.",
                "В павильоне группе Кураторы разрешили редактировать экспонаты.",
            ):
                with self.subTest(name=name, statement=statement):
                    self.compare(
                        self.restriction.replace("Кураторы", name),
                        statement.replace("Кураторы", name),
                        conflict=True,
                    )

    def test_matching_parent_does_not_replace_the_object(self):
        for target, conflict in (
            ("экспонатов павильона", True),
            ("стендов павильона", False),
            ("экспонатов музея", False),
            ("экспонатов", False),
            ("", False),
        ):
            for granted in ("выданы", "назначены"):
                with self.subTest(target=target, granted=granted):
                    report = (
                        f"Группе Кураторы {granted} права на изменение {target}".strip()
                        + "."
                    )
                    self.compare(self.restriction, report, conflict=conflict)

    def test_resource_in_a_separate_clause_and_local_object(self):
        plan = [
            "Предоставить группе Штурманы доступ к маршруту.",
            "Запретить этой группе редактирование меток.",
        ]
        context = "Группе Штурманы открыт доступ к маршруту."
        for resource, target, conflict in (
            ("маршруту", "метки", True),
            ("маршруту", "метки маршрута", True),
            ("маршруту", "границы", False),
            ("маршруту", "метки альбома", False),
            ("альбому", "метки", False),
        ):
            with self.subTest(resource=resource, target=target):
                self.compare(
                    plan,
                    [
                        context.replace("маршруту", resource),
                        "Этой группе присвоено право",
                        f"изменять {target}.",
                    ],
                    conflict=conflict,
                    sources=[
                        "specification:1",
                        "specification:2",
                        "report:1",
                        "report:2",
                        "report:3",
                    ],
                )

    def test_read_only_protects_the_whole_resource(self):
        plan = "Группе Медики предоставить доступ к дневнику только для чтения."
        for report, conflict in (
            (
                "Группе Медики назначено право на редактирование прогнозов дневника.",
                True,
            ),
            ("Группе Медики предоставлено право изменять прогнозы в дневнике.", True),
            ("В дневнике группе Медики разрешено изменение прогнозов.", True),
            (
                "Группе Медики назначено право на редактирование прогнозов календаря.",
                False,
            ),
            ("Группе Медики назначено право на редактирование прогнозов.", False),
            ("Группе Медики открыт доступ к дневнику только для чтения.", False),
        ):
            with self.subTest(report=report):
                self.compare(plan, report, conflict=conflict)

    def test_recipient_commitment_and_task_are_independent(self):
        for statement in (
            "Группе Посетители назначены права на изменение экспонатов павильона.",
            "Назначены права на изменение экспонатов павильона.",
            "Группе Кураторы права на изменение экспонатов павильона не присвоены.",
            "Группе Кураторы будут назначены права на изменение экспонатов павильона.",
            "Группе Кураторы планируется выдать право изменять экспонаты павильона.",
            "Группе Кураторы отозваны права на изменение экспонатов павильона.",
            "Группе Кураторы выданы права чтения без права на изменение экспонатов павильона.",
            "Группе Кураторы выдан доступ к павильону.",
            "Группе Кураторы назначены права на изменение экспонатов павильона?",
        ):
            with self.subTest(statement=statement):
                self.compare(self.restriction, statement, conflict=False)
        grant = "Группе Кураторы назначены права на изменение экспонатов павильона."
        self.compare(
            "Изменение экспонатов павильона группе Кураторы не запрещено.",
            grant,
            conflict=False,
        )
        result = audit(self.task + self.restriction, "Задание № Ю-26. " + grant)
        self.assertNotIn("conflict", [row[0] for row in checks(result)])

    def test_sender_and_late_recipient_cannot_inherit_the_restriction(self):
        context = "Группе Кураторы предоставлен доступ к павильону."
        for report in (
            "Группа Кураторы выдала права на изменение экспонатов павильона.",
            [context, "Права на изменение экспонатов павильона выданы посетителям."],
            [
                context,
                "Обновлён путеводитель.",
                "Выданы права на изменение экспонатов.",
            ],
            [context, "Группе Стажёры выданы права на изменение экспонатов павильона."],
        ):
            with self.subTest(report=report):
                self.compare(self.restriction, report, conflict=False)

    def test_assignment_must_apply_to_the_permission_itself(self):
        for intro, conflict in (
            ("Группе Кураторы назначены полные права", True),
            ("Новые права предоставлены группе Кураторы", True),
            ("Группа Кураторы наделена правом", True),
            ("Группе Кураторы назначена проверка прав", False),
            ("Группе Кураторы назначен консультант с правом", False),
            ("Группа Кураторы получила запрос на право", False),
            ("Сотруднику группы Кураторы выдано право", False),
            ("Если заявка согласована, группе Кураторы назначены права", False),
        ):
            with self.subTest(intro=intro):
                self.compare(
                    self.restriction,
                    intro + " на изменение экспонатов павильона.",
                    conflict=conflict,
                )

    def test_modifiers_belong_to_their_own_nouns(self):
        plan = "Группе Ревизоры запрещено изменение плановых сроков проекта."
        for phrase, conflict in (
            ("плановые сроки проекта", True),
            ("плановые сроки в проекте", True),
            ("плановые показатели проекта", False),
            ("фактические сроки проекта", False),
            ("сроки проекта", False),
            ("плановые сроки другого проекта", False),
        ):
            with self.subTest(phrase=phrase):
                self.compare(
                    plan,
                    f"Группе Ревизоры присвоено право изменять {phrase}.",
                    conflict=conflict,
                )

    def test_restriction_on_a_resource_is_not_inherited_by_another(self):
        plan = "Группе Инспекторы доступ к ведомости только на чтение."
        for phrase, conflict in (
            ("правила ведомости", True),
            ("надбавки ведомости", True),
            ("надбавки другой ведомости", False),
            ("правила другой ведомости", False),
        ):
            with self.subTest(phrase=phrase):
                self.compare(
                    plan,
                    f"Группе Инспекторы разрешено изменять {phrase}.",
                    conflict=conflict,
                )
