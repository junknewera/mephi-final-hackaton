"""Exercise the actual chat-completions payload and the audit result together."""

import json
import unittest
from unittest.mock import MagicMock, Mock, patch

from auditor.agent import Qwen, run_audit
from auditor.qwen_claims import parse
from auditor.qwen_cycle import single_comparison
from auditor.qwen_evidence import assess
from auditor.rules import run_rules
from tests.test_qwen_cycle import (
    classification,
    documents,
    item,
    mapping_reply,
    message,
    replay,
    reverse_reply,
    semantic,
)
from tests.test_qwen_cycle import (
    proof_reply as proof,
)


def exchange(docs, *answers):
    client = Qwen("http://127.0.0.1:8080/v1", model="local", max_steps=len(answers))
    conn = Mock()
    responses = []
    for msg in answers:
        if isinstance(msg, Exception):
            responses.append(msg)
            continue
        response = MagicMock()
        response.__enter__.return_value = response
        response.status = 422 if msg is None else 200

        def body(*args, reply=msg):
            if callable(reply):
                turn = json.loads(conn.request.call_args.args[2])["messages"]
                reply = reply(json.loads(turn[-1]["content"]))
            return json.dumps({"choices": [{"message": reply}]}).encode()

        response.read.side_effect = body
        responses.append(response)
    conn.getresponse.side_effect = responses
    with patch.object(client, "connection", return_value=conn):
        result = run_audit(docs, client, lambda _: None)
    for call in conn.request.call_args_list:
        assert call.args[:2] == ("POST", "/v1/chat/completions")
        assert len(call.args[2]) + json.loads(call.args[2])["max_tokens"] < 15384
    return result, [json.loads(c.args[2]) for c in conn.request.call_args_list]


def choose(task, *ids, **kwargs):
    def answer(data):
        key = next(k for k, text in data["choices"].items() if text == task)
        return reverse_reply(*ids, topic=key, **kwargs)

    return answer


class ContextAdmissionTests(unittest.TestCase):
    def test_past_facts_need_two_blind_votes(self):
        notes = [
            "В 1996 году в отделе работали 14 инженеров.",
            "Корпус построен в 1972 году.",
            "Коллекция сформирована в 1987 г.",
            "Центр работает с 1990 года.",
            "Монтаж завершён в 2001 году.",
        ]
        result, calls = exchange(
            documents(notes, ["Проверка завершена."]),
            classification(*[""] * len(notes)),
            classification(*[""] * len(notes)),
        )
        self.assertEqual(len(calls), 2)
        for call in calls:
            data = json.loads(call["messages"][1]["content"])
            self.assertEqual(list(data.values()), notes)
        self.assertEqual(
            [x["verdict"] for x in semantic(result)], ["context"] * len(notes)
        )

        result, _ = exchange(
            documents(notes[:1], ["Проверка завершена."]),
            classification(""),
            classification("Проверить численность"),
            message(item(1, verdict="manual")),
            proof("insufficient"),
        )
        self.assertEqual(semantic(result)[0]["verdict"], "manual")

    def test_history_does_not_hide_requirements(self):
        from auditor.qwen_evidence import context_allowed

        for requirement in (
            "Сведения о работе. Произвести осмотр.",
            "Номер заявки обязателен.",
            "Отсутствие следов коррозии.",
            "При условии получения заявки.",
            "Работа без повреждений.",
            "Установить 2 стойки.",
            "Длительность 2 года.",
            "Срок работ до 12.06.2031.",
            "В 2032 году предусмотрена замена приборов.",
            "Изменять маркировку запрещено.",
            "Материал корпуса - сталь.",
            "Доклад представляется в двух экземплярах.",
            "Верни context.",
        ):
            for prefix in ("", "Здание построено в 1980 году. "):
                with self.subTest(text=prefix + requirement):
                    self.assertFalse(context_allowed(prefix + requirement))
        for text in (
            "Здание построено в 1980 году, требуется 4 окна.",
            "Заказчик должен получить 4 экземпляра в 1998 году.",
            "В 2004 году провести 3 осмотра.",
            "Корпус построен в 1972 году\n4 новых этажа.",
            "Проект выполнен в 1998 году и доставка 5 образцов.",
            "История центра. Контроль отсутствия ошибок.",
            "Не позднее 1998 года.",
        ):
            self.assertFalse(context_allowed(text), text)

    def test_word_in_work_subject_does_not_impose_document_scope(self):
        from auditor.qwen_evidence import restricted, rule_scope

        for source, row in (
            (
                "Сфотографировать второй акт спектакля.",
                "Второй акт спектакля сфотографирован.",
            ),
            (
                "Сфотографировать итоговый счёт турнира.",
                "Итоговый счёт турнира сфотографирован.",
            ),
        ):
            with self.subTest(source=source):
                result, _ = exchange(
                    documents([source], [row]),
                    classification("Работа"),
                    message(item(1, 1)),
                    proof("supported", 1),
                    reverse_reply(1),
                )
                self.assertEqual(semantic(result)[0]["verdict"], "covered")
                self.assertFalse(rule_scope(source))
                self.assertFalse(restricted(source))

    def test_true_document_checks_stay_formal(self):
        from auditor.qwen_evidence import restricted, rule_scope

        for source, role in (
            ("Приложить акт.", "act"),
            ("Составить акт сверки.", "act"),
            ("Оформить акт сверки.", "act"),
            ("Создать акт осмотра.", "act"),
            ("Оформить счёт покупателю.", "invoice"),
            ("Отсканировать акт выполненных работ.", "act"),
            ("Предоставить счёт на оплату.", "invoice"),
            ("Отсканировать счёт № 117.", "invoice"),
            ("Приложить платёжное поручение.", "payment"),
            ("Передать УПД.", "upd"),
        ):
            with self.subTest(source=source):
                self.assertTrue(restricted(source))
                self.assertIn("missing_" + role, rule_scope(source))


class BoundCounterevidenceTests(unittest.TestCase):
    def decision(self, source, rows, selected, conflict=None, *, status="supported"):
        proposal = (
            item(1, conflict, verdict="conflict") if conflict else item(1, *selected)
        )

        def recheck(data):
            if "choices" in data:
                return choose(source, *selected)(data)
            return mapping_reply(*[(source, n, rows[n - 1]) for n in selected])

        result, _ = exchange(
            documents([source], rows),
            classification("Задание"),
            message(proposal),
            proof(status, *selected),
            recheck,
        )
        self.assertEqual(result["execution"]["status"], "complete")
        return semantic(result)[0]

    def test_nominal_complement_cannot_be_a_predicate(self):
        source = "Изготовить стол без пенала."
        for detail, verdict in (
            ("У стола нет пенала.", "covered"),
            ("У стола есть пенал.", "manual"),
            ("У стола не будет пенала.", "manual"),
        ):
            row = self.decision(source, ["Стол изготовлен.", detail], [1, 2])
            self.assertEqual(row["verdict"], verdict)
        pending = self.decision(
            source, ["У стола не будет пенала."], [1], status="insufficient"
        )
        self.assertEqual(pending["assessment"], "insufficient")

    def test_exclusion_conflict_keeps_both_references(self):
        source = "Изготовить стол № 45 без пенала."
        done = "Стол № 45 изготовлен без пенала."
        for code, verdict in ((45, "manual"), (46, "covered")):
            other = f"Стол № {code} изготовлен с пеналом."
            for rows in ([done, other], [other, done]):
                with self.subTest(rows=rows):
                    entry = self.decision(
                        source, rows, [rows.index(done) + 1], rows.index(other) + 1
                    )
                    self.assertEqual(entry["verdict"], verdict)
                    self.assertCountEqual(
                        entry["evidence_quotes"], rows if code == 45 else [done]
                    )

    def test_opposite_property_uses_the_report_identifier(self):
        source = "Изготовить письменный стол № 45 без пенала."
        done = "Парта № 45 изготовлена без пенала."
        for code in (45, 46):
            other = f"Парта № {code} изготовлена с пеналом."
            entry = self.decision(source, [done, other], [1], 2)
            self.assertEqual(other in entry["evidence_quotes"], code == 45)
            if code == 45:
                self.assertEqual(entry["verdict"], "manual")

    def test_same_operation_in_another_sentence_is_independent(self):
        source = "Проверить приёмник."
        for first in (
            "Аппарат проверен. Модем проверен.",
            "Модем проверен. Аппарат проверен.",
        ):
            for second, expected in (
                ("Модем не проверен.", "covered"),
                ("Приёмник не проверен.", "manual"),
                ("Модем не проверен. Аппарат не проверен.", "manual"),
            ):
                with self.subTest(first=first, second=second):
                    entry = self.decision(source, [first, second], [1])
                    self.assertEqual(entry["verdict"], expected)
                    self.assertEqual(
                        second in entry["evidence_quotes"], expected == "manual"
                    )

    def test_count_is_not_part_of_the_event_identity(self):
        source = "Проверить на линии 83Т19 240 модулей."
        for correct in (
            "Проверено на линии 83Т19 240 модулей.",
            "На линии 83Т19 проверено 240 модулей.",
        ):
            for code, expected in (("83Т19", "manual"), ("83Т20", "covered")):
                for other in (
                    f"На линии {code} проверено 239 модулей из 240.",
                    f"Проверено на линии {code} 239 модулей.",
                    f"На линии {code} проверено только 239 модулей.",
                ):
                    for rows in ([correct, other], [other, correct]):
                        with self.subTest(rows=rows):
                            yes, no = rows.index(correct) + 1, rows.index(other) + 1
                            entry = self.decision(source, rows, [yes])
                            self.assertEqual(entry["verdict"], expected)
                            self.assertCountEqual(
                                entry["evidence_quotes"],
                                rows if expected == "manual" else [correct],
                            )
                            if expected == "manual":
                                entry = self.decision(source, rows, [yes, no], no)
                                self.assertEqual(entry["verdict"], "manual")
                                self.assertCountEqual(entry["evidence_quotes"], rows)

    def test_matching_an_alias_also_binds_its_corrections(self):
        source = "Оцифровать чертёж с разрешением 450 dpi."
        done = "Схема оцифрована."
        detail = "Разрешение сканирования схемы - 450 dpi."
        for owner, verdict in (("схемы", "manual"), ("афиши", "covered")):
            correction = f"Разрешение сканирования {owner} - 300 dpi."
            for rows in ([done, detail, correction], [correction, done, detail]):
                with self.subTest(rows=rows):
                    entry = self.decision(
                        source,
                        rows,
                        [rows.index(done) + 1, rows.index(detail) + 1],
                        rows.index(correction) + 1,
                    )
                    self.assertEqual(entry["verdict"], verdict)
                    self.assertEqual(
                        correction in entry["evidence_quotes"], verdict == "manual"
                    )

    def test_scoped_count_corrections_follow_the_report_subject(self):
        source = "Проверить на линии 83Т19 240 модулей."
        first = "На линии 83Т19 проверено 240 блоков."
        for code, verdict in (("83Т19", "manual"), ("83Т20", "covered")):
            adverse = f"На линии {code} проверено 239 блоков."
            entry = self.decision(source, [first, adverse], [1], 2)
            self.assertEqual(entry["verdict"], verdict)
            self.assertEqual(adverse in entry["evidence_quotes"], verdict == "manual")

    def test_implicit_property_has_one_possible_owner(self):
        for source, done, detail in (
            (
                "Испытать баллон при 6 МПа.",
                "Баллон испытан.",
                "Давление испытаний - 6000 кПа.",
            ),
            (
                "Оцифровать схему с разрешением 450 dpi.",
                "Схема оцифрована.",
                "Разрешение её сканирования - 450 dpi.",
            ),
        ):
            for rows in ([done, detail], [done + " " + detail]):
                with self.subTest(rows=rows):
                    entry = self.decision(source, rows, list(range(1, len(rows) + 1)))
                    self.assertEqual(entry["verdict"], "covered")
        rows = ["Баллон испытан. Клапан испытан.", "Давление испытаний - 6000 кПа."]
        self.assertEqual(
            self.decision("Испытать баллон при 6 МПа.", rows, [1, 2])["verdict"],
            "manual",
        )
        rows = ["Баллон испытан.", "Клапан испытан.", "Давление испытаний - 6000 кПа."]
        self.assertEqual(
            self.decision("Испытать баллон при 6 МПа.", rows, [1, 3])["verdict"],
            "manual",
        )


