"""Both strategies must check real, independently selectable document rows."""

import json
import unittest
from unittest.mock import Mock

from auditor.agent import run_audit
from auditor.qwen_claims import clauses
from auditor.qwen_evidence import context_allowed, neutral_heading
from auditor.qwen_support import ledger
from tests.test_qwen_checklist import unanimous
from tests.test_qwen_cycle import (
    classification,
    documents,
    item,
    message,
    proof_reply,
    reverse_reply,
    semantic,
)

STRATEGIES = ("reverse", "checklist")


def audit(
    source, texts, strategy, ids=(1,), *, conflict=(), background=False, candidates=()
):
    """Deliberately optimistic answers, including a question with no qualifiers."""

    def respond(request):
        body = json.loads(request[-1]["content"])
        if "questions" in body:
            answer = {
                "fact": "Результат получен",
                "answer": "yes",
                "evidence": list(body["report"]),
            }
            return {"content": json.dumps({key: answer for key in body["questions"]})}
        if "choices" in body:
            return reverse_reply(*ids)
        if "source" in body:
            if "report" not in body:
                return {"content": json.dumps({"questions": ["Работа выполнена?"]})}
            return proof_reply("supported", *ids)
        if "sources" in body:
            if candidates:
                return message(item(1, *candidates, verdict="manual"))
            choice = (
                item(1, *conflict, verdict="conflict") if conflict else item(1, *ids)
            )
            return message(choice)
        return classification("" if background else "Выполнить работу")

    model = Mock(side_effect=respond, max_steps=12, model="local")
    result = run_audit(
        documents([source], texts), model, lambda _: None, strategy=strategy
    )
    if result["execution"]["status"] != "complete":
        raise AssertionError("Unexpected partial review")
    return semantic(result)[0]


