import unittest

from auditor.documents import Document, Fragment
from auditor.qwen_evidence import assess
from auditor.rules import run_rules


def audit(requirement, *report):
    def document(role, lines):
        return Document(
            role,
            role,
            [Fragment(f"{role}:{i}", role, text) for i, text in enumerate(lines, 1)],
        )

    return run_rules(
        {
            "specification": document("specification", [requirement]),
            "report": document("report", report),
        }
    )


def decisions(result, code="task_scope"):
    return [item for item in result["comparisons"] if item["code"] == code]


class CompletionTests(unittest.TestCase):
    def test_headerless_rows_and_paragraphs_give_the_same_decision(self):
        def as_document(role, suffix, text):
            ref = f"{role}:1"
            row = Fragment(ref, "строка 1", text)
            if suffix == "xlsx":
                row.cells = [Fragment(ref + ":C1", "C1", text)]
            elif suffix == "pdf":
                row.page = 1
            return Document(role, f"test.{suffix}", [row])

        formats = ("docx", "pdf", "xlsx")
        task = "Задача № 3. Проверить насос"
        for source in formats:
            for report in formats:
                for plan, fact, expected in (
                    (task, "Задача № 3. Насос не проверен", "conflict"),
                    (task, "Задача № 3. Насос будет проверен", "manual"),
                    (task, "Задача № 3. Насос проверен", "covered"),
                    (
                        "Монтаж стенда.",
                        "Монтаж стенда выполнен, но лишь частично из-за дождя",
                        "manual",
                    ),
                    (
                        "Осмотр клапана.",
                        "Осмотр клапана проведён в процессе ремонта",
                        "covered",
                    ),
                    ("Отполировать линзы.", "Линзы не отполированы.", "conflict"),
                ):
                    with self.subTest(source=source, report=report, fact=fact):
                        docs = {
                            "specification": as_document("specification", source, plan),
                            "report": as_document("report", report, fact),
                        }
                        result = run_rules(docs)
                        (item,) = decisions(result)
                        self.assertEqual(item["verdict"], expected)
                        self.assertEqual(item["source"], "specification:1")
                        self.assertEqual(item["evidence"], ["report:1"])
                        if expected == "conflict":
                            self.assertEqual(
                                result["coverage"]["by_code"]["task_scope"],
                                {"failed": 1},
                            )

    def test_headerless_row_uses_text_cells_even_next_to_a_formula(self):
        requirement = "Задача № 3. Проверить насос"
        plan = Document(
            "specification",
            "plan.docx",
            [Fragment("specification:1", "1", requirement)],
        )
        for fact, expected in (
            ("Насос не проверен", "conflict"),
            ("Насос проверен", "covered"),
        ):
            for first in (True, False):
                with self.subTest(fact=fact, formula_first=first):
                    literal = Fragment("report:1:B1", "B1", "Задача № 3. " + fact)
                    address = "A1" if first else "C1"
                    formula = Fragment(
                        f"report:1:{address}",
                        address,
                        '="Насос не проверен"',
                        formula='="Насос не проверен"',
                    )
                    cells = [formula, literal] if first else [literal, formula]
                    row = Fragment(
                        "report:1", "1", " ".join(c.text for c in cells), cells=cells
                    )
                    report = Document("report", "facts.xlsx", [row])
                    result = run_rules({"specification": plan, "report": report})
                    (item,) = decisions(result)
                    self.assertEqual(item["verdict"], expected)
                    self.assertEqual(item["evidence"], ["report:1"])
                    self.assertNotIn(formula.text, item["explanation"])

    def test_explanation_does_not_detach_the_qualifier(self):
        for reason in (
            "(60%)",
            "(72,5 %)",
            "из-за дождя",
            "по причине задержки",
            "поскольку не хватило времени",
        ):
            with self.subTest(reason=reason):
                result = audit(
                    "Монтаж стенда.",
                    f"Монтаж стенда выполнен, но лишь частично {reason}.",
                )
                self.assertEqual([x["verdict"] for x in decisions(result)], ["manual"])

    def test_work_status_overrides_a_matching_title(self):
        for prefix in ("", "Задача № 17: "):
            for status, expected in (
                ("ещё не начата", "conflict"),
                ("не была начата", "conflict"),
                ("не начиналась", "conflict"),
                ("будет выполнена", "manual"),
                ("запланирована", "manual"),
                ("выполняется", "manual"),
                ("выполнена частично", "manual"),
                ("выполнена не в полном объёме", "manual"),
                ("не выполнена полностью", "manual"),
                ("выполнена лишь на 72,5 %", "manual"),
                ("проведена на 50 процентов", "manual"),
                ("проведена наполовину", "manual"),
                ("выполнена, готовность составляет 85 %", "manual"),
                ("выполнена, но только частично", "manual"),
                ("возможно, не выполнена", "manual"),
                ("выполнена на 100 %", "covered"),
                ("успешно завершена", "covered"),
                ("начата и завершена", "covered"),
            ):
                with self.subTest(prefix=prefix, status=status):
                    result = audit(
                        prefix + "Проверка клапана.",
                        prefix + f"Проверка клапана {status}.",
                    )
                    self.assertEqual(
                        [item["verdict"] for item in decisions(result)], [expected]
                    )

    def test_status_column_and_separate_statement_keep_their_sources(self):
        for status, expected in (
            ("Не начаты", "conflict"),
            ("Будут проведены", "manual"),
            ("В работе", "manual"),
            ("Готовность 80%", "manual"),
            ("Выполнены не полностью", "manual"),
        ):
            for report in (
                ("№ задачи", "Работа", "Статус", "7", "Испытания реле", status),
                ("Задача № 7. Испытания реле.", f"Статус: {status}."),
            ):
                with self.subTest(report=report):
                    result = audit("Задача № 7. Испытания реле.", *report)
                    (item,) = decisions(result)
                    self.assertEqual(item["verdict"], expected)
                    self.assertIn(f"report:{len(report)}", item["evidence"])
                    self.assertIn(status.lower(), item["explanation"].lower())

    def test_status_is_distinct_from_the_title_without_a_known_verb(self):
        for suffix, expected in (
            (" ещё не начата.", "conflict"),
            (" выполнена на 60%.", "manual"),
            (". Работа будет выполнена 12.06.2027.", "manual"),
            (". Будет выполнена позднее.", "manual"),
            (" выполнена.", "covered"),
        ):
            with self.subTest(suffix=suffix):
                title = "Работа: пайка микросхемы"
                result = audit(title + ".", title + suffix)
                self.assertEqual([x["verdict"] for x in decisions(result)], [expected])

    def test_status_is_local_to_the_requested_action(self):
        plan = "Задача № 3. Проверить насос."
        for extra in (
            "Ремонт двигателя не начат.",
            "Ремонт насоса не начат.",
            "Покраска корпуса выполнена частично.",
            "Проверка вентилятора будет выполнена позднее.",
            "Копию протокола направим завтра.",
        ):
            with self.subTest(extra=extra):
                result = audit(plan, "Задача № 3. Насос проверен.", extra)
                self.assertEqual([x["verdict"] for x in decisions(result)], ["covered"])

    def test_denial_requires_a_certain_match(self):
        for prefix, fact in (
            ("", "Проверка клапана, возможно, не выполнена."),
            ("Задача № 9. ", "Ремонт клапана не начат."),
            ("Задача № 9. ", "Проверка компрессора не начата."),
        ):
            with self.subTest(fact=fact):
                result = audit(prefix + "Проверка клапана.", prefix + fact)
                self.assertEqual([x["verdict"] for x in decisions(result)], ["manual"])

    def test_pending_continuation_does_not_complete_a_compound_task(self):
        result = audit(
            "Задача № 4. Установить насос и проверить датчик.",
            "Задача № 4. Насос установлен.",
            "Датчик будет проверен.",
        )
        (item,) = decisions(result)
        self.assertEqual(item["verdict"], "manual")
        self.assertIn("report:2", item["evidence"])

    def test_nonfinal_date_is_not_an_actual_completion_date(self):
        result = audit(
            "Задача № 8. Монтаж антенны. Срок: 12.05.2027.",
            "Задача № 8. Монтаж антенны будет выполнен 20.05.2027.",
        )
        self.assertEqual([x["verdict"] for x in decisions(result)], ["manual"])
        self.assertTrue(
            all(x["verdict"] == "manual" for x in decisions(result, "task_deadline"))
        )

    def test_prose_cannot_infer_a_missing_sibling_from_a_pending_item(self):
        for status in (
            "будут отполированы",
            "отполированы частично",
            "отполированы, но лишь частично",
            "отполированы. Готовность 80%",
        ):
            with self.subTest(status=status):
                result = audit("Отполировать линзы и призмы.", f"Линзы {status}.")
                self.assertEqual(decisions(result, "task_missing"), [])
                self.assertEqual([x["verdict"] for x in decisions(result)], ["manual"])

    def test_completed_work_survives_unrelated_qualifiers(self):
        for plan, fact in (
            ("Проверить насос.", "Насос проверен не позднее 20 мая."),
            ("Проверить насос.", "Насос проверен, протокол направим позднее."),
            ("Проверить насос.", "Насос проверен, ремонт насоса не начат."),
            ("Монтаж панели.", "Монтаж панели выполнен. Акт будет подписан позже."),
            ("Осмотр клапана.", "Осмотр клапана проведён, оплата частичная."),
            ("Осмотр клапана.", "Осмотр клапана проведён в процессе эксплуатации."),
            ("Осмотр клапана.", "Осмотр клапана проведён в процессе ремонта."),
            ("Частичная замена кровли.", "Частичная замена кровли выполнена."),
        ):
            with self.subTest(fact=fact):
                result = audit(plan, fact)
                self.assertEqual([x["verdict"] for x in decisions(result)], ["covered"])


