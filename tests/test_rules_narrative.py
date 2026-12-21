import unittest

from auditor.documents import Document, Fragment
from auditor.rules import Result, run_rules
from auditor.rules_budget import Budget, Entry
from auditor.rules_core import Field
from auditor.rules_narrative import check_narrative, remove_superseded_coverage


def document(role, *texts):
    return Document(
        role,
        role,
        [
            Fragment(
                f"{role}:{index}",
                f"Фрагмент {index}",
                text,
                page=1 if role == "report" else None,
            )
            for index, text in enumerate(texts, 1)
        ],
    )


def audit(specification, report, *, application=(), budget=None, prior=None):
    documents = {
        "specification": document("specification", *specification),
        "report": document("report", *report),
    }
    if application:
        documents["application"] = document("application", *application)
    result = Result(documents)
    if prior:
        result.findings.append(prior)
    check_narrative(result, budget, documents)
    return result.finish()


class NarrativeTests(unittest.TestCase):
    def test_run_rules_prohibition_review_replaces_only_its_coverage(self):
        for duplicate in (False, True):
            for other_work in (False, True):
                with self.subTest(duplicate=duplicate, other_work=other_work):
                    requirement = "Запрещено обновлять архив."
                    report = "Архив обновлён."
                    if other_work:
                        requirement += " Проверить пломбу."
                        report += " Пломба проверена."
                    documents = {
                        "specification": document("specification", requirement),
                        "report": document("report", report),
                    }
                    expected_refs = {"specification:1", "report:1"}
                    if duplicate:
                        documents["application"] = document("application", requirement)
                        expected_refs.add("application:1")
                    result = run_rules(documents)
                    comparisons = [
                        item
                        for item in result["comparisons"]
                        if item["code"] == "task_scope"
                    ]
                    (manual,) = [
                        item for item in comparisons if item["verdict"] == "manual"
                    ]
                    self.assertEqual(
                        {manual["source"], *manual["evidence"]}, expected_refs
                    )
                    remaining = [item for item in comparisons if item is not manual]
                    expected_counts = {"manual": 1}
                    if other_work:
                        (covered,) = remaining
                        self.assertEqual(covered["verdict"], "covered")
                        self.assertIn("пломба проверена", covered["explanation"])
                        expected_counts["passed"] = 1
                    else:
                        self.assertEqual(remaining, [])
                    self.assertEqual(
                        result["coverage"]["by_code"]["task_scope"], expected_counts
                    )

    def test_explicit_prohibition_and_reworded_action_need_manual_review(self):
        for requirement, report in (
            (
                "Запрещено обновлять архивные карточки.",
                "Специалисты откорректировали архивные учётные карточки.",
            ),
            (
                "Не обновлять архивные карточки.",
                "Архивные учётные карточки откорректированы.",
            ),
            (
                "Обновить архивные карточки.",
                "Архивные учётные карточки не откорректированы.",
            ),
        ):
            with self.subTest(report=report):
                result = audit([requirement], [report])
                (finding,) = result["findings"]
                self.assertEqual(
                    (finding["code"], finding["type"]), ("task_scope", "manual")
                )
                self.assertEqual(finding["sources"], ["specification:1", "report:1"])
                self.assertIn("запрет", finding["explanation"])

    def test_uncertain_polarity_does_not_invent_a_prohibition_conflict(self):
        cases = (
            (
                "Не только обновить архивные карточки, но и сверить каталог.",
                "Откорректировали архивные учётные карточки.",
            ),
            (
                "Обновить архивные карточки не позже окончания смены.",
                "Откорректировали архивные учётные карточки.",
            ),
            (
                "Запрещено обновлять архивные карточки.",
                "Архивные учётные карточки проверили.",
            ),
            (
                "Запрещено обновлять архивные карточки.",
                "Откорректировали текущие учётные формы.",
            ),
            (
                "Запрещено обновлять архивные карточки.",
                "Специалисты не откорректировали архивные учётные карточки.",
            ),
            (
                "Запрещено обновлять архивные карточки.",
                "Архивные карточки не обновлены.",
            ),
            (
                "Нельзя не обновлять архивные карточки.",
                "Откорректировали архивные учётные карточки.",
            ),
            ("Обновить архивные карточки.", "Архивные карточки обновлены."),
        )
        for requirement, report in cases:
            with self.subTest(requirement=requirement, report=report):
                self.assertEqual(audit([requirement], [report])["findings"], [])

    def test_supersession_is_independent_of_source_order_and_enrichment(self):
        requirement = "Установить насос с фильтром"
        report = "Насос установлен без фильтра"
        message = f"Исходная работа «{requirement}», в отчёте «{report}»."
        result = Result({})
        result.compare("task_scope", "covered", message, ["report:1", "application:1"])
        result.compare(
            "task_scope",
            "covered",
            message,
            ["report:1", "application:1", "specification:1", "budget:2"],
        )
        result.compare("task_scope", "covered", message, ["report:2", "application:1"])

        remove_superseded_coverage(
            result,
            ["specification:1", "application:1", "report:1"],
            requirement,
            report,
        )

        self.assertEqual([item["source"] for item in result.comparisons], ["report:2"])
        self.assertEqual(result.checks["task_scope"], {"passed": 1})

    def test_run_rules_supersedes_coverage_when_two_plan_sources_merge(self):
        requirement = "Установить насос с фильтром."
        documents = {
            "application": document("application", requirement),
            "specification": document(
                "specification", requirement, "Проверить клапан."
            ),
            "report": document(
                "report", "Насос установлен без фильтра.", "Клапан проверен."
            ),
        }
        result = run_rules(documents)
        scope_checks = [
            item for item in result["comparisons"] if item["code"] == "task_scope"
        ]
        self.assertCountEqual(
            [
                (item["verdict"], {item["source"], *item["evidence"]})
                for item in scope_checks
            ],
            [
                ("conflict", {"application:1", "specification:1", "report:1"}),
                ("covered", {"specification:2", "report:2"}),
            ],
        )
        self.assertEqual(
            result["coverage"]["by_code"]["task_scope"], {"passed": 1, "failed": 1}
        )

    def test_run_rules_keeps_other_work_in_same_fragments(self):
        documents = {
            "specification": document(
                "specification", "Установить насос с фильтром. Проверить клапан."
            ),
            "report": document(
                "report", "Насос установлен без фильтра. Клапан проверен."
            ),
        }
        result = run_rules(documents)
        coverage = [
            item
            for item in result["comparisons"]
            if item["code"] == "task_scope" and item["verdict"] == "covered"
        ]
        (independent,) = coverage
        self.assertIn("клапан", independent["explanation"])
        self.assertEqual(independent["source"], "specification:1")
        self.assertEqual(independent["evidence"], ["report:1"])
        self.assertEqual(
            result["coverage"]["by_code"]["task_scope"], {"passed": 1, "failed": 1}
        )

    def test_run_rules_drops_only_scope_coverage_superseded_by_conflict(self):
        documents = {
            "specification": document(
                "specification",
                "Установить насос с фильтром. Трудозатраты: 2 часа.",
                "Проверить клапан.",
            ),
            "report": document(
                "report",
                "Насос установлен без фильтра. Трудозатраты: 2 часа.",
                "Клапан проверен.",
            ),
        }
        result = run_rules(documents)
        task_checks = {
            (item["code"], item["source"], tuple(item["evidence"]), item["verdict"])
            for item in result["comparisons"]
            if item["code"] in {"task_scope", "task_hours"}
        }
        self.assertEqual(
            task_checks,
            {
                ("task_scope", "specification:1", ("report:1",), "conflict"),
                ("task_scope", "specification:2", ("report:2",), "covered"),
                ("task_hours", "specification:1", ("report:1",), "covered"),
            },
        )
        self.assertEqual(
            result["coverage"]["by_code"]["task_scope"], {"passed": 1, "failed": 1}
        )

    def test_one_missing_item_in_an_inline_list(self):
        outcome = audit(
            ["Просим отполировать пластины, призмы и линзы."],
            ["Пластины отполированы.", "Линзы отполированы."],
        )
        (finding,) = outcome["findings"]
        self.assertEqual(
            (finding["code"], finding["type"]), ("task_missing", "missing")
        )
        self.assertIn("призмы", finding["explanation"])
        self.assertEqual(
            set(finding["sources"]), {"specification:1", "report:1", "report:2"}
        )

    def test_unparsed_mention_in_full_report_blocks_missing(self):
        outcome = audit(
            ["Просим отполировать пластины, призмы и линзы."],
            [
                "Пластины отполированы.",
                "Линзы отполированы.",
                "У призм теперь зеркальная поверхность.",
            ],
        )
        (finding,) = outcome["findings"]
        self.assertEqual((finding["code"], finding["type"]), ("task_scope", "manual"))
        self.assertEqual(finding["sources"], ["specification:1", "report:3"])

    def test_mention_distinctiveness_is_local_to_the_enumeration(self):
        requirement = ["Отполировать оправы, образцы и медальоны."]
        application = ["Упаковать образцы перед отправкой."]
        siblings = ["Оправы отполированы.", "Медальоны отполированы."]

        mentioned = audit(
            requirement,
            [*siblings, "У образцов теперь ровная блестящая поверхность."],
            application=application,
        )
        (finding,) = mentioned["findings"]
        self.assertEqual((finding["code"], finding["type"]), ("task_scope", "manual"))
        self.assertEqual(finding["sources"], ["specification:1", "report:3"])

        omitted = audit(requirement, siblings, application=application)
        (finding,) = omitted["findings"]
        self.assertEqual(
            (finding["code"], finding["type"]), ("task_missing", "missing")
        )
        self.assertEqual(
            finding["sources"], ["specification:1", "report:1", "report:2"]
        )

    def test_bullet_list_with_inherited_action(self):
        outcome = audit(
            ["Отполировать:", "- линзы", "- оправы", "- пластины"],
            ["Линзы отполированы.", "Пластины отполированы."],
        )
        (finding,) = outcome["findings"]
        self.assertEqual(finding["code"], "task_missing")
        self.assertIn("оправы", finding["explanation"])
        self.assertIn("specification:3", finding["sources"])

    def test_opposite_action_on_the_same_object(self):
        outcome = audit(
            ["Смонтировать защитные экраны."],
            ["После осмотра рабочие демонтировали защитные экраны."],
        )
        (finding,) = outcome["findings"]
        self.assertEqual((finding["code"], finding["type"]), ("task_scope", "conflict"))
        self.assertIn("противоположное действие", finding["explanation"])

    def test_explicit_extra_and_pdf_line_break(self):
        outcome = audit(
            ["Отполировать выгнутые пластины и линзы."],
            [
                "Выгнутые пластины отполи-\nрованы.",
                "Линзы отполированы.",
                "Дополнительно отполированы призмы.",
            ],
        )
        (finding,) = outcome["findings"]
        self.assertEqual(finding["code"], "task_extra")
        self.assertEqual(finding["sources"], ["report:3", "specification:1"])

    def test_negation_is_local_to_the_item(self):
        outcome = audit(
            ["Отполировать линзы и призмы."],
            ["Линзы отполированы, а призмы не отполированы."],
        )
        (finding,) = outcome["findings"]
        self.assertEqual((finding["code"], finding["type"]), ("task_scope", "conflict"))
        self.assertIn("призмы", finding["explanation"])
        self.assertEqual(finding["sources"], ["specification:1", "report:1"])

    def test_ordinal_identifier_and_polarity_require_a_shared_object(self):
        examples = (
            (
                "Упаковать пробники во втором отсеке.",
                "Пробники упакованы в третьем отсеке.",
            ),
            ("Отполировать оправу № R-32.", "Оправа № R-35 отполирована."),
            ("Упаковать образцы с прокладками.", "Образцы упакованы без прокладок."),
        )
        for before, after in examples:
            with self.subTest(before=before):
                outcome = audit([before], [after])
                (finding,) = outcome["findings"]
                self.assertEqual(
                    (finding["code"], finding["type"]), ("task_scope", "conflict")
                )
                self.assertEqual(finding["sources"], ["specification:1", "report:1"])

    def test_paraphrase_and_different_object_are_not_conflicts(self):
        for proof in (
            "Поверхность кварца доведена до зеркального блеска.",
            "Стекло отполировано в третьем отсеке.",
        ):
            with self.subTest(proof=proof):
                result = audit(
                    ["Отполировать кварцевую линзу во втором отсеке."], [proof]
                )
                self.assertFalse(
                    any(item["type"] != "manual" for item in result["findings"])
                )

    def test_budget_names_anchor_scope_without_amounts(self):
        row = Fragment(
            "budget:2",
            "Строка 2",
            "Упаковка фотографических пластин",
            cells=[
                Fragment("budget:2:A2", "A2", "Упаковка фотографических пластин"),
            ],
        )
        budget = Budget(
            [Entry(row.text, Field(), Field(), Field(), None, row)], Field(), []
        )
        outcome = audit(
            [],
            ["Фотографические пластины упакованы.", "Дополнительно упакованы оправы."],
            budget=budget,
        )
        (finding,) = outcome["findings"]
        self.assertEqual(finding["code"], "task_extra")
        self.assertEqual(finding["sources"], ["report:2", "budget:2:A2"])

    def test_numbered_tasks_not_processed_again(self):
        outcome = audit(
            ["Задача № 5: отполировать линзы."],
            ["Задача № 5: линзы не отполированы."],
        )
        self.assertEqual(outcome["findings"], [])

    def test_long_report_uses_local_past_tense_and_keeps_negation_local(self):
        outcome = audit(
            [
                "Предусмотрено полное описание работ. Отполировать медные оправы и латунные пластины."
            ],
            [
                (
                    "12 июня мастер отполировал латунные пластины в мастерской, "
                    "а после осмотра сотрудники не отполировали медные оправы коллекции на участке."
                ),
            ],
        )
        (finding,) = outcome["findings"]
        self.assertEqual((finding["code"], finding["type"]), ("task_scope", "conflict"))
        self.assertIn("не отполировали медные оправы", finding["explanation"])
        self.assertNotIn("не отполировали латунные", finding["explanation"])
        self.assertEqual(finding["sources"], ["specification:1", "report:1"])

    def test_multiple_local_actions_do_not_hide_missing_list_member(self):
        outcome = audit(
            ["Отполировать: медные оправы; кварцевые линзы; латунные пластины."],
            [
                (
                    "Исполнитель сообщил: 12 июня мастер отполировал медные оправы музея, "
                    "затем специалисты отполировали латунные пластины на участке."
                ),
            ],
        )
        (finding,) = outcome["findings"]
        self.assertEqual(finding["code"], "task_missing")
        self.assertIn("кварцевые линзы", finding["explanation"])

    def test_explicit_extra_does_not_require_other_confirmed_items(self):
        outcome = audit(
            ["Отполировать кварцевую линзу."],
            ["Дополнительно специалисты упаковали держатели."],
        )
        self.assertEqual([item["code"] for item in outcome["findings"]], ["task_extra"])
        auxiliary = audit(
            ["Отполировать кварцевую линзу."],
            [
                (
                    "Мастер отполировал кварцевую линзу. "
                    "Дополнительно специалисты подготовили салфетки для обработки поверхности."
                ),
            ],
        )
        self.assertFalse(
            any(item["code"] == "task_extra" for item in auxiliary["findings"])
        )

    def test_conditional_status_is_manual(self):
        outcome = audit(
            ["Отполировать медные оправы."],
            ["Если подтвердится заявка, сотрудники не отполировали медные оправы."],
        )
        self.assertTrue(outcome["findings"])
        self.assertTrue(all(item["type"] == "manual" for item in outcome["findings"]))

    def test_existing_finding_for_same_statement_is_not_duplicated(self):
        prior = {
            "code": "task_scope",
            "type": "conflict",
            "sources": ["specification:1", "report:1"],
            "explanation": "Призмы не отполированы.",
        }
        outcome = audit(
            ["Отполировать призмы."], ["Призмы не отполированы."], prior=prior
        )
        self.assertEqual(outcome["findings"], [prior])