class CounterevidenceTests(unittest.TestCase):
    def test_short_name_does_not_hide_the_numbered_subject(self):
        source = "Изготовить контрольную бирку № 81 без логотипа."
        good = "Контрольная бирка № 81 изготовлена без логотипа."
        for extra, expected in (
            ("Бирка № 81 содержит логотип.", "manual"),
            ("На бирке № 81 размещён логотип.", "manual"),
            ("Бирка № 18 содержит логотип.", "covered"),
            ("На этикетке № 81 размещён логотип.", "covered"),
            ("На бирке № 81 логотип отсутствует.", "covered"),
        ):
            for rows in ([good, extra], [extra, good], [extra + " " + good]):
                for strategy in STRATEGIES:
                    with self.subTest(rows=rows, strategy=strategy):
                        selected = next(i for i, t in enumerate(rows, 1) if good in t)
                        entry = audit(
                            source,
                            rows,
                            strategy,
                            (selected,),
                            candidates=tuple(range(1, len(rows) + 1)),
                        )
                        self.assertEqual(entry["verdict"], expected)
                        if expected == "manual":
                            self.assertCountEqual(entry["evidence_quotes"], rows)

    def test_numbered_prohibition_is_not_limited_to_the_full_description(self):
        source = "На контрольной бирке № 81 логотип запрещён."
        good = "На контрольной бирке № 81 нет логотипа."
        for code, expected in ((81, "manual"), (18, "covered")):
            for strategy in STRATEGIES:
                with self.subTest(code=code, strategy=strategy):
                    rows = [good, f"На бирке № {code} размещён логотип."]
                    entry = audit(source, rows, strategy)
                    self.assertEqual(entry["verdict"], expected)
                    self.assertCountEqual(
                        entry["evidence_quotes"], rows if code == 81 else [good]
                    )

    def test_receipt_requires_the_direction_in_any_word_order(self):
        source = "Мастер должен передать ключ токарю."
        for line, expected in (
            ("Токарь получил ключ от мастера.", "covered"),
            ("Утром токарь получил ключ от мастера.", "covered"),
            ("От мастера токарь получил ключ.", "covered"),
            ("От мастера ключ получил токарь.", "covered"),
            ("От токаря мастер получил ключ.", "manual"),
            ("Мастер получил ключ от токаря.", "manual"),
            ("Курьер получил ключ от мастера для токаря.", "manual"),
            ("От курьера токарь получил ключ.", "manual"),
        ):
            for strategy in STRATEGIES:
                with self.subTest(line=line, strategy=strategy):
                    entry = audit(source, [line], strategy)
                    self.assertEqual(entry["verdict"], expected)

    def test_selected_count_does_not_hide_an_inflected_correction(self):
        source = "Передать 11 папок."
        good = "Передано 11 папок."
        for update, expected in (
            ("Уточнение: переданы 3 папки.", "insufficient"),
            ("Переданы 3 папки.", "insufficient"),
            ("Уточнение: 3 папки.", "insufficient"),
            ("Переданы 3 рамки.", "supported"),
            ("Проверены 3 папки.", "supported"),
            ("Переданы 3 папки для архива.", "supported"),
        ):
            for rows in ([good, update], [update, good], [good + " " + update]):
                for strategy in STRATEGIES:
                    with self.subTest(strategy=strategy, rows=rows):
                        selected = next(i for i, t in enumerate(rows, 1) if good in t)
                        entry = audit(source, rows, strategy, (selected,))
                        self.assertEqual(entry["assessment"], expected)
                        if expected == "insufficient":
                            self.assertCountEqual(entry["evidence_quotes"], rows)

    def test_count_updates_respect_location_ids_and_word_order(self):
        source = "Проверить 3 сетки на участке № 16."
        good = "Проверены 3 сетки на участке № 16."
        for code, expected in ((16, "manual"), (17, "covered")):
            for strategy in STRATEGIES:
                with self.subTest(strategy=strategy, code=code):
                    rows = [good, f"На участке № {code} проверено 7 сеток."]
                    entry = audit(source, rows, strategy)
                    self.assertEqual(entry["verdict"], expected)
                    self.assertCountEqual(
                        entry["evidence_quotes"], rows if code == 16 else [good]
                    )

    def test_counts_are_not_inferred_from_modifiers_or_unlinked_totals(self):
        for strategy in STRATEGIES:
            for rows in (
                ["Поставлен 8-ступенчатый насос."],
                ["Поставлено 5 насосов.", "Поставлено 3 насоса."],
            ):
                with self.subTest(strategy=strategy, rows=rows):
                    entry = audit("Поставить 8 насосов.", rows, strategy)
                    self.assertEqual(entry["assessment"], "insufficient")
            entry = audit("Поставить 8 насосов.", ["Поставлено 8 насосов."], strategy)
            self.assertEqual(entry["assessment"], "supported")

    def test_property_is_the_subject_of_a_second_operation(self):
        source = "Напечатать билет без штампа."
        good = "Билет напечатан без штампа."
        for bad in (
            "На билете напечатан штамп.",
            "Штамп напечатан на билете.",
            "На билете штамп напечатан.",
            "Штамп на билете напечатан.",
        ):
            for rows in (
                [good, bad],
                [bad, good],
                [good + " " + bad],
                [bad + " " + good],
            ):
                for strategy in STRATEGIES:
                    for ids in (
                        (next(i for i, t in enumerate(rows, 1) if good in t),),
                        tuple(range(1, len(rows) + 1)),
                    ):
                        with self.subTest(strategy=strategy, rows=rows, ids=ids):
                            entry = audit(source, rows, strategy, ids)
                            self.assertEqual(entry["verdict"], "manual")
                            self.assertCountEqual(entry["evidence_quotes"], rows)

    def test_exclusion_is_still_checked_when_compare_found_a_conflict(self):
        source = "Изготовить панель № 31 без экрана."
        success = "Панель № 31 изготовлена без экрана."
        for strategy in STRATEGIES:
            for number, expected in ((31, "manual"), (32, "covered")):
                with self.subTest(strategy=strategy, number=number):
                    rows = [success, f"На панели № {number} установлен экран."]
                    same = number == 31
                    entry = audit(
                        source,
                        rows,
                        strategy,
                        (1, 2) if same else (1,),
                        conflict=(2,) if same else (),
                    )
                    self.assertEqual(entry["verdict"], expected)
                    self.assertCountEqual(
                        entry["evidence_quotes"], rows if same else [success]
                    )

    def test_missing_restriction_or_wrong_owner_does_not_prove_absence(self):
        source = "Изготовить панель без экрана."
        good = "Панель изготовлена."
        for strategy in STRATEGIES:
            for detail, verdict in (
                ("Экран у панели отсутствует.", "covered"),
                ("У панели экран отсутствует.", "covered"),
                ("У панели нет экрана.", "covered"),
                ("Экран у стойки отсутствует.", "manual"),
                ("Экран у панели отклонён.", "manual"),
                ("Экран у панели не отсутствует.", "manual"),
                ("Панель изготовлена с экраном.", "manual"),
                ("У панели не будет экрана.", "manual"),
                ("", "manual"),
            ):
                for rows in (
                    [good + " " + detail],
                    [detail + " " + good],
                    [good, detail] if detail else [good],
                ):
                    with self.subTest(strategy=strategy, rows=rows):
                        entry = audit(
                            source, rows, strategy, tuple(range(1, len(rows) + 1))
                        )
                        self.assertEqual(entry["verdict"], verdict)

    def test_absence_belongs_to_the_property_not_the_action(self):
        for strategy in STRATEGIES:
            for report in ("На билете напечатан штамп.", "На бланке напечатан штамп."):
                with self.subTest(strategy=strategy, report=report):
                    rows = ["Билет напечатан.", "Штамп на билете отсутствует.", report]
                    entry = audit(
                        "Напечатать билет без штампа.", rows, strategy, (1, 2)
                    )
                    self.assertEqual(
                        entry["verdict"], "manual" if "билете" in report else "covered"
                    )

    def test_denial_of_one_renamed_object_cannot_be_hidden_by_another(self):
        source = "Проверить холодильник № 18."
        yes = "Агрегат № 18 проверен."
        extra = "Радиатор № 29 проверен."
        denial = "Агрегат № 18 не проверен."
        for strategy in STRATEGIES:
            for joined in (yes + " " + extra, extra + " " + yes):
                for rows in (
                    [joined, denial],
                    [denial, joined],
                    [joined + " " + denial],
                    [denial + " " + joined],
                ):
                    with self.subTest(strategy=strategy, rows=rows):
                        selected = next(i for i, t in enumerate(rows, 1) if yes in t)
                        entry = audit(source, rows, strategy, (selected,))
                        self.assertEqual(entry["verdict"], "manual")
                        self.assertCountEqual(entry["evidence_quotes"], rows)

    def test_checklist_cannot_drop_an_unresolved_conflict_before_questions(self):
        for joined in (
            "Корабль проверен. Причал проверен.",
            "Причал проверен. Корабль проверен.",
        ):
            rows = [joined, "Корабль не проверен."]
            entry = audit("Проверить судно.", rows, "checklist")
            self.assertEqual(entry["verdict"], "manual")
            self.assertCountEqual(entry["evidence_quotes"], rows)

    def test_conflicting_derivative_cannot_be_replaced_by_an_unrelated_object(self):
        source = "Проверить электронасос."
        good = "Электропомпа проверена."
        extra = "Реле проверено."
        bad = "Электропомпа не проверена."
        for strategy in STRATEGIES:
            for joined in (extra + " " + good, good + " " + extra):
                for rows in ([joined, bad], [bad, joined], [joined + " " + bad]):
                    with self.subTest(strategy=strategy, rows=rows):
                        selected = next(i for i, t in enumerate(rows, 1) if good in t)
                        entry = audit(source, rows, strategy, (selected,))
                        self.assertEqual(entry["verdict"], "manual")
                        self.assertCountEqual(entry["evidence_quotes"], rows)

    def test_negated_result_and_its_positive_counterpart_stay_together(self):
        for strategy in STRATEGIES:
            for good, bad in (
                ("Файлы не скопированы.", "Файлы скопированы."),
                ("Файлы не дублированы.", "Файлы дублированы."),
            ):
                for rows in ([good, bad], [bad, good], [good + " " + bad]):
                    with self.subTest(strategy=strategy, rows=rows):
                        entry = audit(
                            "Не копировать файлы.",
                            rows,
                            strategy,
                            (next(i for i, t in enumerate(rows, 1) if good in t),),
                        )
                        self.assertEqual(entry["verdict"], "manual")
                        self.assertCountEqual(entry["evidence_quotes"], rows)

    def test_known_other_object_does_not_block_the_result(self):
        for strategy in STRATEGIES:
            for extra in ("Пульт проверен.", "Прибор № 17 проверен."):
                with self.subTest(strategy=strategy, extra=extra):
                    denial = extra.replace("проверен", "не проверен")
                    rows = [extra + " Прибор № 16 проверен.", denial]
                    entry = audit("Проверить прибор № 16.", rows, strategy)
                    self.assertEqual(entry["verdict"], "covered")
                    self.assertEqual(entry["evidence_quotes"], rows[:1])

    def test_roles_follow_case_in_both_word_orders(self):
        source = "Куратор должен пригласить эксперта."
        for strategy in STRATEGIES:
            for fact, verdict in (
                ("Эксперта пригласил куратор.", "covered"),
                ("Куратор пригласил эксперта.", "covered"),
                ("Эксперт пригласил куратора.", "manual"),
                ("Куратора пригласил эксперт.", "manual"),
            ):
                with self.subTest(strategy=strategy, fact=fact):
                    self.assertEqual(
                        audit(source, [fact], strategy)["verdict"], verdict
                    )

    def test_passive_agent_is_not_the_named_patient(self):
        source = "Наставник должен пригласить ученика."
        for fact, expected in (
            ("Ученик приглашён наставником.", "covered"),
            ("Наставником приглашён ученик.", "covered"),
            ("Наставник приглашён учеником.", "manual"),
            ("Учеником приглашён наставник.", "manual"),
        ):
            for strategy in STRATEGIES:
                with self.subTest(strategy=strategy, fact=fact):
                    self.assertEqual(
                        audit(source, [fact], strategy)["verdict"], expected
                    )