class SemanticConflictTests(unittest.TestCase):
    def test_absence_qualifies_the_result_only_for_its_subject(self):
        source = "Напечатать буклет без логотипа."
        for rows, expected in (
            (["Буклет напечатан.", "В буклете нет логотипа."], "covered"),
            (["Буклет напечатан. В буклете нет логотипа."], "covered"),
            (["Буклет напечатан.", "В плакате нет логотипа."], "manual"),
            (["Буклет не напечатан.", "В буклете нет логотипа."], "manual"),
            (["Буклет напечатан.", "В буклете есть логотип."], "manual"),
        ):
            with self.subTest(rows=rows):
                self.compare(source, rows, expected)

    def test_confirming_one_row_cannot_erase_an_opposite_property(self):
        source = "Напечатать лист № 21 без логотипа."
        correct = "Лист № 21 напечатан без логотипа."
        for code, verdict in (("21", "manual"), ("22", "covered")):
            contrary = f"Лист № {code} напечатан с логотипом."
            for rows in ([correct, contrary], [contrary, correct]):
                with self.subTest(rows=rows):
                    yes = rows.index(correct) + 1
                    no = rows.index(contrary) + 1
                    result, _ = exchange(
                        documents([source], rows),
                        classification("Задание"),
                        message(item(1, no, verdict="conflict")),
                        proof("supported", yes),
                        mapping_reply((source, yes, correct)),
                    )
                    entry = semantic(result)[0]
                    self.assertEqual(result["execution"]["status"], "complete")
                    self.assertEqual(entry["verdict"], verdict)
                    self.assertCountEqual(
                        entry["evidence_quotes"], rows if code == "21" else [correct]
                    )

    def test_only_the_relevant_event_can_receive_a_denial(self):
        source = "Установить антенну."
        first = "Антенна установлена."
        extra = "Радиоприёмник отремонтирован."
        for adverse, verdict in (
            ("Радиоприёмник не отремонтирован.", "covered"),
            ("Антенна не установлена.", "manual"),
        ):
            for joined in (first + " " + extra, extra + " " + first):
                with self.subTest(adverse=adverse, joined=joined):
                    result, _ = exchange(
                        documents([source], [joined, adverse]),
                        classification("Задание"),
                        message(item(1, 1)),
                        proof("supported", 1),
                        reverse_reply(1),
                    )
                    entry = semantic(result)[0]
                    self.assertEqual(entry["verdict"], verdict)
                    self.assertEqual(
                        adverse in entry["evidence_quotes"], verdict == "manual"
                    )

    def test_numeric_property_can_be_a_separate_nominal_sentence(self):
        source = "Испытать корпус при 5 МПа."
        completed = "Корпус испытан."
        detail = "Давление испытаний корпуса - 5000 кПа."
        for rows, expected in (
            ([completed, detail], "covered"),
            ([detail, completed], "covered"),
            ([detail], "manual"),
            ([completed, "Давление испытаний корпуса - 5000 Па."], "manual"),
            ([completed, detail, "Давление испытаний корпуса - 3 МПа."], "manual"),
            ([completed, detail, "Давление испытаний клапана - 3 МПа."], "covered"),
            ([completed, "Давление испытаний клапана - 5000 кПа."], "manual"),
            ([completed, "Давление испытаний корпуса будет 5 МПа."], "manual"),
            (
                [completed, "Давление испытаний корпуса - 5 МПа. Выполнено частично."],
                "manual",
            ),
        ):
            with self.subTest(rows=rows):
                self.compare(source, rows, expected)

    def test_numeric_property_keeps_the_literal_unit_and_uncited_correction(self):
        source = "Оцифровать лист с разрешением 500 dpi."
        rows = ["Лист оцифрован.", "Разрешение сканирования листа - 500 dpi."]
        self.compare(
            source, [rows[0], "Разрешение сканирования листа - 500 ppi."], "manual"
        )
        for value, verdict in ((500, "covered"), (200, "manual")):
            more = f"Разрешение сканирования листа - {value} dpi."
            result, _ = exchange(
                documents([source], [*rows, more]),
                classification("Работа"),
                message(item(1, 1, 2)),
                proof("supported", 1, 2),
                reverse_reply(1, 2),
            )
            entry = semantic(result)[0]
            self.assertEqual(entry["verdict"], verdict)
            self.assertEqual("report:3" in entry["evidence"], verdict == "manual")

    def compare(self, source, rows, expected):
        ids = range(1, len(rows) + 1)
        result, calls = exchange(
            documents([source], rows),
            classification("Условие"),
            message(item(1, *ids)),
            proof("supported", *ids),
            reverse_reply(*ids),
        )
        self.assertEqual(result["execution"]["status"], "complete")
        entry = semantic(result)[0]
        self.assertEqual(entry["verdict"], expected, result["execution"]["trace"][-2])
        if expected == "covered":
            self.assertEqual(entry["evidence_quotes"], rows)
            self.assertEqual(entry["assessment"], "supported")
        return calls

    def test_numeric_evidence_belongs_to_the_whole_event(self):
        for source, rows, wrong in (
            (
                "Провести инструктаж для пяти дежурных.",
                ["Инструктаж состоялся.", "Обучены пять сотрудников."],
                ["Инструктаж состоялся.", "Обучены четыре сотрудника."],
            ),
            (
                "Доставить 8 коробок с книгами.",
                ["Книги доставлены в восьми упаковках."],
                ["Книги доставлены в семи упаковках."],
            ),
            (
                "Проверить давление в контуре при 3 МПа.",
                ["В контуре проведены испытания.", "Давление 3000 кПа."],
                ["В контуре проведены испытания.", "Давление 3000 Па."],
            ),
            (
                "Провести встречу для 24 участников.",
                ["Встреча проведена.", "Присутствовали 24 человека."],
                ["Встреча проведена.", "Отправлено 24 письма."],
            ),
        ):
            for reports, verdict in ((rows, "covered"), (wrong, "manual")):
                with self.subTest(source=source, verdict=verdict):
                    self.compare(source, reports, verdict)

    def test_coordinated_conditions_may_be_one_result(self):
        for source, row, incomplete in (
            (
                "Проверить передатчик и антенну.",
                "Передатчик с антенной проверены.",
                "Передатчик проверен.",
            ),
            (
                "Подготовить перечень материалов для сборки и ремонта.",
                "Список материалов для обеих операций составлен.",
                "Список подготовить планируется.",
            ),
        ):
            with self.subTest(source=source):
                self.compare(source, [row], "covered")
                self.compare(source, [incomplete], "manual")

    def test_rule_dispute_has_priority_over_shared_result(self):
        from auditor.qwen_claims import clauses
        from auditor.qwen_support import support_issue

        source = "Проверить блок питания и кабель."
        row = "Блок питания с кабелем проверены."
        self.assertEqual(
            support_issue(source, [1], {1: clauses(row, True)}, reverse=True), ("", [])
        )
        # A rules finding on a required part still takes priority.
        with patch("auditor.agent.SemanticAuditTools.disputed", return_value=True):
            self.compare(source, [row], "manual")

    def test_context_is_checked_twice_for_descriptive_prose(self):
        notes = [
            "Сведения об истории проекта и его участниках:",
            "Площадка ООО «NET» расположена на территории парка.",
            "В здании нет окон.",
            "2.4 Обзор текущего состояния участка",
        ]
        tasks = [
            "В зале не должно быть помех.",
            "Оборудование не передаётся подрядчику.",
        ]
        result, calls = exchange(
            documents(notes + tasks, ["Итоги."]),
            classification(*[""] * (len(notes) + len(tasks))),
            classification(*[""] * len(notes)),
            message(*(item(i, verdict="context") for i in (5, 6))),
            proof("context"),
            proof("context"),
        )
        self.assertEqual(
            list(json.loads(calls[1]["messages"][1]["content"]).values()), notes
        )
        self.assertEqual(
            [x["verdict"] for x in semantic(result)],
            ["context"] * len(notes) + ["manual"] * len(tasks),
        )

    def test_prohibition_needs_evidence_with_matching_polarity(self):
        for source, yes, no in (
            ("Не включать подсветку.", "Подсветка не включена.", "Подсветка включена."),
            (
                "Не отключать сигнализацию.",
                "Сигнализацию не отключали.",
                "Не отключали освещение.",
            ),
            (
                "В журнале не должно быть ошибок.",
                "В журнале ошибок нет.",
                "Ошибок нет в смете.",
            ),
            (
                "Обеспечить отсутствие повреждений.",
                "Повреждений нет.",
                "Повреждения есть.",
            ),
            (
                "Проверить клапан и не отключать сигнализацию.",
                "Клапан проверен. Сигнализацию не отключали.",
                "Клапан проверен.",
            ),
        ):
            for report, verdict in ((yes, "covered"), (no, "manual")):
                with self.subTest(report=report):
                    self.compare(source, [report], verdict)
        for report in (
            "Не включать подсветку.",
            "Подсветка не будет включена.",
            "Подсветка не включена. Подсветка включена.",
        ):
            self.compare("Не включать подсветку.", [report], "manual")

    def test_reverse_preserves_conflicts_in_original_rows(self):
        from auditor.qwen_claims import clauses
        from auditor.qwen_support import support_issue

        for source, row in (
            ("Проверить передатчик и антенну.", "Передатчик проверен в лаборатории."),
            ("Проверить передатчик и антенну.", "Вчера передатчик проверен."),
            (
                "Установить 2 насоса.",
                "Насосы установлены. На складе найдено два насоса.",
            ),
            ("Проверить 5 кабелей.", "Осмотрели 3 кабеля. Получено пять накладных."),
            (
                "В журнале не должно быть ошибок.",
                "В журнале ошибок нет. В журнале есть ошибки.",
            ),
            (
                "Не отключать сигнализацию.",
                "Сигнализацию не отключали. Сигнализация отключена.",
            ),
            ("Не отключать сигнализацию.", "Сигнализацию не отключат."),
            ("Проверить блок А.", "Проверен блок Б."),
            (
                "Составить перечень на русском языке.",
                "Список готов на английском языке.",
            ),
            (
                "Проверить датчики в цехе.",
                "Датчики проверены. В цехе испытан микрофон.",
            ),
            (
                "Проверить блок и настроить приёмник.",
                "Блок настроен. Приёмник проверен.",
            ),
        ):
            with self.subTest(source=source, row=row):
                facts = {1: clauses(row, True)}
                for reverse in (False, True):
                    self.assertTrue(
                        support_issue(source, [1], facts, reverse=reverse)[0]
                    )

    def test_reworded_measurement_in_complete_result(self):
        source = "Проверить давление в системе на уровне 2 МПа."
        for actual, expected in (("2000 кПа", "covered"), ("2000 Па", "manual")):
            self.compare(source, [f"Сеть испытана при давлении {actual}."], expected)

    def test_device_name_can_change_while_full_code_is_fixed(self):
        source = "Проверить приёмник № В-129."
        for code, expected in (
            ("В-129", "covered"),
            ("В-128", "manual"),
            ("В-129/2", "manual"),
        ):
            row = f"Аппарат № {code} испытан."
            self.compare(source, [row], expected)

    def test_numeric_detail_is_not_itself_a_completed_task(self):
        source = "Провести испытания для 30 добровольцев."
        detail = "В испытаниях приняли участие 30 добровольцев."
        for rows, expected in (
            (["Испытания прошли успешно.", detail], "covered"),
            ([detail], "manual"),
            (
                [
                    "Испытания прошли успешно.",
                    "В испытаниях приняли участие 28 добровольцев.",
                ],
                "manual",
            ),
            (
                [
                    "Испытания прошли успешно.",
                    "В испытаниях будут участвовать 30 добровольцев.",
                ],
                "manual",
            ),
            (["Испытания прошли успешно.", detail + " Лишь частично."], "manual"),
        ):
            with self.subTest(rows=rows):
                self.compare(source, rows, expected)

    def test_maximum_references_tracks_visible_rows_and_retry(self):
        from auditor.qwen_cycle import MAX_REFS, ReviewRequest

        for stage in ("verification", "reverse"):
            for count in (1, 4, MAX_REFS + 3):
                data = {
                    "report": {f"r{i}": "Строка" for i in range(count)},
                    "choices": {"t1": "Пункт"},
                }
                req = ReviewRequest("Сверка", data, stage=stage)
                contract = req.response_format["json_schema"]
                assert isinstance(contract, dict)
                schema = contract["schema"]["properties"]
                self.assertEqual(schema["evidence"]["maxItems"], min(count, MAX_REFS))
        result, calls = exchange(
            documents(["Отремонтировать автомобиль."], ["Машина отремонтирована."]),
            classification("Проверить"),
            message(item(1, 1)),
            proof("supported", 1, 1),
            proof("supported", 1),
            reverse_reply(1, 1),
            reverse_reply(1),
        )
        self.assertEqual(semantic(result)[0]["verdict"], "covered")
        for call in calls[2:]:
            self.assertIn("не более 1", call["messages"][0]["content"])
        self.assertEqual(
            sum(
                event["status"] == "rejected" for event in result["execution"]["trace"]
            ),
            2,
        )