class AttachmentStatusTests(unittest.TestCase):
    def test_a_promised_delivery_time_is_not_a_record(self):
        for title, subject in (
            ("выгрузку журнала событий", "Выгрузка журнала событий"),
            ("выписку реестра платежей", "Выписка реестра платежей"),
        ):
            for report in (
                (f"{subject} будет направлена 18.06.2027 14:30.",),
                (f"Будет предоставлена {subject.lower()} 18.06.2027 14:30.",),
                (f"{title} пришлём 18.06.2027 14:30.",),
                (f"Предоставим {title} 18.06.2027 14:30.",),
                (subject + ".", "Файл отправят 18.06.2027 14:30."),
                (subject + ".", "Планируется передача 18.06.2027 14:30."),
                (subject + ".", "Срок отправки 18.06.2027 14:30."),
                (subject + ".", "18.06.2027 14:30."),
            ):
                with self.subTest(report=report):
                    result = audit(f"Приложить {title}.", *report)
                    (item,) = decisions(result, "task_attachment")
                    self.assertEqual(item["verdict"], "manual")

    def test_actual_record_is_independent_of_promised_copy(self):
        for record in (
            "18.06.2027 14:30 | Датчик | Восстановлена связь.",
            "18.06.2027 14:30 | Сервис | Задание не выполнено.",
            "18.06.2027 14:30 Вход пользователя.",
        ):
            with self.subTest(record=record):
                result = audit(
                    "Приложить выгрузку журнала событий.",
                    "Выгрузка журнала событий.",
                    record,
                    "Копию пришлём 19.06.2027 12:00.",
                )
                (item,) = decisions(result, "task_attachment")
                self.assertEqual(item["verdict"], "covered")
                self.assertEqual(item["evidence"], ["report:1", "report:2"])


class CitationStatusTests(unittest.TestCase):
    def test_quote_does_not_hide_a_completion_qualifier(self):
        source = "Монтаж стенда"
        quote = "Монтаж стенда выполнен,"
        for tail in (
            "но лишь частично.",
            "но лишь частично (60%)",
            "но лишь частично (72,5 %).",
            "но лишь частично из-за дождя.",
            "только на 40 %.",
            "готовность 75%.",
            "в неполном объёме.",
            "но не целиком.",
        ):
            with self.subTest(tail=tail):
                report = quote + " " + tail
                for citation in (quote, report):
                    verdict, _ = assess(source, "covered", source, citation, [report])
                    self.assertEqual(verdict, "manual")

    def test_qualifier_of_another_action_does_not_cancel_valid_proof(self):
        source = "Монтаж стенда"
        fact = "Монтаж стенда выполнен."
        for tail in (
            "Демонтаж стенда выполнен частично.",
            "Демонтаж стенда выполнен, но частично.",
            "Сборка рамы отложена.",
            "Акт готов частично.",
        ):
            with self.subTest(tail=tail):
                verdict, _ = assess(
                    source, "covered", source, fact, [fact + " " + tail]
                )
                self.assertEqual(verdict, "covered")