class PolarityTests(unittest.TestCase):
    def test_present_tense_counterevidence_survives_positive_selection(self):
        source = "Напечатать плакат № 18 без эмблемы."
        good = "Плакат № 18 напечатан без эмблемы."
        for number in (18, 19):
            other = f"Плакат № {number} содержит эмблему."
            for rows in ([good, other], [other, good]):
                for strategy in STRATEGIES:
                    with self.subTest(strategy=strategy, rows=rows):
                        entry = audit(
                            source,
                            rows,
                            strategy,
                            (rows.index(good) + 1,),
                            candidates=(1, 2),
                        )
                        self.assertEqual(
                            entry["verdict"], "manual" if number == 18 else "covered"
                        )
                        self.assertCountEqual(
                            entry["evidence_quotes"], rows if number == 18 else [good]
                        )

    def test_existing_property_cannot_disappear_in_a_dependent_clause(self):
        source = "Напечатать обложку без номера."
        for text, expected in (
            ("Обложка напечатана без номера, но содержит номер.", "manual"),
            ("Обложка напечатана без номера и включает номер.", "manual"),
            ("Обложка напечатана без номера, но вкладыш содержит номер.", "covered"),
            ("Обложка напечатана без номера и не содержит номера.", "covered"),
        ):
            for strategy in STRATEGIES:
                with self.subTest(text=text, strategy=strategy):
                    self.assertEqual(
                        audit(source, [text], strategy)["verdict"], expected
                    )

    def test_unselected_present_property_and_distinct_owner(self):
        source = "Напечатать паспорт № 43 без печати."
        good = "Паспорт № 43 напечатан без печати."
        for extra, expected in (
            ("Паспорт № 43 включает печать.", "manual"),
            ("Печать содержит паспорт № 43.", "manual"),
            ("В паспорте № 43 фигурирует печать.", "manual"),
            ("Паспорт № 42 включает печать.", "covered"),
            ("Талон № 43 включает печать.", "covered"),
            ("Паспорт № 43 не содержит печати.", "covered"),
            ("Печать на паспорте № 43 не отсутствует.", "manual"),
            ("Паспорт № 43 напечатан. Талон содержит печать.", "covered"),
        ):
            for rows in (
                [good, extra],
                [extra, good],
                [good + " " + extra],
                [extra + " " + good],
            ):
                for strategy in STRATEGIES:
                    with self.subTest(strategy=strategy, rows=rows):
                        selected = next(i for i, t in enumerate(rows, 1) if good in t)
                        entry = audit(
                            source,
                            rows,
                            strategy,
                            (selected,),
                            candidates=tuple(range(1, len(rows) + 1)),
                        )
                        self.assertEqual(entry["verdict"], expected)
                        if expected == "manual":
                            self.assertCountEqual(entry["evidence_quotes"], rows)

    def test_negative_record_is_about_the_property(self):
        for strategy in STRATEGIES:
            rows = ["Панель изготовлена без экрана.", "Экран у панели не отсутствует."]
            entry = audit("Изготовить панель без экрана.", rows, strategy)
            self.assertEqual(entry["verdict"], "manual")
            self.assertCountEqual(entry["evidence_quotes"], rows)
        for detail, expected in (
            ("На билете адрес не указан.", "covered"),
            ("Адрес на билете не указан.", "covered"),
            ("Адрес не указан на бланке.", "manual"),
            ("На билете адрес не проверен.", "manual"),
            ("На билете адрес не будет указан.", "manual"),
        ):
            for strategy in STRATEGIES:
                for rows in (
                    ["Билет напечатан.", detail],
                    [detail, "Билет напечатан."],
                    ["Билет напечатан, " + detail.lower()],
                ):
                    with self.subTest(rows=rows, strategy=strategy):
                        entry = audit(
                            "Напечатать билет без адреса.",
                            rows,
                            strategy,
                            tuple(range(1, len(rows) + 1)),
                        )
                        self.assertEqual(entry["verdict"], expected)

    def test_exclusion_binds_every_coordinated_property(self):
        source = "Напечатать жетон без эмблемы и номера."
        for proof, expected in (
            ("Жетон напечатан без номера и эмблемы.", "covered"),
            ("Жетон напечатан. На жетоне нет эмблемы и номера.", "covered"),
            ("Жетон напечатан без эмблемы. Номер на жетоне не указан.", "covered"),
            ("Жетон напечатан без эмблемы.", "manual"),
            ("Жетон напечатан без номера. На листе нет эмблемы.", "manual"),
        ):
            for strategy in STRATEGIES:
                with self.subTest(strategy=strategy, proof=proof):
                    self.assertEqual(
                        audit(source, [proof], strategy)["verdict"], expected
                    )
        for strategy in STRATEGIES:
            for extra in ("Жетон содержит эмблему.", "Номер напечатан на жетоне."):
                rows = ["Жетон напечатан без номера и эмблемы.", extra]
                with self.subTest(strategy=strategy, extra=extra):
                    entry = audit(source, rows, strategy)
                    self.assertEqual(entry["verdict"], "manual")
                    self.assertCountEqual(entry["evidence_quotes"], rows)

    def test_shared_negative_predicate_retains_both_objects(self):
        for proof, expected in (
            ("Свет и нагрев не включены.", "covered"),
            ("Свет не включён, нагрев не включён.", "covered"),
            ("Свет не включён, нагрев включён.", "manual"),
            ("Нагрев не включён, свет включён.", "manual"),
            ("Свет не включён.", "manual"),
            ("Нагрев не включён.", "manual"),
        ):
            for strategy in STRATEGIES:
                with self.subTest(strategy=strategy, proof=proof):
                    entry = audit("Не включать свет и нагрев.", [proof], strategy)
                    self.assertEqual(entry["verdict"], expected)

    def test_trailing_ban_governs_both_nouns(self):
        source = "В буклете имена и адреса под запретом."
        for text, expected in (
            ("В буклете имена и адреса отсутствуют.", "covered"),
            ("В буклете нет имён и адресов.", "covered"),
            ("В буклете есть имена. В буклете нет адресов.", "manual"),
            ("В буклете имена отсутствуют. Адреса есть в буклете.", "manual"),
            ("В буклете нет адресов.", "manual"),
        ):
            for strategy in STRATEGIES:
                with self.subTest(text=text, strategy=strategy):
                    self.assertEqual(
                        audit(source, [text], strategy)["verdict"], expected
                    )
        for strategy in STRATEGIES:
            for other, expected in (("В буклете", "covered"), ("В справке", "manual")):
                details = ["В буклете нет имён.", f"{other} нет адресов."]
                for rows in (details, details[::-1]):
                    with self.subTest(rows=rows, strategy=strategy):
                        entry = audit(source, rows, strategy, (1, 2))
                        self.assertEqual(entry["verdict"], expected)

    def test_disjunction_cannot_drop_a_shared_restriction(self):
        for strategy in STRATEGIES:
            for result, expected in (
                ("Билет напечатан.", "manual"),
                ("Талон напечатан без номера.", "covered"),
            ):
                with self.subTest(strategy=strategy, result=result):
                    source = "Напечатать билет или талон без номера."
                    self.assertEqual(
                        audit(source, [result], strategy)["verdict"], expected
                    )

    def test_no_defects_is_not_a_denial_of_the_inspection(self):
        for suffix, expected in (
            ("у пульта нет повреждений.", "covered"),
            ("дефектов у пульта нет.", "covered"),
            ("у пульта нет результата проверки.", "manual"),
            ("проверки пульта нет.", "manual"),
            ("пульт не проверен.", "manual"),
        ):
            for rows in (
                ["Пульт проверен, " + suffix],
                ["Пульт проверен.", suffix.capitalize()],
            ):
                for strategy in STRATEGIES:
                    with self.subTest(rows=rows, strategy=strategy):
                        entry = audit("Проверить пульт.", rows, strategy)
                        self.assertEqual(entry["verdict"], expected)
        for strategy in STRATEGIES:
            for suffix, expected in (
                ("но замечаний нет.", "covered"),
                ("но результата нет.", "manual"),
                ("но нет результата проверки.", "manual"),
                ("но лишь частично.", "manual"),
                ("однако пульт не проверен.", "manual"),
            ):
                with self.subTest(strategy=strategy, suffix=suffix):
                    self.assertEqual(
                        audit(
                            "Проверить пульт.", ["Пульт проверен, " + suffix], strategy
                        )["verdict"],
                        expected,
                    )

    def test_same_object_distinct_operations(self):
        source = "Проверить микроскоп."
        good = "Микроскоп проверен."
        for extra, expected in (
            ("Микроскоп не упакован.", "covered"),
            ("Микроскоп не проверен.", "manual"),
        ):
            for rows in ([good + " " + extra], [extra + " " + good], [good, extra]):
                for strategy in STRATEGIES:
                    with self.subTest(rows=rows, strategy=strategy):
                        self.assertEqual(
                            audit(source, rows, strategy)["verdict"], expected
                        )

    def test_denial_of_a_required_part_is_never_an_incidental_detail(self):
        for source, success, denial in (
            (
                "Проверить и упаковать микроскоп.",
                "Микроскоп проверен.",
                "Микроскоп не упакован.",
            ),
            (
                "Проверить пульт с дисплеем.",
                "Пульт с дисплеем проверен.",
                "У пульта нет дисплея.",
            ),
        ):
            for rows in (
                [success + " " + denial],
                [denial + " " + success],
                [success, denial],
            ):
                for strategy in STRATEGIES:
                    with self.subTest(source=source, rows=rows, strategy=strategy):
                        entry = audit(source, rows, strategy)
                        self.assertEqual(entry["verdict"], "manual")
                        self.assertCountEqual(entry["evidence_quotes"], rows)

    def test_alternative_number_is_bound_to_the_actual_result(self):
        for codes in ("№ 21 или № 29", "№ 29 либо № 21"):
            for code, expected in ((29, "covered"), (21, "manual")):
                for strategy in STRATEGIES:
                    with self.subTest(codes=codes, code=code, strategy=strategy):
                        source = f"Проверить датчик {codes}."
                        rows = [
                            "Датчик № 21 проверен.",
                            f"Датчик № {code} не проверен.",
                        ]
                        entry = audit(source, rows, strategy)
                        self.assertEqual(entry["verdict"], expected)
                        self.assertEqual(
                            rows[1] in entry["evidence_quotes"], expected == "manual"
                        )

    def test_explicit_alternative_keeps_the_chosen_branch_and_its_denials(self):
        for source in ("Напечатать билет или талон.", "Напечатать талон либо билет."):
            for fact, expected in (
                ("Билет не напечатан.", "covered"),
                ("Талон не напечатан.", "manual"),
            ):
                for rows in (
                    ["Талон напечатан. " + fact],
                    [fact + " Талон напечатан."],
                    ["Талон напечатан.", fact],
                ):
                    for strategy in STRATEGIES:
                        with self.subTest(source=source, rows=rows, strategy=strategy):
                            self.assertEqual(
                                audit(source, rows, strategy)["verdict"], expected
                            )