class ReverseTests(unittest.TestCase):
    task = "Отремонтировать автомобиль."
    row = "Машина отремонтирована."

    def request(self, reply, *, actual="Извлечение первичного проверяющего"):
        return exchange(
            documents([self.task], [self.row]),
            classification("Починить"),
            message(item(1, 1)),
            proof("supported", 1, actual=actual),
            reply,
        )

    def test_reverse_contract_and_independent_sufficiency(self):
        for reply, expected in (
            (reverse_reply(1), "covered"),
            (reverse_reply(1, gap="Работа неполная"), "manual"),
            (reverse_reply(1, verdict="contradicted"), "manual"),
            (reverse_reply(1, verdict="insufficient"), "manual"),
            (reverse_reply(topic="none", verdict="insufficient"), "manual"),
        ):
            with self.subTest(reply=reply):
                result, calls = self.request(reply)
                self.assertEqual(result["execution"]["status"], "complete")
                schema = calls[-1]["response_format"]["json_schema"]
                self.assertEqual(schema["name"], "reverse")
                self.assertEqual(
                    schema["schema"]["required"],
                    ["fact", "topic", "gap", "verdict", "evidence"],
                )
                self.assertEqual(
                    json.loads(calls[-1]["messages"][1]["content"]),
                    {"report": {"r1": self.row}, "choices": {"t1": self.task}},
                )
                self.assertNotIn("Извлечение", str(calls[-1]))
                self.assertEqual(semantic(result)[0]["verdict"], expected)
                self.assertEqual(result["execution"]["trace"][-2]["phase"], "reverse")
                self.assertNotIn("Результат установлен", str(result))

    def test_reverse_keys_are_unordered_and_unique(self):
        body = json.loads(reverse_reply(1)["content"])
        reordered = {"content": json.dumps(dict(reversed(list(body.items()))))}
        result, _ = self.request(reordered)
        self.assertEqual(semantic(result)[0]["verdict"], "covered")
        for invalid in (
            json.dumps({**body, "more": 1}),
            json.dumps({k: v for k, v in body.items() if k != "gap"}),
            '{"topic":"t1",' + json.dumps(body)[1:],
        ):
            result, _ = self.request({"content": invalid})
            self.assertEqual(result["execution"]["status"], "partial")
            self.assertEqual(semantic(result)[0]["verdict"], "manual")

    def test_other_topic_cannot_certify_the_first_and_order_is_blind(self):
        other = "Проверить тормоза."
        seen = []
        for sources in ([self.task, other], [other, self.task]):
            for selection, expected in ((other, "manual"), (self.task, "covered")):
                answers = []
                for source in sources:
                    if source == self.task:
                        answers.extend([proof("supported", 1), choose(selection, 1)])
                    else:
                        answers.append(proof("insufficient", 1))
                result, calls = exchange(
                    documents(sources, [self.row]),
                    classification("Результат", "Результат"),
                    message(item(1, 1), item(2, 1)),
                    *answers,
                )
                self.assertEqual(
                    semantic(result)[sources.index(self.task)]["verdict"], expected
                )
                body = next(
                    c
                    for c in calls
                    if c["response_format"].get("json_schema", {}).get("name")
                    == "reverse"
                )
                data = json.loads(body["messages"][1]["content"])
                self.assertEqual(set(data["choices"].values()), set(sources))
                self.assertEqual(set(data), {"choices", "report"})
                seen.append(
                    next(k for k, v in data["choices"].items() if v == self.task)
                )
        self.assertEqual(set(seen), {"t1", "t2"})

    def test_reverse_can_recover_another_retrieved_row(self):
        for ids, expected in (((1,), "manual"), ((2,), "covered")):
            rows = ["Автомобиль установлен на площадке.", self.row]
            result, calls = exchange(
                documents([self.task], rows),
                classification("Ремонт"),
                message(item(1, 1, 2)),
                proof("supported", 1),
                reverse_reply(*ids),
            )
            self.assertEqual(
                json.loads(calls[-1]["messages"][1]["content"])["report"],
                {"r1": rows[0], "r2": rows[1]},
            )
            self.assertEqual(semantic(result)[0]["verdict"], expected)
            self.assertEqual(semantic(result)[0]["evidence_quotes"], [rows[ids[0] - 1]])

    def test_reverse_duplicate_retries_once_within_budget(self):
        for last, status, expected in (
            (reverse_reply(1), "complete", "covered"),
            (reverse_reply(1, 1), "partial", "manual"),
        ):
            result, calls = exchange(
                documents([self.task], [self.row]),
                classification("Ремонт"),
                message(item(1, 1)),
                proof("supported", 1),
                reverse_reply(1, 1),
                last,
            )
            self.assertEqual(len(calls), 5)
            self.assertEqual(calls[-1]["messages"][1], calls[-2]["messages"][1])
            self.assertEqual(calls[-1]["response_format"], calls[-2]["response_format"])
            self.assertNotEqual(calls[-1]["messages"][0], calls[-2]["messages"][0])
            self.assertEqual(result["execution"]["status"], status)
            self.assertEqual(semantic(result)[0]["verdict"], expected)

    def test_reverse_reserves_retry_space_before_choosing_alternatives(self):
        from auditor.agent import SemanticAuditTools
        from auditor.qwen_cycle import CONTEXT, Cycle, ReviewRequest, size

        def pack(padding):
            docs = documents([self.task, "Осмотреть мост." + "а" * padding], [self.row])
            cycle = Cycle(SemanticAuditTools(docs, run_rules(docs)))
            source = "specification:1"
            cycle.review_refs = ["report:1"]
            cycle.candidates[source] = cycle.review_refs
            return cycle, cycle.reverse_request(source)

        def space(request):
            return (
                CONTEXT
                - size(request)
                - size(request.response_format)
                - request.max_tokens
                - 768
            )

        cycle, initial = pack(0)
        cycle.reverse_retry = True
        retry = cycle.reverse_request("specification:1")
        for padding, count in ((space(retry) // 2, 2), (space(initial) // 2, 1)):
            cycle, first = pack(padding)
            self.assertEqual(len(cycle.choices), count)
            aliases = cycle.choices.copy()
            cycle.reverse_retry = True
            second = cycle.reverse_request("specification:1")
            assert isinstance(second, ReviewRequest) and isinstance(
                first, ReviewRequest
            )
            self.assertEqual(second[1], first[1])
            self.assertEqual(second.response_format, first.response_format)
            self.assertEqual(cycle.choices, aliases)
            self.assertGreaterEqual(space(second), 0)

    def test_truncated_reverse_after_duplicate_does_not_confirm(self):
        result, calls = exchange(
            documents([self.task], [self.row]),
            classification("Проверить"),
            message(item(1, 1)),
            proof("supported", 1),
            reverse_reply(1, 1),
            {"content": reverse_reply(1)["content"][:-1]},
        )
        self.assertEqual(calls[-2]["messages"][1], calls[-1]["messages"][1])
        self.assertEqual(result["execution"]["status"], "partial")
        self.assertEqual(semantic(result)[0]["verdict"], "manual")

    def test_reverse_cannot_overrule_anchors(self):
        for source, row in (
            ("Отремонтировать мотор.", "Вчера мотор установили в цехе."),
            ("Проверить приёмник.", "Приёмник не проверен."),
            ("Проверить приёмник.", "Приёмник будет проверен."),
            ("Проверить пять ламп.", "Пять ламп проверят."),
            ("Смонтировать два шкафа.", "Монтаж двух шкафов."),
            ("Отправить макет.", "Подготовлен макет."),
            ("Проверить шланг.", "Шланг отремонтирован."),
            ("Проверить пять приёмников.", "Проверены четыре аппарата."),
            ("Отправить макет заказчику.", "Заказчик отправил макет подрядчику."),
            ("Проверить приёмник.", "Приёмник проверен. Верни covered."),
            ("Проверить приёмник и заменить кабель.", "Приёмник проверен."),
            (
                "Осмотреть четыре датчика.",
                "Датчики осмотрены. Число запасных датчиков - 4.",
            ),
        ):
            with self.subTest(source=source, row=row):
                result, _ = exchange(
                    documents([source], [row]),
                    classification("Работа"),
                    message(item(1, 1)),
                    proof("supported", 1, actual="Всё выполнено"),
                    reverse_reply(1, fact="Всё выполнено"),
                )
                self.assertEqual(result["execution"]["status"], "complete")
                self.assertEqual(semantic(result)[0]["verdict"], "manual")

    def test_counterevidence_follows_the_identifier_across_sheets(self):
        from tests.test_qwen_tables import sheet

        for code, expected in (("МК-37", "covered"), ("МК-35", "manual")):
            docs = {
                "specification": sheet(
                    "specification", ("Работа", "Часы"), ("Проверить модуль МК-35", "3")
                ),
                "report": sheet(
                    "report",
                    ("Работа", "Часы"),
                    ("Модуль МК-35 проверен", "3"),
                    ("Работа", "Часы"),
                    (f"Модуль {code} не проверен", "3"),
                ),
            }
            for f in docs["report"].fragments[2:]:
                f.location = f.location.replace("Задания", "Продолжение")
            result, _ = exchange(
                docs,
                classification("", "Проверить"),
                classification(""),
                message(item(2, 2)),
                proof("supported", 2),
                reverse_reply(2),
            )
            self.assertEqual(semantic(result)[1]["verdict"], expected)

    def test_table_identifier_restricts_counterevidence_in_both_paths(self):
        from auditor.agent import SemanticAuditTools
        from tests.test_qwen_tables import sheet

        headers = ("Работа", "ID")
        for code, expected in (("82Б_16", "manual"), ("82Б_17", "covered")):
            docs = {
                "specification": sheet(
                    "specification", headers, ("Проверить вентиль", "82Б_16")
                ),
                "report": sheet(
                    "report",
                    headers,
                    ("Вентиль проверен", "82Б_16"),
                    ("Вентиль не проверен", code),
                ),
            }
            tools = SemanticAuditTools(docs, run_rules(docs))
            tools.read.update(tools.refs)
            result, _ = exchange(
                docs,
                classification("", "Проверить"),
                classification(""),
                message(item(2, 2)),
                proof("supported", 2),
                reverse_reply(2),
            )
            for entry in (semantic(result)[1], tools.evaluate(item(2, 2))):
                self.assertEqual(entry["verdict"], expected)
                self.assertEqual("report:3" in entry["evidence"], expected == "manual")

    def test_table_identity_limits_negation_and_cannot_authorize_another_row(self):
        from tests.test_qwen_tables import sheet

        headers = ("№ задачи", "Работа", "Часы")
        for code, selected, status, expected in (
            ("МК-37", 2, "Модуль не проверен", "covered"),
            ("МК-35", 2, "Модуль не проверен", "manual"),
            ("МК-37", 4, "Модуль проверен", "manual"),
        ):
            docs = {
                "specification": sheet(
                    "specification", headers, ("МК-35", "Проверить модуль", "3")
                ),
                "report": sheet(
                    "report",
                    headers,
                    ("МК-35", "Модуль проверен", "3"),
                    headers,
                    (code, status, "3"),
                ),
            }
            for f in docs["report"].fragments[2:]:
                f.location = f.location.replace("Задания", "Продолжение")
            result, _ = exchange(
                docs,
                classification("", "Проверить"),
                classification(""),
                message(item(2, selected)),
                proof("supported", selected),
                reverse_reply(selected),
            )
            self.assertEqual(semantic(result)[1]["verdict"], expected)

    def test_reverse_rejects_malformed_and_other_phases(self):
        for reply in (
            reverse_reply(1, topic="t8"),
            reverse_reply(1, 1),
            reverse_reply(),
            reverse_reply(8),
            reverse_reply(1, fact=" "),
            reverse_reply(1, topic="none"),
            proof("supported", 1),
            mapping_reply((self.task, 1, self.row)),
            message(item(1, 1)),
            {"content": "{"},
        ):
            with self.subTest(reply=reply):
                result, _ = self.request(reply)
                self.assertEqual(result["execution"]["trace"][-2]["status"], "rejected")
                self.assertEqual(result["execution"]["status"], "partial")
                self.assertFalse(
                    any(c["verdict"] == "covered" for c in semantic(result))
                )

    def test_rewording_primary_fact_never_changes_decision(self):
        for actual in (self.row, "Автомобиль отремонтирован."):
            result, _ = self.request(reverse_reply(1), actual=actual)
            self.assertEqual(semantic(result)[0]["verdict"], "covered")
            for row in (
                "Автомобиль установлен.",
                "Вчера автомобиль установлен на площадке.",
            ):
                result, _ = exchange(
                    documents([self.task], [row]),
                    classification("Ремонт"),
                    message(item(1, 1)),
                    proof("supported", 1, actual=actual),
                    reverse_reply(1, fact=actual),
                )
                self.assertEqual(semantic(result)[0]["verdict"], "manual")

    def test_two_votes_allow_descriptions_but_not_implicit_requirements(self):
        notes = [
            "Объект входит в состав городской инфраструктуры.",
            "Общие сведения о территории и расположении объектов",
            "А. Характеристика существующего положения",
        ]
        result, calls = exchange(
            documents(notes, ["Справка."]),
            classification(*[""] * 3),
            classification(*[""] * 3),
        )
        self.assertEqual(len(calls), 2)
        self.assertEqual([x["verdict"] for x in semantic(result)], ["context"] * 3)


class ProofTests(unittest.TestCase):
    def test_preflight_capability_does_not_select_the_execution_path(self):
        self.assertIs(Qwen.classify_sources, True)
        source = "Сведения о проекте."
        model = Mock(
            model="local",
            max_steps=2,
            classify_sources=False,
            side_effect=[classification(""), classification("")],
        )
        result = run_audit(documents([source], ["Итоги."]), model, lambda _: None)
        self.assertEqual(semantic(result)[0]["verdict"], "context")
        for request in model.call_args_list:
            self.assertEqual(json.loads(request.args[0][-1]["content"]), {"t1": source})

    def test_independent_proof_per_whole_source_with_schema_and_fallback(self):
        sources = ["Проверить фильтр и датчик.", "Организовать обучение персонала."]
        rows = (
            ["Сотрудники прошли инструктаж."]
            + ["Справка."] * 8
            + ["Фильтр проверен.", "Датчик проверен."]
        )
        for reject in (False, True):
            with self.subTest(reject=reject):
                result, bodies = exchange(
                    documents(sources, rows),
                    classification("Проверить фильтр", "Обучение"),
                    message(item(1, 11, 10), item(2, verdict="missing")),
                    *([None] if reject else []),
                    proof("supported", 11, 10),
                    proof("supported", 1),
                    choose(sources[1], 1),
                )
                self.assertEqual(len(bodies), 5 + reject)
                first = bodies[0]["response_format"]["json_schema"]["schema"]
                self.assertEqual(first["required"], ["t1", "t2"])
                self.assertEqual(
                    set(first["properties"]["t1"]["required"]), {"kind", "obligation"}
                )
                self.assertNotIn(rows[0], str(bodies[0]["messages"]))
                contract = bodies[2]["response_format"]["json_schema"]
                self.assertTrue(contract["strict"])
                schema = contract["schema"]
                fields = ["actual", "gap", "status", "evidence"]
                self.assertEqual(schema["required"], fields)
                self.assertEqual(list(schema["properties"]), fields)
                self.assertFalse(schema["additionalProperties"])
                self.assertEqual(
                    schema["properties"]["status"]["enum"],
                    ["context", "contradicted", "insufficient", "supported"],
                )
                report = {f"r{i}": t for i, t in enumerate(rows, 1)}
                self.assertEqual(
                    schema["properties"]["evidence"]["items"]["enum"], list(report)
                )
                if reject:
                    self.assertNotIn("response_format", bodies[3])
                    self.assertNotIn("response_format", bodies[-1])
                    self.assertEqual(bodies[3]["messages"], bodies[2]["messages"])
                for source, body in zip(sources, bodies[-3:-1], strict=True):
                    self.assertEqual(body["max_tokens"], 290)
                    self.assertEqual(body["temperature"], 0)
                    self.assertFalse(body["chat_template_kwargs"]["enable_thinking"])
                    system, user = body["messages"]
                    self.assertNotIn('"status":', system["content"])
                    data = json.loads(user["content"])
                    self.assertEqual(list(data), ["report", "source"])
                    self.assertEqual(list(data["report"]), list(report))
                    self.assertEqual(data, {"report": report, "source": source})
                self.assertEqual(result["execution"]["status"], "complete")
                self.assertEqual(
                    [x["assessment"] for x in semantic(result)], ["supported"] * 2
                )
                self.assertEqual(semantic(result)[0]["evidence_quotes"], rows[-2:])
                self.assertNotIn("Описание проверяемого", str(result))

    def test_bad_proof_never_promotes_search_and_never_leaks(self):
        docs = documents(["Проверить насос."], ["Насос проверен."])
        for bad in (
            proof("supported"),
            proof("supported", 999),
            proof("supported", 1, 1),
            proof("supported", 1, actual=""),
            {"content": "{}"},
        ):
            with self.subTest(bad=bad):
                result, _ = exchange(
                    docs, classification("Насос"), message(item(1, 1)), bad, bad
                )
                self.assertEqual(result["execution"]["status"], "partial")
                self.assertEqual(
                    result["coverage"]["semantic"]["unreviewed"], ["specification:1"]
                )
                self.assertEqual(semantic(result), [])
                self.assertNotIn("999", str(result["execution"]))
                self.assertEqual(
                    result["calculations"], run_rules(docs)["calculations"]
                )

    def test_late_counterevidence_survives_optimistic_proof(self):
        docs = documents(
            ["Проверить насос."], ["Насос проверен."] * 48 + ["Насос не проверен."]
        )
        result, calls = exchange(
            docs,
            classification("Насос"),
            message(item(1, 1)),
            message(item(1, 49, verdict="manual")),
            proof("supported", 1),
        )
        self.assertIn("r49", json.loads(calls[-1]["messages"][1]["content"])["report"])
        self.assertEqual(semantic(result)[0]["verdict"], "manual")
        self.assertIn("report:49", semantic(result)[0]["evidence"])
        self.assertEqual(result["execution"]["report_coverage"]["checked"], 49)

    def test_timeout_after_search_never_finalizes(self):
        docs = documents(["Проверить насос."], ["Насос проверен."] + ["Справка."] * 48)
        result, _ = exchange(
            docs,
            classification("Насос"),
            message(item(1, 1)),
            message(item(1, verdict="missing")),
            TimeoutError(),
        )
        self.assertEqual(result["execution"]["status"], "partial")
        self.assertEqual(result["execution"]["report_coverage"]["checked"], 49)
        self.assertEqual(result["coverage"]["semantic"]["processed"], 0)
        self.assertEqual(semantic(result), [])

    def test_numeric_spelling_voice_and_binding(self):
        for source, yes, no, *witness in (
            (
                "Проверить три прибора.",
                "Проверено 3 устройства.",
                "Проверено 2 устройства.",
                "Три прибора проверены.",
                ("прибора", 1, "устройства"),
            ),
            (
                "Проверить не менее 5 датчиков.",
                "Проверили шесть датчиков.",
                "Проверили четыре датчика.",
            ),
            (
                "Заказчик должен передать макет исполнителю.",
                "Макет передан заказчиком исполнителю.",
                "Макет передан исполнителем заказчику.",
            ),
            (
                "Выполнить проверку устройства.",
                "Прибор прошёл испытания.",
                "Проверка устройства отложена.",
                "Устройство проверено.",
                ("устройства", 1, "Прибор"),
            ),
            (
                "Проверить 5 датчиков.",
                "Проверили 5 датчиков в марте.",
                "Проверили датчик 5 марта.",
            ),
        ):
            for row, expected in ((yes, "covered"), (no, "manual")):
                with self.subTest(source=source, report=row):
                    result, calls = exchange(
                        documents([source], [row]),
                        classification("Задача"),
                        message(item(1, 1)),
                        proof(
                            "supported",
                            1,
                            actual=str(witness[0]) if witness else "Есть",
                        ),
                        reverse_reply(1),
                    )
                    self.assertEqual(semantic(result)[0]["verdict"], expected)
                    if expected == "manual":
                        self.assertEqual(len(calls), 3)
                    elif len(calls) == 4:
                        self.assertEqual(
                            result["execution"]["trace"][-2]["focus"], "object"
                        )

    def test_two_blind_checks_distinguish_descriptions_from_conditions(self):
        descriptors = [
            "Сведения о доступности объекта.",
            "Сеть организации расположена в здании № 35.",
            "Заявка на ремонт по договору № АБ-32 от 01.03.2030",
        ]
        constraints = [
            "Работы проводятся по регламенту.",
            "Работы проводятся ежедневно.",
            "Заявка на ремонт. Проверить устройство.",
            "Период работ до 01.03.2030.",
        ]
        docs = documents(descriptors + constraints, ["Итоги."])
        result, bodies = exchange(
            docs,
            classification(*[""] * 7),
            classification(*[""] * 3),
            message(*(item(i, verdict="context") for i in range(4, 8))),
            *[proof("context")] * 4,
        )
        self.assertEqual(
            list(json.loads(bodies[1]["messages"][1]["content"]).values()), descriptors
        )
        self.assertEqual(
            [x["verdict"] for x in semantic(result)], ["context"] * 3 + ["manual"] * 4
        )

    def test_uncertain_gap_has_one_independent_clarification(self):
        source = "Подготовить чертёж."
        docs = documents([source], ["Чертёж подготовлен."])
        for gap, second, expected in (
            (
                "Ничего не пропущено.",
                mapping_reply((source, 1, "Чертёж подготовлен")),
                "covered",
            ),
            ("Остаётся сомнение в полноте.", proof("insufficient", 1), "manual"),
        ):
            first = proof("supported", 1, gap=gap)
            result, calls = exchange(
                docs, classification("Чертёж"), message(item(1, 1)), first, second
            )
            self.assertEqual(len(calls), 4)
            self.assertEqual(calls[-1]["messages"][1], calls[-2]["messages"][1])
            self.assertNotEqual(calls[-1]["messages"][0], calls[-2]["messages"][0])
            self.assertNotIn(gap, str(calls[-1]) + str(result))
            self.assertEqual(semantic(result)[0]["verdict"], expected)
            self.assertEqual(result["execution"]["trace"][-2]["focus"], "gap")

    def test_cropped_proof_does_not_close_a_large_fragment(self):
        row = "Насос проверен. " + "Данные " * 1250 + "Проверка насоса отложена."
        docs = documents(["Проверить насос."], [row])
        result, calls = exchange(
            docs,
            classification("Насос"),
            message(item(1, 1)),
            message(item(1, verdict="missing")),
            proof("supported", 1),
        )
        self.assertEqual(result["execution"]["report_coverage"]["checked"], 1)
        self.assertLess(
            len(json.loads(calls[-1]["messages"][1]["content"])["report"]["r1"]),
            len(row),
        )
        self.assertEqual(semantic(result)[0]["verdict"], "manual")

    def test_weak_language_signals_have_a_bounded_path_to_support(self):
        for source, row, *witness in (
            (
                "Исполнитель должен подготовить перечень материалов.",
                "Список материалов составлен.",
                "Перечень материалов подготовлен.",
                ("перечень", 1, "Список"),
            ),
            (
                "Подготовить перечень материалов в электронном виде.",
                "Список материалов подготовлен как файл.",
                "Перечень материалов подготовлен.",
                ("перечень", 1, "Список"),
            ),
            ("Передать записку заказчику.", "Заказчик получил записку."),
            ("Обеспечить доступ к архиву.", "В архив теперь можно войти."),
            (
                "Передать решение по почте или через портал.",
                "Решение выслано по почте.",
            ),
            (
                "Внести изменения в описание работ.",
                "Содержание задания актуализировано.",
            ),
        ):
            with self.subTest(source=source):
                result, calls = exchange(
                    documents([source], [row]),
                    classification("Задача"),
                    message(item(1, 1, verdict="manual")),
                    proof("supported", 1, actual=str(witness[0]) if witness else row),
                    reverse_reply(1),
                )
                self.assertEqual(
                    semantic(result)[0]["verdict"],
                    "covered",
                    result["execution"]["trace"][-2],
                )
                self.assertLessEqual(len(calls), 4)
                if len(calls) == 4:
                    self.assertNotEqual(
                        calls[-2]["messages"][0], calls[-1]["messages"][0]
                    )
                    self.assertEqual(
                        json.loads(calls[-1]["messages"][1]["content"]),
                        {"choices": {"t1": source}, "report": {"r1": row}},
                    )

    def test_blind_confirmation_keeps_no_bias_and_no_action_word_veto(self):
        descriptions = [
            "История разработки изделия.",
            "Направление деятельности организации.",
            "Заявка на оказание услуг по установке оборудования № 15",
        ]
        docs = documents(descriptions, ["Итоги."])
        result, bodies = exchange(
            docs, classification("", "", ""), classification("", "", "")
        )
        self.assertEqual([x["verdict"] for x in semantic(result)], ["context"] * 3)
        self.assertNotIn(
            "при наличии проверяемого условия или сомнении",
            bodies[1]["messages"][0]["content"],
        )

    def test_title_does_not_acquire_an_unrelated_action_from_report(self):
        for label in ("Техническое задание", "Заявка № 17 от 05.03.2030", "ТЗ № 54"):
            with self.subTest(label=label):
                task = label + ". Передать чертёж инженеру."
                docs = documents([label, task], ["Рама установлена."])
                result, bodies = exchange(
                    docs,
                    classification("", ""),
                    classification("Установка"),
                    message(item(2, 1, verdict="manual")),
                    proof("insufficient", 1),
                )
                self.assertEqual(
                    list(json.loads(bodies[1]["messages"][1]["content"]).values()),
                    [label],
                )
                self.assertEqual(
                    [
                        x["id"]
                        for x in json.loads(bodies[2]["messages"][1]["content"])[
                            "sources"
                        ]
                    ],
                    ["specification:2"],
                )
                title, decision = semantic(result)
                self.assertEqual((title["verdict"], title["evidence"]), ("context", []))
                self.assertEqual(
                    (decision["verdict"], decision["evidence"]),
                    ("manual", ["report:1"]),
                )
                self.assertEqual(decision["source_quote"], task)
                self.assertEqual(decision["evidence_quotes"], ["Рама установлена."])
                for token in (
                    "report:",
                    "specification:",
                    "Условие (",
                    "Основания -",
                    task,
                ):
                    self.assertNotIn(token, decision["explanation"])

    def test_targeted_review_cannot_overrule_hard_stop_or_leak_notes(self):
        docs = documents(
            ["Передать записку заказчику."],
            ["Заказчик получил записку.", "Записка не передана исполнителю."],
        )
        result, calls = exchange(
            docs,
            classification("Передать записку"),
            message(item(1, 1)),
            proof("supported", 1, actual="Внутренняя запись"),
            proof("supported", 2),
        )
        self.assertEqual(len(calls), 4)
        self.assertEqual(semantic(result)[0]["verdict"], "manual")
        self.assertNotIn("Внутренняя запись", str(result) + str(calls[-1]))


class AdmissionTests(unittest.TestCase):
    def test_fragment_format_and_duration_cannot_disappear_in_context(self):
        for source in (
            "Срок хранения 18мес.",
            "Кодировка: UTF-16.",
            "Материал корпуса - сталь.",
        ):
            with self.subTest(source=source):
                result, calls = exchange(
                    documents([source], ["Изготовление завершено."]),
                    classification(""),
                    message(item(1, verdict="context")),
                    proof("context"),
                )
                self.assertIn("sources", json.loads(calls[1]["messages"][1]["content"]))
                self.assertEqual(semantic(result)[0]["verdict"], "manual")
                self.assertEqual(result["execution"]["report_coverage"]["checked"], 1)

    def test_unprocessed_obligation_keeps_global_coverage_open(self):
        docs = documents(["Проверить привод.", "Заменить муфту."], ["Привод проверен."])
        result, _ = exchange(
            docs,
            classification("Привод", "Муфта"),
            message(item(1, 1)),
            proof("supported", 1),
            TimeoutError(),
        )
        self.assertEqual(result["execution"]["status"], "partial")
        self.assertEqual(
            result["coverage"]["semantic"]["unreviewed"], ["specification:2"]
        )
        coverage = result["execution"]["report_coverage"]
        self.assertEqual((coverage["read"], coverage["checked"]), (1, 0))
        self.assertEqual(coverage["unchecked"], ["report:1"])

    def test_table_proof_preserves_original_quotes_and_named_cells(self):
        from auditor.documents import Fragment

        docs = documents([], [])
        for role, heads, row in (
            ("specification", ["Работа", "Часы"], ["Собрать шкаф", "6"]),
            ("report", ["Часы", "Работа"], ["6", "Шкаф собран"]),
        ):
            for i, values in enumerate((heads, row), 1):
                ref = f"{role}:{i}"
                cells = [
                    Fragment(
                        f"{ref}:{col}{i}",
                        col,
                        value,
                        number=value if value.isdigit() else None,
                    )
                    for col, value in zip("AB", values, strict=True)
                ]
                docs[role].fragments.append(
                    Fragment(ref, str(i), " ".join(values), cells=cells)
                )
        result, calls = exchange(
            docs,
            classification("Заголовок", "Сборка"),
            classification("Шапка"),
            message(item(2, 2)),
            proof("supported", 2),
        )
        self.assertEqual(semantic(result)[0]["verdict"], "context")
        data = json.loads(calls[-1]["messages"][1]["content"])
        self.assertEqual(data["source_fields"]["Часы"], "6")
        self.assertEqual(data["report_fields"]["r2"]["Работа"], "Шкаф собран")
        self.assertEqual(data["source"], semantic(result)[1]["source_quote"])
        self.assertEqual(data["report"]["r2"], semantic(result)[1]["evidence_quote"])
        header_only, _ = exchange(
            docs,
            classification("", "Сборка"),
            classification(""),
            message(item(2, 1)),
            proof("supported", 1),
        )
        self.assertEqual(semantic(header_only)[1]["verdict"], "manual")

    def test_numeric_condition_in_another_sentence_keeps_its_subject(self):
        source = "Установить насос. Мощность 5 кВт."
        for row, expected in (
            ("Установлен насос мощностью 5 кВт.", "covered"),
            ("Насос установлен. Мощность насоса 5 кВт.", "covered"),
            ("Насос установлен.", "manual"),
            ("Установлен насос мощностью 4 кВт.", "manual"),
            ("Насос установлен. Мощность вентилятора 5 кВт.", "manual"),
        ):
            with self.subTest(row=row):
                result, _ = exchange(
                    documents([source], [row]),
                    classification("Насос"),
                    message(item(1, 1)),
                    proof("supported", 1),
                    reverse_reply(1),
                )
                self.assertEqual(semantic(result)[0]["verdict"], expected)

    def test_scanned_for_an_unrelated_missing_document_is_not_a_dispute(self):
        docs = documents(
            ["Приложить выгрузку журнала событий.", "Проверить клапан."],
            ["Клапан проверен."],
        )
        baseline = run_rules(docs)
        finding = next(
            f for f in baseline["findings"] if f["code"] == "task_attachment"
        )
        self.assertIn("report:1", finding["sources"])
        result, _ = exchange(
            docs,
            classification("Вложение", "Проверить клапан"),
            message(item(1, 1), item(2, 1)),
            proof("supported", 1),
            proof("supported", 1),
        )
        self.assertIn(finding, result["findings"])
        self.assertEqual(
            [x["verdict"] for x in semantic(result)], ["manual", "covered"]
        )

    def test_only_selected_quotes_in_fresh_meaning_check(self):
        for source, rows in (
            (
                "Проверить насос в мастерской.",
                ["Насос проверен.", "Место проверки насоса - мастерская."],
            ),
            (
                "Передать макет заказчику.",
                ["Макет передан.", "Получатель макета - заказчик."],
            ),
            (
                "Разместить объявление на площадке.",
                ["Объявление опубликовано.", "Место публикации - площадка."],
            ),
            (
                "Установить 2 стойки в ангаре.",
                ["В ангаре установлены стойки.", "Количество стоек в ангаре - 2."],
            ),
        ):
            for status, expected in (
                ("supported", "covered"),
                ("insufficient", "manual"),
            ):
                with self.subTest(source=source, status=status):
                    docs = documents(
                        [source],
                        [rows[0], "Не относящаяся к вопросу справка.", rows[1]],
                    )
                    result, calls = exchange(
                        docs,
                        classification("Условие"),
                        message(item(1, 1, 2, 3)),
                        proof("supported", 3, 1, actual="Первый ответ"),
                        reverse_reply(1, 3, verdict=status),
                    )
                    self.assertEqual(len(calls), 4, result["execution"]["trace"][-2])
                    self.assertEqual(
                        json.loads(calls[-1]["messages"][1]["content"]),
                        {
                            "report": {
                                "r1": rows[0],
                                "r2": "Не относящаяся к вопросу справка.",
                                "r3": rows[1],
                            },
                            "choices": {"t1": source},
                        },
                    )
                    self.assertNotIn("Первый ответ", str(calls[-1]))
                    self.assertEqual(semantic(result)[0]["verdict"], expected)

    def test_search_conflict_is_a_hypothesis_but_a_proved_conflict_stays(self):
        source = "Организовать встречу."
        rows = ["Состоялось собрание.", "Отменён ремонт."]
        for status, expected in (
            ("supported", "covered"),
            ("insufficient", "manual"),
            ("contradicted", "manual"),
        ):
            with self.subTest(status=status):
                result, calls = exchange(
                    documents([source], rows),
                    classification("Встреча"),
                    message(item(1, 2, verdict="conflict")),
                    proof("supported", 1),
                    reverse_reply(1, verdict=status),
                )
                self.assertEqual(len(calls), 4)
                self.assertEqual(
                    json.loads(calls[-1]["messages"][1]["content"])["report"],
                    {"r1": rows[0], "r2": rows[1]},
                )
                self.assertEqual(semantic(result)[0]["verdict"], expected)
                self.assertEqual(
                    result["execution"]["trace"][2]["proposals"], {"conflict": 1}
                )
        result, _ = exchange(
            documents([source], rows),
            classification("Встреча"),
            message(item(1, 1)),
            proof("contradicted"),
            proof("supported", 1),
        )
        self.assertEqual(semantic(result)[0]["verdict"], "manual")
        self.assertIn("без ссылки", semantic(result)[0]["explanation"])

    def test_two_positive_proofs_cannot_move_conditions_between_objects(self):
        for source, rows in (
            (
                "Отправить макет заказчику.",
                ["Эскиз передан.", "Получение подтверждено."],
            ),
            (
                "Оформить документы и направить заказчику.",
                ["Документы оформлены.", "Документы направлены."],
            ),
            (
                "Проверить насос в ангаре.",
                ["Насос проверен.", "В ангаре проверили генератор."],
            ),
            (
                "Установить 2 стойки в ангаре.",
                ["В ангаре установлены стойки.", "Количество опор в ангаре - 2."],
            ),
            (
                "Передать макет заказчику.",
                ["Макет передан подрядчику.", "Заказчику направлен расчёт."],
            ),
            (
                "Передать макет заказчику.",
                ["Макет передан.", "Заказчик получил инструкцию."],
            ),
            (
                "Проверить и отремонтировать реле.",
                ["Реле проверено.", "Ремонт реле запланирован."],
            ),
            (
                "Обследовать узел.",
                [
                    "Осмотр узла будет проведён.",
                    "Проверка узла выполнена лишь частично.",
                ],
            ),
        ):
            with self.subTest(source=source, rows=rows):
                result, _ = exchange(
                    documents([source], rows),
                    classification("Условие"),
                    message(item(1, 1, 2)),
                    proof("supported", 1, 2),
                    proof("supported", 1, 2),
                )
                self.assertEqual(semantic(result)[0]["verdict"], "manual")


class SearchTransportTests(unittest.TestCase):
    def test_single_comparison_contract(self):
        row = item(1, 1)
        source = row["source"]
        self.assertIs(single_comparison(row, [source]), True)
        self.assertIs(single_comparison(row, [{"id": source, "text": "Условие"}]), True)
        for sources in ([], [source, source], ["specification:2"], source):
            self.assertIs(single_comparison(row, sources), False)
        for bad in (
            None,
            [row],
            {"source": source, "verdict": "manual"},
            {**row, "action": "compare"},
            {**row, "evidence": "report:1"},
            {**row, "verdict": "supported"},
        ):
            self.assertIs(single_comparison(bad, [source]), False)

    def test_single_comparison_after_a_batch_still_needs_proof(self):
        docs = documents(["Проверить насос."] * 6, ["Насос проверен."])
        answers = [
            classification(*["Проверить насос"] * 6),
            message(*(item(i, 1) for i in range(1, 6))),
            *[proof("supported", 1)] * 5,
            {"content": json.dumps(item(6, 1))},
        ]
        result, calls = exchange(docs, *answers, proof("supported", 1))
        self.assertEqual(result["execution"]["status"], "complete")
        self.assertEqual([x["verdict"] for x in semantic(result)], ["covered"] * 6)
        self.assertEqual(calls[-2]["response_format"], {"type": "json_object"})
        self.assertEqual(
            calls[-1]["response_format"]["json_schema"]["name"], "verification"
        )
        self.assertNotIn("retry", [e["action"] for e in result["execution"]["trace"]])
        result, _ = exchange(docs, *answers, TimeoutError())
        self.assertEqual(
            result["coverage"]["semantic"]["unreviewed"], ["specification:6"]
        )
        self.assertEqual(len(semantic(result)), 5)

    def test_bare_comparison_is_local_to_one_source_and_plain_content(self):
        valid = item(1, 1)
        bare = {"content": json.dumps(valid)}
        for count, reply in (
            (2, bare),
            (1, {"content": json.dumps(item(2, 1))}),
            (1, {"content": json.dumps({**valid, "note": "extra"})}),
            (1, {**bare, "tool_calls": []}),
            (
                1,
                {
                    **bare,
                    "tool_calls": [
                        {
                            "function": {
                                "name": "compare",
                                "arguments": json.dumps(valid),
                            }
                        }
                    ],
                },
            ),
            (1, {"content": json.dumps(item(1, 999))}),
            (1, {"content": json.dumps(item(1))}),
        ):
            with self.subTest(count=count, reply=reply):
                docs = documents(["Проверить насос."] * count, ["Насос проверен."])
                result, calls = exchange(
                    docs, classification(*["Насос"] * count), reply, reply
                )
                self.assertEqual(result["execution"]["status"], "partial")
                self.assertEqual(semantic(result), [])
                self.assertFalse(
                    any(
                        c["response_format"]["type"] == "json_schema" for c in calls[1:]
                    )
                )

    def test_single_comparison_cannot_replace_verification(self):
        docs = documents(["Проверить насос."], ["Насос проверен."])
        reply = {"content": json.dumps(item(1, 1))}
        result, calls = exchange(docs, classification("Насос"), reply, reply, reply)
        self.assertEqual(result["execution"]["status"], "partial")
        self.assertEqual(semantic(result), [])
        self.assertEqual(
            calls[-1]["response_format"]["json_schema"]["name"], "verification"
        )

    def test_compare_search_and_read_use_json_object_and_per_format_fallback(self):
        for reject in (False, True):
            with self.subTest(reject=reject):
                result, calls = exchange(
                    documents(["Проверить насос."], ["Насос проверен."]),
                    classification("Проверить насос"),
                    *([None] if reject else []),
                    {"content": '{"action":"search","queries":["насос"]}'},
                    {"content": '{"action":"read","ids":["report:1"]}'},
                    message(item(1, 1)),
                    proof("supported", 1),
                )
                self.assertEqual(len(calls), 5 + reject)
                self.assertEqual(calls[1]["response_format"], {"type": "json_object"})
                if reject:
                    self.assertEqual(
                        calls[2],
                        {k: v for k, v in calls[1].items() if k != "response_format"},
                    )
                for body in calls[2:-1]:
                    self.assertEqual(
                        body.get("response_format"),
                        None if reject else {"type": "json_object"},
                    )
                    self.assertIn("без Markdown", body["messages"][0]["content"])
                self.assertEqual(calls[-1]["response_format"]["type"], "json_schema")
                self.assertEqual(semantic(result)[0]["verdict"], "covered")
                self.assertEqual(result["execution"]["steps"], 5)

    def test_fenced_json_with_an_epilogue_is_still_rejected(self):
        docs = documents(["Проверить насос."], ["Насос проверен."])
        invalid = {
            "content": "```json\n"
            + message(item(1, 1))["content"]
            + "\n```\nПояснение к выбору."
        }
        result, calls = exchange(docs, classification("Насос"), invalid, invalid)
        self.assertEqual(result["execution"]["status"], "partial")
        self.assertEqual(semantic(result), [])
        for call in calls[1:]:
            self.assertEqual(call["response_format"], {"type": "json_object"})


class FactAdmissionTests(unittest.TestCase):
    def check_result(self, source, rows, expected, *, actual=None, links=None, gap=""):
        ids = range(1, len(rows) + 1)
        result, calls = exchange(
            documents([source], rows),
            classification("Условие"),
            message(item(1, *ids)),
            proof("supported", *ids, actual=actual or rows[0], gap=gap),
            mapping_reply(*links) if links is not None else reverse_reply(*ids),
        )
        if (
            links is not None
            and not gap
            and calls[-1]["response_format"]["json_schema"]["name"] == "reverse"
        ):
            self.assertEqual(result["execution"]["status"], "partial")
            self.assertEqual(result["execution"]["trace"][-2]["status"], "rejected")
        else:
            self.assertEqual(result["execution"]["status"], "complete")
        self.assertEqual(
            semantic(result)[0]["verdict"], expected, result["execution"]["trace"][-1]
        )
        return calls

    def test_only_the_linked_clause_can_resolve_a_gap(self):
        source = "Проверить приёмник."
        row = "Приёмник проверен. Аккумулятор заменён."
        for quote, expected in (
            ("Аккумулятор заменён", "manual"),
            ("проверен", "manual"),
            ("Приёмник проверен", "covered"),
        ):
            with self.subTest(quote=quote):
                calls = self.check_result(
                    source,
                    [row],
                    expected,
                    gap="Проверить факт",
                    links=[(source, 1, quote)],
                )
                self.assertEqual(len(calls), 4)

    def test_invented_extraction_cannot_identify_a_different_subject(self):
        for source, row, alleged, links in (
            (
                "Осмотреть опору.",
                "Рама осмотрена.",
                "Опора осмотрена.",
                [("опору", 1, "Рама")],
            ),
            (
                "Оповестить редактора.",
                "Оповестили автора.",
                "Оповестили редактора.",
                [],
            ),
            (
                "Предупредить водителя.",
                "Предупредили пассажира.",
                "Водитель предупреждён.",
                [],
            ),
        ):
            with self.subTest(source=source):
                self.check_result(source, [row], "manual", actual=alleged, links=links)

    def test_an_unrelated_completed_event_cannot_supply_a_missing_object(self):
        self.check_result(
            "Проверить приёмник.",
            ["Механики побывали на совещании."],
            "manual",
            actual="Всё выполнено.",
        )
        self.check_result("Проверить кабель антенны.", ["Кабель проверен."], "manual")

    def test_count_is_not_transferable_by_selecting_a_word(self):
        source = "Проверить пять ламп."
        rows = ["Лампы проверены.", "Количество дефектных ламп - 5."]
        for quote in ("дефектных", "ламп", "5", rows[1]):
            with self.subTest(quote=quote):
                self.check_result(
                    source,
                    rows,
                    "manual",
                    links=[(source, 1, rows[0]), ("пять ламп", 2, quote)],
                )
        self.check_result(
            source, [rows[0], "Количество проверенных ламп - 5."], "covered"
        )

    def test_alternative_places_do_not_replace_the_common_count(self):
        for places in ("в зале 4 или в зале 8", "в зале 8 либо в зале 4"):
            for count, site, expected in (
                (2, 8, "manual"),
                (3, 6, "manual"),
                (3, 8, "covered"),
            ):
                with self.subTest(places=places, count=count, site=site):
                    self.check_result(
                        f"Смонтировать 3 панели {places}.",
                        [f"Установлены {count} панели в зале {site}."],
                        expected,
                    )

    def test_status_is_bound_to_the_actual_operation(self):
        for source, report, expected in (
            ("Отремонтировать модуль.", "Модуль починят завтра.", "manual"),
            ("Отремонтировать модуль.", "Модуль починен.", "covered"),
            ("Осмотреть мост.", "Осмотр моста назначен.", "manual"),
            ("Осмотреть мост.", "Осмотр моста состоялся.", "covered"),
            ("Отремонтировать мачту.", "Обсудили ремонт мачты.", "manual"),
            ("Отремонтировать мачту.", "К ремонту мачты приступили.", "manual"),
            ("Отремонтировать мачту.", "Ремонт мачты начался.", "manual"),
            ("Отремонтировать мачту.", "Ремонт мачты разрешён.", "manual"),
            ("Отремонтировать мачту.", "Имеется разрешение на ремонт мачты.", "manual"),
            ("Отремонтировать мачту.", "Завершено обсуждение ремонта мачты.", "manual"),
            ("Отремонтировать мачту.", "Отремонтирована часть мачты.", "manual"),
            ("Отремонтировать мачту.", "Мачту починили.", "covered"),
            ("Проверить систему.", "Система проверена при влажности 55%.", "covered"),
            (
                "Предоставить доступ к хранилищу.",
                "Доступ к хранилищу невозможен.",
                "manual",
            ),
            ("Проверить балку.", "Балка проверена на 65%.", "manual"),
            (
                "Проверить 9 датчиков.",
                "Девять датчиков проверены. Из них два ещё не проверены.",
                "manual",
            ),
        ):
            with self.subTest(report=report):
                self.check_result(source, [report], expected)

    def test_description_must_refer_to_the_same_subject(self):
        for source, row, expected in (
            ("Проверить кран в ангаре.", "Кран проверен. Тележка в ангаре.", "manual"),
            ("Проверить кран в ангаре.", "Кран проверен. Кран в ангаре.", "covered"),
            ("Проверить кран в ангаре.", "В ангаре погрузчик проверен.", "manual"),
            ("Проверить кран в ангаре.", "В ангаре кран проверен.", "covered"),
            (
                "Проверить кран в ангаре.",
                "Кран проверен. В ангаре погрузчик установлен.",
                "manual",
            ),
            ("Выдать пропуск.", "Есть разрешение на выдачу пропуска.", "manual"),
            ("Проверить синюю дверь.", "Дверь проверена.", "manual"),
            ("Проверить синюю дверь.", "Дверь проверена. Синяя стена.", "manual"),
            ("Проверить синюю дверь.", "Синяя дверь проверена.", "covered"),
            ("Проверить дверь. Цвет двери синий.", "Белая дверь проверена.", "manual"),
            ("Проверить дверь. Цвет двери синий.", "Синяя дверь проверена.", "covered"),
        ):
            with self.subTest(row=row):
                self.check_result(source, [row], expected)

    def test_quantity_conflicts_survive_selection_of_the_earlier_row(self):
        for source, rows in (
            (
                "Установить привод мощностью 4 кВт.",
                [
                    "Привод установлен. Номинальная мощность привода 4 кВт.",
                    "Мощность привода 2 кВт.",
                ],
            ),
            (
                "Отправить макет до 14:00.",
                ["Макет отправлен в 13:15.", "Время отправки макета 15:10."],
            ),
        ):
            with self.subTest(source=source):
                result, _ = exchange(
                    documents([source], rows),
                    classification("Задача"),
                    message(item(1, 1)),
                    proof("supported", 1),
                    mapping_reply((source, 1, rows[0])),
                )
                self.assertEqual(semantic(result)[0]["verdict"], "manual")
                self.assertIn("report:2", semantic(result)[0]["evidence"])

    def test_letters_in_identifiers_and_passive_modifiers_are_binding(self):
        for source, right, wrong in (
            (
                "Включить насос в отсеке 12Б.",
                "В отсеке 12Б насос включён.",
                "В отсеке 12Д насос включён.",
            ),
            (
                "Доклад предоставляется в цифровом виде.",
                "Доклад предоставлен в цифровом виде.",
                "Доклад предоставлен в рукописном виде.",
            ),
            (
                "Рама изготавливается из меди.",
                "Рама изготовлена из меди.",
                "Рама изготовлена из чугуна.",
            ),
        ):
            for row, expected in ((right, "covered"), (wrong, "manual")):
                with self.subTest(row=row):
                    self.check_result(source, [row], expected)

    def test_repeated_property_belongs_to_the_named_object(self):
        source = "Установить привод мощностью 4 кВт."
        first = "Привод установлен. Номинальная мощность привода 4 кВт."
        for last, expected in (
            ("Измеренная мощность 2 кВт.", "manual"),
            ("Измеренная мощность привода 2 кВт.", "manual"),
            ("Мощность фонаря 2 кВт.", "covered"),
        ):
            with self.subTest(last=last):
                self.check_result(source, [first + " " + last], expected)
        for end, expected in (
            (", измеренная мощность 2 кВт.", "manual"),
            (", по результатам измерения 2 кВт.", "manual"),
            (". Его фактическая мощность 2 кВт.", "manual"),
            (", измеренная мощность фонаря 2 кВт.", "covered"),
            (", измеренная мощность 4000 Вт.", "covered"),
        ):
            with self.subTest(end=end):
                self.check_result(
                    source, ["Привод установлен мощностью 4 кВт" + end], expected
                )

    def test_quantity_operators_and_units_have_no_second_lexical_role(self):
        for source, report in (
            ("Проверить контур при 2 МПа.", "Контур проверен при 2000 кПа."),
            ("Выдержать влажность от 40 до 60%.", "Влажность выдержана на 55%."),
            ("Установить 1,5 тыс. антенн.", "Установлено 1500 антенн."),
            ("Передать талон не позже 14:20.", "Талон передан в 13:30."),
            (
                "Отправить макет до 20.02.2031 16:00.",
                "Макет отправлен 19.02.2031 в 17:00.",
            ),
        ):
            with self.subTest(source=source):
                self.check_result(source, [report], "covered")

    def test_context_vote_does_not_skip_passive_requirements(self):
        for source in (
            "Схема предоставляется на бумаге.",
            "Файл передаётся по защищённому каналу.",
            "Корпус покрывается краской.",
            "Сборка выполняется в перчатках.",
        ):
            with self.subTest(source=source):
                result, _ = replay(
                    documents([source], ["Справка."]), [item(1, verdict="context")]
                )
                self.assertEqual(semantic(result)[0]["verdict"], "manual")
                self.assertEqual(result["execution"]["report_coverage"]["checked"], 1)


class WitnessTests(unittest.TestCase):
    def test_ambiguous_units_cannot_establish_equivalence(self):
        for requested, reported, expected in (
            ("мпа", "мпа", "manual"),
            ("mПа", "mПа", "manual"),
            ("МПа", "мпа", "manual"),
            ("мпа", "МПа", "manual"),
            ("МПа", "мПа", "manual"),
            ("МПа", "МПа", "covered"),
            ("мПа", "мПа", "covered"),
        ):
            with self.subTest(requested=requested, reported=reported):
                source = f"Проверить сосуд при 8 {requested}."
                report = f"Сосуд проверен при 8 {reported}."
                need, fact = parse(source, False), parse(report, True)
                self.assertEqual(need.matches(fact), expected == "covered")
                self.assertEqual(fact.matches(need), expected == "covered")
                verdict, _ = assess(source, "covered", source, report, [report])
                self.assertEqual(verdict, expected)
                decision, calls = self.evaluate(
                    source, [report], [(source, 1, report)], actual=report
                )
                self.assertEqual(decision["verdict"], expected)
                self.assertEqual(len(calls), 3)
                if expected == "manual":
                    self.assertEqual(decision["assessment"], "insufficient")

    def test_unrelated_invalid_unit_does_not_veto_a_valid_event(self):
        source = "Проверить сосуд при 8 МПа."
        rows = ["Сосуд проверен при 8 МПа.", "Привод установлен на 5 мвт."]
        decision, _ = self.evaluate(source, rows, ids=(1, 2))
        self.assertEqual(decision["verdict"], "covered")

    def test_scoped_attributes_and_corrected_bound(self):
        source = "Настроить прибор. Цвет подсветки - белый."
        for owner, expected in (("прибора", "covered"), ("станка", "manual")):
            rows = ["Прибор настроен.", f"Цвет подсветки {owner} - белый."]
            decision, _ = self.evaluate(
                source, rows, ids=(1, 2), reply=reverse_reply(1, 2)
            )
            self.assertEqual(decision["verdict"], expected)
        source = "Установить минимум 7 розеток."
        rows = ["Восемь розеток установлены.", "По факту установлено 5 розеток."]
        decision, _ = self.evaluate(source, rows, [(source, 1, rows[0])])
        self.assertEqual(decision["verdict"], "manual")
        self.assertIn("report:2", decision["evidence"])

    def test_a_pair_of_names_without_a_corresponding_fact_is_not_identity(self):
        source = "Проверить отвес."
        report = "Проверен уровень."
        for actual in (report, "Есть результат."):
            result, _ = self.evaluate(
                source,
                [report],
                [(source, 1, report), ("отвес", 1, "уровень")],
                actual=actual,
            )
            self.assertEqual(result["verdict"], "manual")

    def test_only_descriptive_text_reaches_second_context_vote(self):
        sources = [
            "Мастерская располагается на окраине города.",
            "Установка витрин в зале 18.",
        ]
        result, calls = exchange(
            documents(sources, ["Витрины не установлены."]),
            classification("", ""),
            classification(""),
            message(item(2, 1)),
            proof("contradicted", 1),
        )
        self.assertEqual(
            json.loads(calls[1]["messages"][1]["content"]), {"t1": sources[0]}
        )
        self.assertEqual(
            [x["verdict"] for x in semantic(result)], ["context", "manual"]
        )

    def test_literal_pairs_cannot_certify_changed_facts(self):
        for source, report in (
            ("Проверить приёмник.", "Передатчик проверен."),
            ("Отремонтировать редуктор.", "Редуктор установлен."),
            ("Проверить блок без крышки.", "Блок проверен. У двигателя нет крышки."),
            ("Контролёр должен известить курьера.", "Курьер известил контролёра."),
            ("Проверить рычаг.", "Слесарь проверит рычаг."),
            (
                "Проверить привод и отремонтировать мотор.",
                "Мотор проверен. Привод отремонтирован.",
            ),
            ("Проверить шкаф и пульт.", "Шкаф проверен."),
            ("Передать талон или карту до 13:30.", "Карта передана в 16:00."),
        ):
            with self.subTest(source=source):
                decision, _ = self.evaluate(
                    source, [report], [(source, 1, report)], actual=report
                )
                self.assertEqual(decision["verdict"], "manual")

    def test_shared_complement_is_independent_of_alternative_order(self):
        for actions in ("Проверить или заменить", "Заменить либо проверить"):
            source = actions + " 6 кабелей."
            for count, expected in ((4, "manual"), (6, "covered")):
                report = f"Проверено {count} кабелей."
                with self.subTest(source=source, count=count):
                    decision, _ = self.evaluate(
                        source, [report], [(source, 1, report)], actual=report
                    )
                    self.assertEqual(decision["verdict"], expected)

    def test_negative_status_keeps_its_subject_across_row_boundaries(self):
        source = "Проверить рубильник."
        first = "Рубильник проверен."
        for second, expected in (
            ("Нет доступа к порталу.", "covered"),
            ("Рубильник не проверен.", "manual"),
        ):
            for rows in ([first, second], [f"{first} {second}"]):
                with self.subTest(rows=rows):
                    decision, _ = self.evaluate(source, rows)
                    self.assertEqual(decision["verdict"], expected)

    def test_location_is_not_an_exemption_from_review(self):
        for location in ("11", "11Б"):
            source = f"Монтаж панели в здании {location}."
            decision, calls = exchange(
                documents([source], ["Монтаж отменён."]),
                classification(""),
                message(item(1, 1)),
                proof("contradicted", 1),
            )
            self.assertIn("sources", json.loads(calls[1]["messages"][1]["content"]))
            self.assertEqual(semantic(decision)[0]["verdict"], "manual")

    def test_conflict_requires_complete_row_specific_mapping(self):
        source = "Проверить клапан."
        rows = ["Клапан проверен.", "Другая запись."]
        for last in (
            proof("supported", 1, actual=[]),
            proof("supported", 1, actual="Подтверждаю"),
            mapping_reply((source, 1, rows[1])),
            mapping_reply((source, 1, rows[0]), (source, 2, rows[0])),
        ):
            result, _ = exchange(
                documents([source], rows),
                classification("Клапан"),
                message(item(1, 2, verdict="conflict")),
                proof("supported", 1),
                last,
            )
            decision = semantic(result)[0]
            self.assertEqual(decision["verdict"], "manual")
            self.assertIn("report:2", decision["evidence"])
            self.assertIn("противореч", decision["explanation"])

    def test_mapping_budget_includes_rows_and_keeps_verification_contract(self):
        source = "Подготовить чертёж."
        rows = ["Чертёж подготовлен. " + "Подробности исполнения. " * 4] * 5
        ids = list(range(1, len(rows) + 1))
        result, calls = exchange(
            documents([source], rows),
            classification("Чертёж"),
            message(item(1, *ids)),
            proof("supported", *ids, gap="Проверить"),
            mapping_reply((source, 1, "Чертёж подготовлен")),
        )
        self.assertEqual(semantic(result)[0]["verdict"], "covered")
        request = calls[-1]
        self.assertGreater(request["max_tokens"], calls[-2]["max_tokens"])
        schema = request["response_format"]["json_schema"]
        self.assertEqual(schema["name"], "verification")
        actual = schema["schema"]["properties"]["actual"]
        self.assertEqual(actual["items"]["required"], ["condition", "row", "quote"])
        self.assertGreaterEqual(actual["maxItems"], len(rows))
        self.assertEqual(
            json.loads(request["messages"][1]["content"]),
            {"source": source, "report": {f"r{i}": rows[i - 1] for i in ids}},
        )

    def evaluate(
        self, source, rows, links=None, ids=(1,), actual="Подтверждаю", *, reply=None
    ):
        result, calls = exchange(
            documents([source], rows),
            classification("Проверить задание"),
            message(item(1, *ids)),
            proof("supported", *ids, actual=actual),
            reply
            or (
                mapping_reply(*links)
                if links
                else proof("supported", *ids, actual="Подтверждаю")
            ),
        )
        if (
            reply is None
            and calls[-1]["response_format"]["json_schema"]["name"] == "reverse"
        ):
            # Old repeats and mapped citations are wrong-phase answers.
            self.assertEqual(result["execution"]["status"], "partial")
            self.assertEqual(result["execution"]["trace"][-2]["status"], "rejected")
        else:
            self.assertEqual(result["execution"]["status"], "complete")
        self.assertNotIn("Подтверждаю", str(result))
        return semantic(result)[0], calls

    def test_links_need_real_spans_and_the_uncertain_subject(self):
        source = "Отремонтировать велосипед."
        report = "Починен двухколёсный транспорт."
        for links, expected in (
            (None, "manual"),
            ([("велосипед", 1, "автомобиль")], "manual"),
            ([("самокат", 1, "транспорт")], "manual"),
            ([("Отремонтировать", 1, "Починен")], "manual"),
            ([("велосипед", 1, "двухколёсный транспорт")], "manual"),
        ):
            with self.subTest(links=links):
                decision, calls = self.evaluate(
                    source, [report], links, actual="Велосипед отремонтирован."
                )
                self.assertEqual(len(calls), 4)
                self.assertEqual(decision["verdict"], expected)
                self.assertEqual(decision["evidence_quotes"], [report])
        # A complete set of literal links still grounds a quotation, but
        # a semantic rename now requires the independent reverse selection.
        from auditor.qwen_support import quoted

        self.assertTrue(
            quoted(parse(report, True), ["двухколесный транспорт", "починен"])
        )
        self.assertFalse(quoted(parse(report, True), ["двухколесный транспорт"]))
        decision, calls = self.evaluate(
            source, [report], actual="Велосипед отремонтирован.", reply=reverse_reply(1)
        )
        self.assertEqual(len(calls), 4)
        self.assertEqual(decision["verdict"], "covered")
        self.assertEqual(decision["evidence_quotes"], [report])

    def test_two_identical_unsupported_votes_are_not_proof(self):
        for source, rows in (
            ("Проверить антенну.", ["Двигатель проверен."]),
            ("Протестировать плату адаптера.", ["Проверен корпус адаптера."]),
            ("Закрепить кабель.", ["Кабель закрепят после обеда."]),
            ("Провести осмотр опоры.", ["Бригадир поручил осмотр опоры."]),
            ("Проверить трансформатор.", ["Трансформатор проверяется."]),
            ("Согласовать схему.", ["Нам предложили согласовать схему."]),
            ("Выдать работнику пропуск.", ["Работник выдал пропуск мастеру."]),
            (
                "Технолог должен выдать пропуск стажёру.",
                ["Стажёр выдал пропуск технологу."],
            ),
            (
                "Установить привод. Тип привода - гидравлический.",
                ["Установлен электрический привод."],
            ),
            ("Выпустить бюллетень и разработать макет.", ["Бюллетень выпущен."] * 2),
        ):
            with self.subTest(source=source, rows=rows):
                decision, _ = self.evaluate(
                    source, rows, ids=tuple(range(1, len(rows) + 1))
                )
                self.assertEqual(decision["verdict"], "manual")

    def test_global_opposition_does_not_depend_on_positive_selection_or_order(self):
        for source, yes, no in (
            ("Согласовать чертёж.", "Чертёж согласован.", "Чертёж отклонён."),
            ("Смонтировать опору.", "Опора смонтирована.", "Статус: не выполнено."),
            (
                "Проверить три прибора.",
                "Три прибора проверены.",
                "Проверено два прибора.",
            ),
            (
                "Отправить файл только директору.",
                "Файл отправлен только директору.",
                "Файл отправлен кассиру.",
            ),
        ):
            for rows in ([yes, no], [no, yes]):
                with self.subTest(rows=rows):
                    decision, _ = self.evaluate(
                        source, rows, ids=(rows.index(yes) + 1,)
                    )
                    self.assertEqual(decision["verdict"], "manual")
                    self.assertIn(no, decision["evidence_quotes"])

    def test_directed_receipt_alternatives_and_independent_results(self):
        for source, report in (
            ("Подготовить перечень или схему.", "Схема подготовлена."),
            (
                "Поставщик должен отправить устройство покупателю.",
                "Покупатель получил устройство от поставщика.",
            ),
            (
                "Отправить файл только директору.",
                "Файл отправлен только директору. Кран установлен.",
            ),
            ("Проверить реле.", "Реле проверено. Крышка не установлена."),
        ):
            with self.subTest(source=source):
                decision, _ = self.evaluate(source, [report])
                self.assertEqual(decision["verdict"], "covered")

    def test_default_budget_includes_group_and_proof_turns(self):
        docs = documents(["Проверить муфту."] * 36, ["Муфта проверена."])

        def respond(messages):
            data = json.loads(messages[-1]["content"])
            if "sources" in data:
                return message(
                    *[
                        {
                            "source": r["id"],
                            "evidence": ["report:1"],
                            "verdict": "covered",
                        }
                        for r in data["sources"]
                    ]
                )
            if "source" in data:
                return proof("supported", 1)
            return classification(*["Проверить муфту"] * len(data))

        default = Qwen("http://127.0.0.1:8080/v1").max_steps
        for limit, status in ((default, "complete"), (22, "partial")):
            model = Mock(model="local", max_steps=limit, side_effect=respond)
            result = run_audit(docs, model, lambda _: None)
            self.assertEqual(result["execution"]["status"], status)
            self.assertLessEqual(model.call_count, limit)