class ContextTests(unittest.TestCase):
    def test_heading_order_does_not_change_the_second_context_vote(self):
        labels = [
            "Описание размещения экспонатов:",
            "Место комплектования коллекции",
            "Зал открыт 14.11.1998.",
        ]
        for sources in (labels, labels[::-1]):
            for strategy in STRATEGIES:
                with self.subTest(sources=sources, strategy=strategy):
                    model = Mock(
                        side_effect=[
                            classification("", "", ""),
                            classification("", "", ""),
                        ],
                        max_steps=2,
                        model="local",
                    )
                    result = run_audit(
                        documents(sources, ["Экспонаты размещены."]),
                        model,
                        lambda _: None,
                        strategy=strategy,
                    )
                    self.assertEqual(result["execution"]["status"], "complete")
                    self.assertEqual(model.call_count, 2)
                    self.assertEqual(
                        [r["verdict"] for r in semantic(result)], ["context"] * 3
                    )

    def test_action_in_a_heading_is_not_an_independent_assignment(self):
        headings = ("Описание размещения материалов:", "Место размещения материалов")
        for heading in headings:
            for strategy in STRATEGIES:
                with self.subTest(heading=heading, strategy=strategy):
                    row = audit(
                        heading, ["Материалы размещены."], strategy, background=True
                    )
                    self.assertEqual(row["verdict"], "context")
                    self.assertFalse(row["evidence"])
        for task in (
            "Размещение материалов",
            "Проведение осмотра корпуса",
            "Описание размещения материалов: согласовать порядок.",
            "Описание размещения материалов. Требуется контроль.",
            "Описание размещения материалов без маркировки",
            "Описание размещения 10 изделий",
        ):
            self.assertFalse(context_allowed(task), task)

    def test_inflected_ban_does_not_authorise_a_completed_action(self):
        for task in (
            "В реестре запрещено публиковать фотографии.",
            "Не публиковать фотографии в реестре.",
        ):
            for strategy in STRATEGIES:
                with self.subTest(strategy=strategy, task=task):
                    entry = audit(
                        task,
                        ["В реестре опубликованы фотографии."],
                        strategy,
                        background=True,
                    )
                    self.assertEqual(entry["verdict"], "manual")

    def test_prohibition_inflection_and_preposition_do_not_change_polarity(self):
        for source in (
            "В описи сокращения под запретом.",
            "Сокращения в описи запрещены.",
        ):
            for strategy in STRATEGIES:
                for row, expected in (
                    ("В описи указаны сокращения.", "manual"),
                    ("В описи сокращений нет.", "covered"),
                ):
                    with self.subTest(source=source, strategy=strategy, row=row):
                        self.assertFalse(context_allowed(source))
                        entry = audit(source, [row], strategy, background=True)
                        self.assertEqual(entry["verdict"], expected)

    def test_nominal_task_and_dated_description(self):
        for source in (
            "Ламинирование пропусков.",
            "Шлифовка поверхности.",
            "Пломбирование корпуса.",
            "Ламинирование пропусков и удостоверений.",
            "Шлифовка поверхности на станке.",
            "Пломбирование счётчиков воды.",
        ):
            with self.subTest(source=source):
                self.assertFalse(context_allowed(source))
                self.assertFalse(context_allowed("Общие положения. " + source))
        for source in (
            "Пломбирование корпуса выполнено в 2014 году.",
            "Реконструкция здания завершилась в 1982 году.",
            "Учреждение основано 17.04.1965.",
            "Сведения о месте проведения работ.",
        ):
            self.assertTrue(context_allowed(source), source)

    def test_caption_cannot_turn_a_constraint_into_metadata(self):
        for caption in ("В сводке повторения недопустимы:", "Приложения обязательны:"):
            self.assertFalse(neutral_heading(caption))
            self.assertFalse(context_allowed(caption))
        self.assertTrue(neutral_heading("Сведения о работе:"))

    def test_descriptions_do_not_depend_on_the_machine_calendar(self):
        for strategy in STRATEGIES:
            for source in (
                "Музей открыт в 1964 году.",
                "Музей открыт в 2092 году.",
                "Сведения о здании: корпус построен в 1976 году.",
                "Зал открыт в 1975 году, корпус построен в 1982 году.",
                "Склад построен в 1987 году и цех открыт в 2001 году.",
                "В 1999 году открыт филиал и в 2006 году создан архив.",
                "История центра — мастерская основана в 1908 году.",
                "Мастерская основана в 1908 году; зал открыт в 1975 году.",
                "О музее: когда-то здесь работала мастерская.",
                "История здания — ранее оно принадлежало фабрике.",
                "Описание площадки: павильон открыт для посетителей.",
            ):
                with self.subTest(strategy=strategy, source=source):
                    entry = audit(
                        source, ["Получены материалы."], strategy, background=True
                    )
                    self.assertEqual(entry["verdict"], "context")
                    self.assertFalse(entry["evidence"])

    def test_descriptive_prefix_does_not_hide_an_obligation(self):
        for condition in (
            "осмотр в 2007 году.",
            "обновить архив в 2020 году.",
            "ремонт до 2005 года.",
        ):
            self.assertFalse(
                context_allowed("В 1999 году открыт филиал и " + condition)
            )
        for separator in (": ", ", ", " — ", "; ", ". ", "\n"):
            for condition in (
                "добавить 4 окна.",
                "отчёт обязателен.",
                "выпуск в 2034 году.",
                "давление — 6 бар.",
                "копии недопустимы.",
                "цвет: зелёный.",
                "качество — нормировано.",
                "требуется контроль.",
            ):
                source = "Зал построен в 1990 году" + separator + condition
                self.assertFalse(context_allowed(source), source)

    def test_two_votes_cannot_remove_a_prohibition_or_its_violation(self):
        source = "В каталоге повторы недопустимы."
        for strategy in STRATEGIES:
            for text, expected in (
                ("В каталоге указаны повторы.", "manual"),
                ("В словаре нет повторов.", "manual"),
                ("В каталоге нет опечаток.", "manual"),
                ("В каталоге размещены примеры.", "manual"),
                ("Повторы в каталоге отсутствуют.", "covered"),
            ):
                with self.subTest(strategy=strategy, text=text):
                    entry = audit(source, [text], strategy, background=True)
                    self.assertEqual(entry["verdict"], expected)
            rows = ["Повторы в каталоге отсутствуют.", "В каталоге указаны повторы."]
            entry = audit(source, rows, strategy, background=True)
            self.assertEqual(entry["verdict"], "manual")
            self.assertCountEqual(entry["evidence_quotes"], rows)


class PredicateScopeTests(unittest.TestCase):
    def test_short_reference_and_scope_of_negation(self):
        source = "Изготовить настенную табличку № А-31 без лака."
        good = "Настенная табличка № А-31 изготовлена без лака."
        for detail, conflict in (
            ("Табличка № А-31 не изготовлена.", True),
            ("Табличка № А-32 не изготовлена.", False),
            ("Рамка № А-31 не изготовлена.", False),
            ("Табличка № А-31 содержит лак.", True),
            ("Табличка № А-31 содержит не только лак, но и краску.", True),
            ("Табличка № А-31 содержит не только краску, но и лак.", True),
            ("Рамка № А-31 содержит не только лак, но и краску.", False),
            ("Лак с таблички № А-31 не удалён.", True),
            ("Табличка № А-31 не содержит лака.", False),
        ):
            for rows in ([good, detail], [detail, good], [good + " " + detail]):
                for strategy in STRATEGIES:
                    with self.subTest(rows=rows, strategy=strategy):
                        selected = next(i for i, t in enumerate(rows, 1) if good in t)
                        entry = audit(
                            source,
                            rows,
                            strategy,
                            (selected,),
                            candidates=tuple(range(1, len(rows) + 1)),
                        )
                        self.assertEqual(
                            entry["verdict"], "manual" if conflict else "covered"
                        )
                        if conflict:
                            self.assertCountEqual(entry["evidence_quotes"], rows)

    def test_absence_must_belong_to_the_result(self):
        source = "Напечатать дорожную памятку № 52 без логотипа."
        good = "Дорожная памятка № 52 напечатана."
        for detail, expected in (
            ("Дорожная памятка № 52 не содержит логотипа.", "covered"),
            ("Памятка № 52 не содержит логотип.", "covered"),
            ("На памятке № 52 нет логотипа.", "covered"),
            ("Логотип на памятке № 52 не проверен.", "manual"),
            ("На памятке № 52 логотип не удалён.", "manual"),
            ("Памятка № 51 не содержит логотипа.", "manual"),
            ("Дорожная карточка № 52 не содержит логотипа.", "manual"),
            ("Памятка № 52 не содержит маркировки.", "manual"),
            ("Памятка № 52 не скрывает логотип.", "manual"),
            ("Логотип не содержит памятку № 52.", "manual"),
            ("Памятка № 52 не будет содержать логотип.", "manual"),
        ):
            for rows in ([good, detail], [detail, good], [detail + " " + good]):
                for strategy in STRATEGIES:
                    with self.subTest(rows=rows, strategy=strategy):
                        entry = audit(
                            source, rows, strategy, tuple(range(1, len(rows) + 1))
                        )
                        self.assertEqual(entry["verdict"], expected)

    def test_ban_and_nonpast_do_not_certify_an_outcome(self):
        for source, text, expected in (
            (
                "Запрещено устанавливать ограждение.",
                "Ограждение установлено.",
                "manual",
            ),
            ("Запрещено проверять прибор.", "Прибор проверен.", "manual"),
            ("Запрещено проверять прибор.", "Прибор не проверен.", "covered"),
            (
                "Запрещено устанавливать ограждение № 52.",
                "Ограждение № 52 установлено.",
                "manual",
            ),
            ("Проверить редуктор.", "Редуктор проверят.", "manual"),
            ("Настроить монитор.", "Монитор настроят позднее.", "manual"),
            ("Проверить редуктор.", "Редуктор проверен.", "covered"),
        ):
            for strategy in STRATEGIES:
                with self.subTest(source=source, text=text, strategy=strategy):
                    self.assertEqual(
                        audit(source, [text], strategy)["verdict"], expected
                    )

    def test_explicit_ban_in_the_ledger(self):
        facts = {1: clauses("Прибор не проверен.", True)}
        (row,) = ledger("Прибор запрещено проверить.", [1], facts, semantic=True)
        self.assertEqual(row.positive, [1])
        self.assertFalse(row.negative or row.uncertain)

    def test_ban_survives_an_uncited_result_in_the_other_aspect(self):
        source = "Запрещено восстанавливать стенд № 8."
        good = "Стенд № 8 не восстанавливали."
        for detail, expected in (
            ("Стенд № 8 восстановлен.", "manual"),
            ("Стенд № 9 восстановлен.", "covered"),
            ("Стенд № 8 проверен.", "covered"),
        ):
            for rows in ([good, detail], [detail, good], [detail + " " + good]):
                for strategy in STRATEGIES:
                    with self.subTest(rows=rows, strategy=strategy):
                        selected = next(i for i, t in enumerate(rows, 1) if good in t)
                        entry = audit(source, rows, strategy, (selected,))
                        self.assertEqual(entry["verdict"], expected)
                        if expected == "manual":
                            self.assertCountEqual(entry["evidence_quotes"], rows)

    def test_anaphora_cannot_switch_the_numbered_object(self):
        for source in (
            "Проверить рамку № 63 и упаковать её.",
            "Проверить зажим № 63 и упаковать его.",
        ):
            noun, suffix = ("Рамка", "а") if "рамку" in source else ("Зажим", "")
            first = f"{noun} № 63 проверен{suffix}"
            second = f"{noun} № 63 упакован{suffix}"
            for code, expected in ((63, "covered"), (64, "manual")):
                for rows in (
                    [first + " и " + f"{noun} № {code} упакован{suffix}."],
                    [first + ".", f"{noun} № {code} упакован{suffix}."],
                ):
                    with self.subTest(source=source, rows=rows):
                        result, _ = unanimous(source, rows, first + "?", second + "?")
                        self.assertEqual(semantic(result)[0]["verdict"], expected)

    def test_subject_pronoun_is_distinct_from_a_new_possessive_phrase(self):
        source = "Проверить втулки и заменить втулки."
        for result, expected in (
            ("они заменены.", "covered"),
            ("они не заменены.", "manual"),
            ("струны заменены.", "manual"),
            ("их крепления заменены.", "manual"),
        ):
            with self.subTest(result=result):
                answer, _ = unanimous(
                    source,
                    ["Втулки проверены и " + result],
                    "Втулки проверены?",
                    "Втулки заменены?",
                )
                self.assertEqual(semantic(answer)[0]["verdict"], expected)

    def test_status_with_its_own_subject_does_not_attach_to_a_neighbour(self):
        source = "Проверить гигрометр."
        good = "Гигрометр проверен."
        for status, adverse in (
            ("Статус: экран не установлен.", False),
            ("Состояние: тахометр не проверен.", False),
            ("Статус: гигрометр не проверен.", True),
            ("Статус: не выполнено.", True),
        ):
            for rows in ([good, status], [status, good], [good + " " + status]):
                with self.subTest(rows=rows):
                    selected = next(i for i, t in enumerate(rows) if good in t)
                    facts = {i: clauses(t, True) for i, t in enumerate(rows)}
                    (row,) = ledger(source, [selected], facts, semantic=True)
                    self.assertEqual(bool(row.negative or row.uncertain), adverse)

    def test_uncited_update_after_parts(self):
        source = "Доставить 15 рулонов."
        parts = ["Доставлено 9 рулонов.", "Ещё доставлено 6 рулонов."]
        for extra, expected in (
            ("Суммарно доставлено 13 рулонов.", "manual"),
            ("Доставлено 15 рулонов.", "covered"),
            ("Проверено 13 рулонов.", "covered"),
            ("Доставлено 13 коробок.", "covered"),
        ):
            for rows in ([*parts, extra], [extra, *parts[::-1]]):
                with self.subTest(rows=rows):
                    ids = tuple(rows.index(s) + 1 for s in parts)
                    result, _ = unanimous(source, rows, "Рулоны доставлены?", ids=ids)
                    (entry,) = semantic(result)
                    self.assertEqual(entry["verdict"], expected)
                    if expected == "manual":
                        self.assertCountEqual(entry["evidence_quotes"], rows)

    def test_requested_reversal_requires_both_results_in_document_order(self):
        source = "Демонтировать светильник и затем установить светильник."
        first = "Светильник демонтирован."
        second = "Светильник установлен."
        for rows, expected in (
            ([first, second], "covered"),
            ([first + " " + second], "covered"),
            ([second, first], "manual"),
            ([first], "manual"),
            ([first, "Светильник не установлен."], "manual"),
            ([first, "Установлен выключатель."], "manual"),
            ([first, second, first], "manual"),
        ):
            with self.subTest(rows=rows):
                result, _ = unanimous(
                    source, rows, "Светильник демонтирован?", "Светильник установлен?"
                )
                self.assertEqual(semantic(result)[0]["verdict"], expected)

    def test_order_is_the_document_order_for_the_same_instance(self):
        source = "Демонтировать светильник № 34 и затем установить светильник № 34."
        for code, expected in ((34, "covered"), (35, "manual")):
            rows = ["Светильник № 34 демонтирован.", f"Светильник № {code} установлен."]
            result, _ = unanimous(
                source,
                rows,
                "Светильник № 34 демонтирован?",
                "Светильник № 34 установлен?",
                ids=(2, 1),
            )
            self.assertEqual(semantic(result)[0]["verdict"], expected)

    def test_order_marker_for_another_task_does_not_resolve_a_reversal(self):
        facts = {1: clauses("Привод отключён. Привод включён. Зажим проверен.", True)}
        for source, conflict in (
            ("Отключить привод и включить привод, затем проверить зажим.", True),
            ("Отключить привод, затем включить привод и проверить зажим.", False),
        ):
            rows = ledger(source, [1], facts, semantic=True)
            self.assertEqual(any(row.negative for row in rows), conflict)

    def test_update_to_a_partial_delivery_stays_with_its_destination(self):
        source = "Доставить 15 рулонов на склад № 27."
        parts = [
            "Доставлено 9 рулонов на склад № 27.",
            "Ещё доставлено 6 рулонов на склад № 27.",
        ]
        for code, expected in ((27, "manual"), (28, "covered")):
            rows = [*parts, f"Доставлено 13 рулонов на склад № {code}."]
            result, _ = unanimous(source, rows, "Рулоны доставлены?", ids=(1, 2))
            (entry,) = semantic(result)
            self.assertEqual(entry["verdict"], expected)
            self.assertCountEqual(
                entry["evidence_quotes"], rows if code == 27 else parts
            )

    def test_clauses_retain_amount_and_distinguish_item_dimensions(self):
        (required,) = clauses("Доставить 15 м кабеля.", False)[0].values
        parts = [
            clauses(text, True)[0].values[0]
            for text in ("Доставлено 12 м кабеля.", "Ещё доставлено 3 м кабеля.")
        ]
        self.assertIs(required.accepts_parts(parts, additive=True), True)
        self.assertIsNone(required.accepts_parts(parts, additive=False))
        parts[1] = clauses("Ещё доставлено 4 м кабеля.", True)[0].values[0]
        self.assertIs(required.accepts_parts(parts, additive=True), False)
        parts[1] = clauses("Доставлен кабель длиной 3 м.", True)[0].values[0]
        self.assertIsNone(required.accepts_parts(parts, additive=True))
        self.assertFalse(clauses("Доставлен двухслойный кабель.", True)[0].values)

    def test_short_passive_preserves_polarity_and_tense(self):
        source = "Снять и заменить кожух."
        for line, expected in (
            ("Кожух снят и заменён.", "covered"),
            ("Кожух снят. Кожух заменён.", "covered"),
            ("Кожух не снят. Кожух заменён.", "manual"),
            ("Кожух будет снят. Кожух заменён.", "manual"),
            ("Кожух снят. Кожух лишь частично заменён.", "manual"),
        ):
            with self.subTest(line=line):
                result, _ = unanimous(source, [line], "Кожух снят?", "Кожух заменён?")
                self.assertEqual(semantic(result)[0]["verdict"], expected)
