import unittest
from pathlib import Path

from auditor.documents import Document, Fragment, load_document
from auditor.rules import Result, run_rules
from auditor.rules_tasks import check_tasks


def doc(role, *texts):
    return Document(
        role,
        role,
        [
            Fragment(f"{role}:{index}", f"строка {index}", value)
            for index, value in enumerate(texts, 1)
        ],
    )


def audit(*inputs):
    documents = {item.role: item for item in inputs}
    result = Result(documents)
    check_tasks(result, documents)
    return result.finish()


def codes(result):
    return {item["code"] for item in result["findings"]}


class TaskRulesTests(unittest.TestCase):
    def test_attachment_action_and_identifiers_distinguish_materials(self):
        cases = (
            (
                "Приложить схему установки фильтра.",
                "Схема снятия фильтра",
                "Схема установки фильтра",
                "Легенда: Б1 -> В3",
            ),
            (
                "Приложить паспорт компрессора № 46.",
                "Паспорт компрессора № 61",
                "Паспорт компрессора №46",
                "1 | объём | 36",
            ),
            (
                "Приложить ведомость оборудования номер АБ-16.2.",
                "Ведомость оборудования № АБ-16.3",
                "Ведомость оборудования № АБ-16.2",
                "1 | позиция | 33",
            ),
        )
        for requirement, wrong, right, content in cases:
            with self.subTest(requirement=requirement):
                plan = doc("specification", requirement)
                partial = audit(plan, doc("report", wrong, content))
                (verdict,) = partial["comparisons"]
                self.assertNotEqual(verdict["verdict"], "covered")
                self.assertIn("specification:1", partial["findings"][0]["sources"])
                self.assertIn("report:1", partial["findings"][0]["sources"])
                full = audit(plan, doc("report", wrong, content, right, content))
                (verdict,) = full["comparisons"]
                self.assertEqual(verdict["verdict"], "covered")
                self.assertEqual(verdict["evidence"], ["report:3", "report:4"])

    def test_one_attachment_does_not_cover_another_requirement_or_number(self):
        result = audit(
            doc("application", "Приложить формуляр калибровки счётчика № К-34."),
            doc("specification", "Приложить формуляр калибровки счётчика № К-72."),
            doc("report", "Формуляр калибровки счётчика № К-34", "Канал | отсчёт | 57"),
        )
        self.assertEqual(
            [(item["source"], item["verdict"]) for item in result["comparisons"]],
            [("application:1", "covered"), ("specification:1", "missing")],
        )
        partial = audit(
            doc("specification", "Приложить формуляр калибровки счётчика № К-34."),
            doc("report", "Формуляр калибровки счётчика", "Канал | отсчёт | 57"),
        )
        (verdict,) = partial["comparisons"]
        self.assertEqual(verdict["verdict"], "manual")

    def test_same_task_number_does_not_hide_object_change_across_documents(self):
        cases = (
            (
                "Ремонт редуктора",
                "Монтаж камеры",
                "Камера установлена",
                ["application:1", "specification:1"],
            ),
            (
                "Монтаж кронштейна в цехе",
                "Монтаж кронштейна в цехе",
                "Реле в цехе установлено",
                ["specification:1", "report:1"],
            ),
            (
                "Подготовка трафарета",
                "Подготовка этикетки",
                "Этикетка подготовлена",
                ["application:1", "specification:1"],
            ),
            (
                "Сборка рамы",
                "Сборка продольной рамы",
                "Поперечная балка собрана",
                ["specification:1", "report:1"],
            ),
        )
        for application, specification, report, sources in cases:
            with self.subTest(report=report):
                result = audit(
                    doc("application", f"Задача № 76: {application}."),
                    doc("specification", f"Задача № 76: {specification}."),
                    doc("report", f"Задача № 76: {report}."),
                )
                (finding,) = result["findings"]
                self.assertEqual(
                    (finding["code"], finding["type"]), ("task_scope", "manual")
                )
                self.assertEqual(finding["sources"], sources)
                self.assertFalse(
                    any(c["verdict"] == "covered" for c in result["comparisons"])
                )

    def test_matching_hours_and_task_number_do_not_cover_incomparable_objects(self):
        first = "Монтаж датчика влажности"
        second = "Монтаж датчика освещения"
        for application, specification, report, sources in (
            (first, second, second, ["application:1", "specification:1"]),
            (first, first, second, ["specification:1", "report:1"]),
        ):
            with self.subTest(sources=sources):
                result = audit(
                    doc("application", f"Задача № 17: {application}. 5 часов."),
                    doc("specification", f"Задача № 17: {specification}. 5 часов."),
                    doc("report", f"Задача № 17: {report} выполнен. 5 часов."),
                )
                (finding,) = result["findings"]
                self.assertEqual(
                    (finding["code"], finding["type"]), ("task_scope", "manual")
                )
                self.assertEqual(finding["sources"], sources)
                self.assertNotIn(
                    "covered",
                    {
                        item["verdict"]
                        for item in result["comparisons"]
                        if item["code"] == "task_scope"
                    },
                )

    def test_numbered_objects_are_checked_independent_of_description_length(self):
        cases = (
            ("Монтаж насоса", "Монтаж датчика давления воды"),
            (
                "Монтаж насоса",
                (
                    "При осмотре линии описан монтаж датчика давления воды "
                    "на входном коллекторе с настройкой диапазона измерения"
                ),
            ),
            (
                "Ремонт опорного подшипника приводного барабана линии",
                "Ремонт направляющей втулки подвижного золотника гидроцилиндра",
            ),
        )
        for expected, reported in cases:
            with self.subTest(reported=reported):
                result = audit(
                    doc("specification", f"Задача № 17: {expected}. 6 часов."),
                    doc("report", f"Задача № 17: {reported}. 6 часов."),
                )
                (finding,) = result["findings"]
                self.assertEqual(
                    (finding["code"], finding["type"]), ("task_scope", "manual")
                )
                self.assertEqual(finding["sources"], ["specification:1", "report:1"])
                self.assertIn(reported.lower(), finding["explanation"])
                self.assertTrue(
                    any(
                        c["code"] == "task_hours" and c["verdict"] == "covered"
                        for c in result["comparisons"]
                    )
                )

    def test_same_object_in_detailed_description_ignores_action_and_place_qualifiers(
        self,
    ):
        result = audit(
            doc(
                "application",
                "Задача № 17: Плановый осмотр входного обратного клапана резервной "
                "промывочной линии системы охлаждения привода.",
            ),
            doc(
                "specification",
                "Задача № 17: Осмотр входного обратного клапана "
                "резервной промывочной линии системы охлаждения привода.",
            ),
            doc(
                "report",
                "Задача № 17: В закрытом помещении технической галереи осмотрен "
                "входной обратный клапан резервной промывочной линии системы "
                "охлаждения привода после остановки оборудования.",
            ),
        )
        self.assertFalse(result["findings"])

    def test_numbered_scope_manual_merges_plan_and_report_sources(self):
        result = audit(
            doc("application", "Задача № 17: Монтаж панели."),
            doc("specification", "Задача № 17: Монтаж кронштейна."),
            doc("report", "Задача № 17: Монтаж штатива выполнен."),
        )
        (finding,) = result["findings"]
        self.assertEqual((finding["code"], finding["type"]), ("task_scope", "manual"))
        refs = ["application:1", "specification:1", "report:1"]
        self.assertEqual(finding["sources"], refs)
        (comparison,) = result["comparisons"]
        self.assertEqual([comparison["source"], *comparison["evidence"]], refs)
        for text in ("панели", "кронштейна", "штатива"):
            self.assertIn(text, finding["explanation"])
        self.assertEqual(result["coverage"]["by_code"]["task_scope"]["manual"], 1)

    def test_unnumbered_narrative_does_not_create_scope_manuals(self):
        result = audit(
            doc("specification", "Работа: осмотр клапана после промывки."),
            doc(
                "report",
                "Работа: выполнена проверка обратного клапана при запуске линии.",
            ),
        )
        self.assertFalse(any(f["code"] == "task_scope" for f in result["findings"]))

    def test_internal_identifiers_are_distinct_from_task_numbers_and_fields(self):
        for original, changed in (("№ 31", "№ 32"), ("ID К-31", "ID К-32")):
            for across_plan in (True, False):
                with self.subTest(original=original, across_plan=across_plan):
                    result = audit(
                        doc(
                            "application",
                            f"Задача № 83: Осмотр клапана {original}. 4 ч.",
                        ),
                        doc(
                            "specification",
                            f"Задача № 83: Осмотр клапана {changed if across_plan else original}. 4 ч.",
                        ),
                        doc(
                            "report",
                            f"Задача № 83: Осмотр клапана {changed} выполнен. 4 ч.",
                        ),
                    )
                    (finding,) = result["findings"]
                    self.assertEqual(
                        (finding["code"], finding["type"]), ("task_scope", "manual")
                    )
                    self.assertIn("идентификатор", finding["explanation"])
                    self.assertEqual(
                        finding["sources"],
                        ["application:1", "specification:1"]
                        if across_plan
                        else ["specification:1", "report:1"],
                    )
        clean = audit(
            doc("application", "Задача № 83: Осмотреть клапан № 31. 4 ч."),
            doc(
                "specification",
                "Задача № 83: Осмотр клапана №31. 4 ч. Срок до 09.09.2026.",
            ),
            doc(
                "report",
                "Задача № 83: Клапан №31 осмотрен. 4 часа. Дата выполнения 08.09.2026.",
            ),
        )
        self.assertFalse(clean["findings"])
        self.assertTrue(
            any(
                c["code"] == "task_scope" and c["verdict"] == "covered"
                for c in clean["comparisons"]
            )
        )

    def test_partial_work_requires_review_but_equivalent_word_forms_cover(self):
        application = doc("application", "Задача № 76: установка ограждения.")
        for text in (
            "Задача № 76: смонтировать ограждение и испытать крепления.",
            "Задача № 76: смонтировать ограждение. Испытать крепления.",
        ):
            with self.subTest(text=text):
                specification = doc("specification", text)
                partial = audit(
                    application,
                    specification,
                    doc("report", "Задача № 76: ограждение установлено."),
                )
                (finding,) = partial["findings"]
                self.assertEqual(
                    (finding["code"], finding["type"]), ("task_scope", "manual")
                )
                self.assertEqual(finding["sources"], ["specification:1", "report:1"])
                full = audit(
                    application,
                    specification,
                    doc(
                        "report",
                        "Задача № 76: ограждение установлено. Крепления испытаны.",
                    ),
                )
                self.assertFalse(full["findings"])

    def test_partial_list_of_objects_is_not_covered(self):
        result = audit(
            doc("specification", "Задача № 76: установить ограждение и перегородку."),
            doc("report", "Задача № 76: ограждение установлено."),
        )
        (finding,) = result["findings"]
        self.assertEqual((finding["code"], finding["type"]), ("task_scope", "manual"))
        self.assertIn("часть перечисленных в задании объектов", finding["explanation"])

    def test_substituted_task(self):
        result = audit(
            doc("application", "Задача №17 «Монтаж», категория А, 12 ч, срок 11 июня."),
            doc("report", "Задача №99 «Демонтаж», категория Б, 5 ч, дата 18 июня."),
        )
        self.assertEqual(codes(result), {"task_missing", "task_extra"})
        for finding in result["findings"]:
            self.assertEqual(set(finding["sources"]), {"application:1", "report:1"})

    def test_application_and_specification_conflict_for_same_task(self):
        result = audit(
            doc("application", "Задача № 83: снять навес."),
            doc("specification", "Задача № 83: смонтировать навес."),
            doc("report", "Задача № 83: навес смонтирован."),
        )
        (finding,) = result["findings"]
        self.assertEqual((finding["code"], finding["type"]), ("task_scope", "conflict"))
        self.assertEqual(finding["sources"], ["application:1", "specification:1"])
        self.assertIn("снять навес", finding["explanation"])
        self.assertIn("смонтировать навес", finding["explanation"])
        self.assertFalse(any(c["verdict"] == "covered" for c in result["comparisons"]))

    def test_no_work_statement_and_unrelated_same_number_are_not_covered(self):
        plan = doc("application", "Задача № 83: установить навес.")
        specification = doc("specification", "Задача № 83: монтаж навеса.")
        cases = (
            ("Итоговый отчёт. Работы не выполнялись.", "task_missing", "missing"),
            ("Задача № 83: подготовлен бюджет.", "task_scope", "manual"),
        )
        for text, code, kind in cases:
            with self.subTest(text=text):
                result = audit(plan, specification, doc("report", text))
                (finding,) = result["findings"]
                self.assertEqual((finding["code"], finding["type"]), (code, kind))
                self.assertIn("specification:1", finding["sources"])
                self.assertIn("report:1", finding["sources"])
                self.assertFalse(
                    any(c["verdict"] == "covered" for c in result["comparisons"])
                )
        result = audit(
            plan, specification, doc("report", "Задача № 83: навес смонтирован.")
        )
        self.assertFalse(result["findings"])
        self.assertTrue(any(c["verdict"] == "covered" for c in result["comparisons"]))

    def test_same_task_explicit_fields(self):
        result = audit(
            doc(
                "application",
                "Заявка № ST-042",
                "Задание №8: монтаж стоек. "
                "Категория A. Трудозатраты: 12,5 чел.-ч. Срок: 11 июня 2026 г.",
            ),
            doc(
                "report",
                "По заявке № ST-043",
                "Задача №8: стойки смонтированы. "
                "Категория Б, 5 часов. Выполнено 18.06.2026.",
            ),
        )
        self.assertEqual(
            codes(result),
            {
                "application_ref",
                "task_category",
                "task_hours",
                "task_deadline",
            },
        )
        self.assertTrue(all(f["type"] == "conflict" for f in result["findings"]))

    def test_rewording_and_early_completion(self):
        result = audit(
            doc("application", "Работа: установка стоек; проверка датчиков."),
            doc(
                "specification", "Завершить монтаж стоек не позднее 11 июня 2026 года."
            ),
            doc("report", "Стойки смонтированы 10.06.2026. Датчики протестированы."),
        )
        self.assertFalse(result["findings"])
        self.assertEqual(
            [
                x["code"] for x in result["comparisons"] if x["verdict"] == "covered"
            ].count("task_scope"),
            2,
        )
        self.assertIn("task_deadline", {x["code"] for x in result["comparisons"]})

    def test_wrong_semantics_and_denial(self):
        for text in (
            "Крепления демонтированы.",
            "Монтаж креплений не выполнен.",
            "Крепления не были смонтированы.",
            "Монтаж креплений отложен.",
        ):
            with self.subTest(text=text):
                result = audit(
                    doc("application", "Задача №2: монтаж креплений."),
                    doc("report", "Задача №2: " + text),
                )
                self.assertEqual(codes(result), {"task_scope"})
                self.assertEqual(result["findings"][0]["type"], "conflict")

    def test_negation_of_separate_clause_does_not_change_done_work(self):
        result = audit(
            doc("application", "Работа: монтаж креплений."),
            doc(
                "report",
                "Крепления смонтированы без повреждений. Покраска не выполнялась.",
            ),
        )
        self.assertFalse(result["findings"])

    def test_task_table_hours_against_report_prose(self):
        specification = doc(
            "specification",
            "№ задачи",
            "Вид работ",
            "Трудозатраты, чел.-ч",
            "63",
            "Проверка датчиков",
            "5",
        )
        for value in ("5,0", "7"):
            with self.subTest(value=value):
                result = audit(
                    specification,
                    doc(
                        "report",
                        f"Задача № 63. Датчики протестированы. Затрачено {value} ч.",
                    ),
                )
                self.assertEqual(
                    codes(result), {"task_hours"} if value == "7" else set()
                )
                self.assertTrue(
                    any(x["code"] == "task_hours" for x in result["comparisons"])
                )
                if result["findings"]:
                    self.assertEqual(
                        result["findings"][0]["sources"],
                        ["specification:6", "report:1"],
                    )

    def test_flattened_docx_and_pdf_table(self):
        result = audit(
            doc(
                "application",
                "№ задачи",
                "Наименование работ",
                "Категория",
                "Срок",
                "Трудозатраты, ч",
                "17",
                "Монтаж",
                "А",
                "11 июня",
                "12",
                "19",
                "Проверка датчиков",
                "Б",
                "15 июня",
                "2",
            ),
            doc(
                "report",
                "№ задачи | Выполненные работы | Категория | Дата выполнения | Часы\n"
                "17 | Монтаж | A | 10 июня | 12\n"
                "19 | Проверка датчиков | Б | 15 июня | 3",
            ),
        )
        self.assertEqual(codes(result), {"task_hours"})
        self.assertEqual(
            result["findings"][0]["sources"], ["application:15", "report:1"]
        )

    def test_missing_extra_and_duplicate_rows(self):
        result = audit(
            doc(
                "application",
                "Задача №1: ремонт насоса.",
                "Задача №2: проверка датчиков.",
            ),
            doc(
                "report",
                "Задача №1: насос отремонтирован.",
                "Задача №1: насос отремонтирован.",
                "Задача №3: покраска ограждения.",
            ),
        )
        self.assertEqual(
            codes(result), {"task_missing", "task_extra", "task_duplicate"}
        )
        self.assertEqual(
            next(
                f["sources"]
                for f in result["findings"]
                if f["code"] == "task_duplicate"
            ),
            ["report:1", "report:2"],
        )

    def test_similar_description_with_different_id(self):
        result = audit(
            doc("application", "Задача №5: установка стоек."),
            doc("report", "Задача №6: стойки смонтированы."),
        )
        self.assertEqual(codes(result), {"task_number"})

    def test_ambiguous_generic_report_does_not_confirm_multiple_tasks(self):
        result = audit(
            doc(
                "application",
                "Задача №1: проверка датчиков давления.",
                "Задача №2: проверка датчиков температуры.",
            ),
            doc("report", "Датчики проверены."),
        )
        self.assertTrue(result["findings"])
        self.assertTrue(all(f["type"] == "manual" for f in result["findings"]))
        self.assertFalse(any(c["verdict"] == "covered" for c in result["comparisons"]))

    def test_journal_requirement_needs_evidence(self):
        specification = doc(
            "specification",
            "К отчёту необходимо приложить выгрузку журнала событий.",
            "Приложить акт, счёт и фото.",
        )
        for text, expected in (
            ("Выполнена проверка. Трудозатраты: 5 ч.", "missing"),
            ("Выгрузка журнала событий не приложена.", "missing"),
            ("Выполнена настройка выгрузки журнала событий.", "missing"),
            ("Приложение 2. Выгрузка журнала событий.", "manual"),
            (
                (
                    "Приложение 2. Экспорт из журнала событий.\n"
                    "2026-07-14 08:31 | API | превышен порог"
                ),
                None,
            ),
        ):
            with self.subTest(text=text):
                result = audit(specification, doc("report", text))
                self.assertEqual(
                    codes(result), {"task_attachment"} if expected else set()
                )
                if expected:
                    self.assertEqual(result["findings"][0]["type"], expected)

    def test_pdf_wrap_keeps_task_boundaries_and_field_continuations(self):
        result = audit(
            doc(
                "application",
                "Заявка № ПК-147",
                "Просим подготовить площадку для съёмки.",
            ),
            doc(
                "specification",
                "Задача № 87. Установить прожекторы. Плановая трудоёмкость 4 ч.",
                "Задача № 88. Проверить подключение кабелей. "
                "Категория работ - наладка. Срок выполнения до 08.08.2026.",
            ),
            doc(
                "report",
                "Сведения о выполнении заявки №\nПК-147\n"
                "Задача № 87. Для съёмочной площадки установлены два\n"
                "прожектора. На каждый поставлен фильтр. Трудоёмкость 5 ч.\n"
                "Задача № 88. Категория работ -\nконтроль качества. "
                "Связь с пультом проверена. Дата\nвыполнения 10.08.2026.\n"
                "Общая стоимость 15000 руб.",
            ),
        )
        self.assertEqual(
            codes(result), {"task_hours", "task_category", "task_deadline"}
        )
        self.assertTrue(all(f["type"] == "conflict" for f in result["findings"]))
        self.assertTrue(all("report:1" in f["sources"] for f in result["findings"]))
        self.assertTrue(
            any(
                c["code"] == "application_ref" and c["verdict"] == "covered"
                for c in result["comparisons"]
            )
        )

    def test_narrative_intro_and_composite_result_do_not_create_extra_tasks(self):
        result = audit(
            doc(
                "application",
                "Ателье готовит отдел к открытию. Нужно установить изголовья и проверить крепёж.",
            ),
            doc(
                "specification",
                "Восстановить оснащение примерочной",
                "Задача № 100. Установить изголовья и проверить крепёж.",
            ),
            doc(
                "report",
                "Результаты работ по оснащению примерочной\n"
                "Задача № 100. Изголовья закрепили на стене,\n"
                "крепёж испытан нагрузкой. Испытание не вызвало люфта.\n"
                "На стене остались заводские отметки.",
            ),
        )
        self.assertFalse(result["findings"])

    def test_number_with_dash_separator_and_two_positions_on_same_line(self):
        result = audit(
            doc(
                "application",
                "Задача № 17 - проверить насос. Задача № 18 - настроить насос.",
            ),
            doc("report", "Задача № 17. Насос проверен. Задача № 18. Насос настроен."),
        )
        self.assertFalse(result["findings"])
        self.assertEqual(
            len([x for x in result["comparisons"] if x["code"] == "task_scope"]), 2
        )

    def test_explicit_reversal_in_continuation_has_scoped_evidence(self):
        plan = doc(
            "specification",
            "Задача № 33. До конца 7 февраля поставить шкаф и отправить инструкцию оператору.",
        )
        good = doc(
            "report",
            "Задача № 33. Шкаф поставлен. Инструкция отправлена.",
            "Покраска цоколя не выполнялась.",
        )
        bad = doc(
            "report",
            "Задача № 33. Шкаф поставлен. Инструкция распечатана.",
            "Инструкция оператору не отправлена.",
        )
        self.assertFalse(audit(plan, good)["findings"])
        result = audit(plan, bad)
        self.assertEqual(codes(result), {"task_scope"})
        finding = result["findings"][0]
        self.assertIn("7 февраля", finding["explanation"])
        self.assertIn("Инструкция оператору не отправлена", finding["explanation"])
        self.assertNotIn("распечатана", finding["explanation"])
        self.assertEqual(finding["sources"], ["specification:1", "report:2"])
        self.assertEqual(result["comparisons"][0]["evidence"], ["report:2"])

    def test_missing_attachment_cites_reviewed_report_pages(self):
        requirement = doc(
            "specification", "Приложить к отчёту график почасовых измерений давления."
        )
        report = doc("report", "Результаты измерений давления.", "Сводка и минимумы.")
        report.fragments[0].page = 1
        report.fragments[1].page = 3

        result = audit(requirement, report)
        (finding,) = result["findings"]
        self.assertEqual(finding["type"], "missing")
        self.assertIn("страницах 1, 3", finding["explanation"])
        self.assertEqual(
            finding["sources"], ["specification:1", "report:1", "report:2"]
        )
        self.assertEqual(result["comparisons"][0]["evidence"], ["report:1", "report:2"])

    def test_explicit_site_diagram_requirement_needs_the_diagram(self):
        requirement = doc(
            "specification",
            "Включить в пояснительную записку схему расположения "
            "датчиков на плане цеха.",
        )
        report = doc(
            "report",
            "Установлены четыре датчика. Высота 2,2 м, расстояние 6 м.",
            "Приложение 1. Схема расположения огнетушителей.",
        )
        report.fragments[0].page = 1
        report.fragments[1].page = 2
        result = audit(requirement, report)
        (finding,) = result["findings"]
        self.assertEqual(
            (finding["code"], finding["type"]), ("task_attachment", "missing")
        )
        self.assertIn("страницах 1, 2", finding["explanation"])
        self.assertEqual(
            finding["sources"], ["specification:1", "report:1", "report:2"]
        )

    def test_diagram_evidence_distinguishes_content_heading_and_denial(self):
        requirement = doc("specification", "Приложить схему подключения датчиков.")
        cases = (
            (
                (
                    "Рисунок 2. Схема подключения датчиков",
                    "Обозначения: Д1 - вход, Д2 - выход.",
                ),
                "covered",
            ),
            (("Схема подключения датчиков приложена.",), "manual"),
            (("Схема подключения датчиков в записку не включена.",), "missing"),
            (("При монтаже использовали схему подключения датчиков.",), "missing"),
            (
                ("Рисунок 2. Схема подключения датчиков", "Температура | минимум | 10"),
                "manual",
            ),
        )
        for paragraphs, verdict in cases:
            with self.subTest(paragraphs=paragraphs):
                result = audit(requirement, doc("report", *paragraphs))
                (comparison,) = result["comparisons"]
                self.assertEqual(comparison["verdict"], verdict)
                self.assertIn("report:1", comparison["evidence"])
                if verdict == "covered":
                    self.assertEqual(comparison["evidence"], ["report:1", "report:2"])

    def test_optional_diagrams_and_abstract_schemes_do_not_create_requirements(self):
        for text in (
            "Схему размещения шкафов к отчёту прикладывать не требуется.",
            "Схема расстановки стоек необязательна.",
            "При необходимости приложить схему разводки кабеля.",
            "В записку включить схему оплаты по этапам.",
            "Настроить датчики по утверждённой схеме и записать результаты.",
        ):
            with self.subTest(text=text):
                result = audit(
                    doc("specification", text), doc("report", "Сведения о работах.")
                )
                self.assertFalse(
                    any(c["code"] == "task_attachment" for c in result["comparisons"])
                )

    def test_visual_attachment_is_manual_when_image_content_is_unverified(self):
        for text in (
            "Отразить в отчёте схему размещения шкафов.",
            "В приложение включить график измерений давления.",
        ):
            for unreadable in (True, False):
                with self.subTest(text=text, unreadable=unreadable):
                    report = doc("report", "На складе установлены два шкафа.")
                    report.fragments[0].page = 1
                    report.raster_pages = {2}
                    report.unverified_raster_pages = {2} if unreadable else set()
                    result = audit(doc("specification", text), report)
                    (finding,) = result["findings"]
                    self.assertEqual(finding["type"], "manual")
                    self.assertIn("странице 1", finding["explanation"])
                    self.assertIn("изображений", finding["explanation"])
                    self.assertEqual(
                        finding["sources"], ["specification:1", "report:1"]
                    )

    def test_attachment_title_is_read_from_the_requirement(self):
        requirement = doc(
            "specification",
            "В состав итоговой записки включить «Формуляр проверки подъемника».",
        )
        for heading, expected in (
            ("Приложение 3. «Формуляр проверки подъемника»", "covered"),
            ("Приложение 3. «Формуляр проверки гидранта»", "missing"),
        ):
            with self.subTest(heading=heading):
                result = audit(
                    requirement,
                    doc(
                        "report", heading, "Номер | параметр | значение\n1 | высота | 8"
                    ),
                )
                (comparison,) = result["comparisons"]
                self.assertEqual(comparison["verdict"], expected)
                self.assertIn("формуляр проверки подъемника", comparison["explanation"])
        optional = audit(
            doc("specification", "Подготовить формуляр проверки подъемника."),
            doc("report", "Проверка подъемника завершена."),
        )
        self.assertNotIn("task_attachment", codes(optional))

    def test_inflected_objects_and_literal_installation(self):
        result = audit(
            doc("specification", "Задача № 12: проверить крепление чашек."),
            doc("report", "Задача № 12: проверено крепление чашки."),
        )
        self.assertFalse(result["findings"])
        self.assertTrue(any(c["verdict"] == "covered" for c in result["comparisons"]))
        result = audit(
            doc("specification", "Задача № 13: монтаж несущего профиля."),
            doc("report", "Задача № 13: демонтаж несущего профиля."),
        )
        self.assertEqual(codes(result), {"task_scope"})
        self.assertEqual(result["findings"][0]["type"], "conflict")

    def test_extra_work_cites_whole_scope_when_only_one_item_is_related(self):
        result = audit(
            doc(
                "specification",
                "Осмотреть трубы на первом этаже и сверить паспорт насоса.",
                "Проверить давление в системе отопления.",
            ),
            doc(
                "report",
                "Трубы на первом этаже осмотрены.",
                "Давление в системе отопления проверено.",
                "На втором этаже заменены трубы.",
            ),
        )
        (finding,) = result["findings"]
        self.assertEqual(finding["code"], "task_extra")
        self.assertEqual(
            finding["sources"], ["report:3", "specification:1", "specification:2"]
        )

    def test_direction_is_compared_for_the_same_destination(self):
        plan = doc(
            "specification",
            "Задача № 70. Разместить подсказки. "
            "Стрелка к кассе должна указывать налево, к аптеке - направо.",
        )
        for direction, expected in (("влево", set()), ("вправо", {"task_scope"})):
            with self.subTest(direction=direction):
                result = audit(
                    plan,
                    doc(
                        "report",
                        "Задача № 70. Таблички готовы. "
                        f"Стрелка ведёт {direction} к кассе, вправо к аптеке.",
                    ),
                )
                self.assertEqual(codes(result), expected)

    def test_transfer_deadline_belongs_to_transfer_and_not_printing(self):
        result = audit(
            doc(
                "specification",
                "Задача № 10. Сверстать плакат.",
                "Задача № 11. Напечатать плакат и передать его секретарю.",
                "Крайний срок передачи плаката - 03.04.2026.",
            ),
            doc(
                "report",
                "Задача № 10. Плакат свёрстан 01.04.2026.\n"
                "Задача № 11. Плакат напечатан. Тираж передан секретарю\n05.04.2026.",
            ),
        )
        self.assertEqual(codes(result), {"task_deadline"})
        self.assertIn("specification:3", result["findings"][0]["sources"])

    def test_explicit_deliverable_format_and_required_register_column(self):
        result = audit(
            doc(
                "specification",
                "Выполнять выгрузку билетов в формате TSV.",
                "Для каждой записи указать инвентарный номер, помещение и ответственное лицо.",
            ),
            doc(
                "report",
                "Команда выгрузки билетов добавлена. Она сохраняет файл в формате XLSX.\n"
                "Реестр\nЛампа, инвентарный номер Н-74, помещение 15.\n"
                "Микрофон, инвентарный номер Н-75, помещение 16.",
            ),
        )
        self.assertEqual(codes(result), {"task_scope", "task_attachment"})

    def test_required_fields_follow_labelled_rows_regardless_of_order(self):
        requirement = doc(
            "specification",
            "Для каждой записи указать температуру смеси, время выдержки и расход реагента.",
        )
        for last_field, expected in (
            ("", "missing"),
            ("; расход реагента: 12", "covered"),
        ):
            with self.subTest(expected=expected):
                result = audit(
                    requirement,
                    doc(
                        "report",
                        "Температура смеси: 82; Время выдержки: 4; Расход реагента: 11",
                        f"Время выдержки: 5; Температура смеси: 86{last_field}",
                    ),
                )
                (comparison,) = result["comparisons"]
                self.assertEqual(comparison["verdict"], expected)
                self.assertIn("расход реагента", comparison["explanation"])
                if expected == "missing":
                    (finding,) = result["findings"]
                    self.assertEqual(
                        finding["sources"], ["specification:1", "report:2"]
                    )
                    self.assertIn("поле", finding["explanation"])
                else:
                    self.assertFalse(result["findings"])

    def test_required_fields_follow_reordered_table_header(self):
        requirement = doc(
            "specification",
            "Обязательные поля каждой строки: код закупки, цена доставки, дата оплаты.",
        )
        for header, rows, expected in (
            ("Цена доставки | Код закупки", ("430 | X-42", "110 | X-43"), "missing"),
            (
                "Дата оплаты | Цена доставки | Код закупки",
                ("05.03.2026 | 430 | X-42", "06.03.2026 | 110 | X-43"),
                "covered",
            ),
        ):
            with self.subTest(expected=expected):
                result = audit(requirement, doc("report", header, *rows))
                (comparison,) = result["comparisons"]
                self.assertEqual(comparison["verdict"], expected)
                self.assertEqual(
                    comparison["evidence"], ["report:1", "report:2", "report:3"]
                )
                if expected == "missing":
                    (finding,) = result["findings"]
                    self.assertIn("дата оплаты", finding["explanation"])
                    self.assertIn("столбец", finding["explanation"])
                else:
                    self.assertFalse(result["findings"])

    def test_required_table_values_through_run_rules(self):
        requirement = doc(
            "specification", "Для каждой записи указать шифр партии, массу и сорт."
        )
        columns = ["Сорт", "Масса", "Шифр партии"]
        rows = [columns, ["А", "18", "D-4"], ["А", "19", "D-5"]]
        for wrapped in (False, True):
            for index, name in enumerate(("сорт", "массу", "шифр партии")):
                for value in ("", "0"):
                    with self.subTest(wrapped=wrapped, field=name, value=value):
                        last = ["Б", "20", "D-9"]
                        last[index] = value
                        contents = [" | ".join(row) for row in [*rows, last]]
                        if wrapped:
                            contents = [f"| {row} |" for row in contents]
                        result = run_rules(
                            {
                                "specification": requirement,
                                "report": doc("report", *contents),
                            }
                        )
                        (comparison,) = [
                            item
                            for item in result["comparisons"]
                            if item["code"] == "task_attachment"
                        ]
                        findings = [
                            item
                            for item in result["findings"]
                            if item["code"] == "task_attachment"
                        ]
                        if value:
                            self.assertEqual(comparison["verdict"], "covered")
                            self.assertFalse(findings)
                        else:
                            self.assertEqual(comparison["verdict"], "manual")
                            (finding,) = findings
                            self.assertIn(f"«{name}»", finding["explanation"])
                            self.assertEqual(
                                finding["sources"],
                                ["specification:1", "report:1", "report:4"],
                            )
                            self.assertEqual(
                                comparison["evidence"], ["report:1", "report:4"]
                            )

    def test_required_fields_do_not_treat_free_text_as_records(self):
        result = audit(
            doc(
                "specification",
                "Для каждой записи указать категорию отбора, расход и дату.",
            ),
            doc(
                "report",
                "Категория отбора: временная; расход рассчитан; дата обсуждалась.",
                "Категория отбора: итоговая; расход уточнялся; дату сообщат позже.",
            ),
        )
        self.assertFalse(result["findings"])

    def test_attachment_presence_does_not_cover_its_required_fields(self):
        result = audit(
            doc(
                "specification",
                "Приложить таблицу доставки.",
                "В каждой строке указать код отправления, время погрузки и маршрут.",
            ),
            doc(
                "report",
                "Таблица доставки.",
                "Код отправления | Время погрузки | Площадка",
                "W-21 | 07:40 | 3",
                "W-22 | 08:15 | 4",
            ),
        )
        self.assertEqual(
            [(c["source"], c["verdict"]) for c in result["comparisons"]],
            [("specification:1", "covered"), ("specification:2", "missing")],
        )
        self.assertIn("маршрут", result["findings"][0]["explanation"])

    def test_floor_comparison_supports_ordinals_above_five(self):
        result = audit(
            doc("specification", "Проверить клапан на восьмом этаже."),
            doc(
                "report",
                "Проверка клапана выполнена на 8-м этаже.",
                "Установлен шкаф на 42-м этаже.",
            ),
        )
        extras = [f for f in result["findings"] if f["code"] == "task_extra"]
        (finding,) = extras
        self.assertEqual(finding["sources"], ["report:2", "specification:1"])
        self.assertIn("зоны работ", finding["explanation"])
        for expected, reported in (
            ("на двадцать восьмом этаже", "на 28-м этаже"),
            ("с 8-го по 10-й этаж", "на 9-м этаже"),
        ):
            with self.subTest(expected=expected, reported=reported):
                result = audit(
                    doc("specification", f"Проверить клапан {expected}."),
                    doc(
                        "report",
                        f"Проверка клапана выполнена {reported}.",
                        f"Установлен шкаф {reported}.",
                    ),
                )
                self.assertNotIn("task_extra", codes(result))

    def test_numbered_lists_duplicate_even_after_wrap_within_one_pdf_fragment(self):
        result = audit(
            doc(
                "specification",
                "Задача № Д-17. Проверить насос и записать номер испытания.",
            ),
            doc(
                "report",
                "Задача № Д-17. Насос проверен, номер\n"
                "испытания К-56.\nЗадача № Д-17. Насос проверен, номер испытания К-56.",
            ),
        )
        self.assertEqual(codes(result), {"task_duplicate"})
        self.assertEqual(result["findings"][0]["sources"], ["report:1"])

    def test_normal_loading_of_existing_samples(self):
        root = Path(__file__).resolve().parents[1] / "examples"
        files = {
            "application": "Заявка.docx",
            "specification": "Техническое задание.docx",
            "budget": "Калькуляция.xlsx",
            "report": "Итоговый отчёт.pdf",
        }
        for variant in ("sample", "corrected"):
            with self.subTest(variant=variant):
                result = audit(
                    *(
                        load_document(role, name, (root / variant / name).read_bytes())
                        for role, name in files.items()
                    )
                )
                self.assertEqual(
                    codes(result), {"task_attachment"} if variant == "sample" else set()
                )
                journal = [
                    x for x in result["comparisons"] if x["code"] == "task_attachment"
                ]
                (comparison,) = journal
                self.assertEqual(
                    comparison["verdict"],
                    "missing" if variant == "sample" else "covered",
                )
                self.assertTrue(
                    any(ref.startswith("report:") for ref in comparison["evidence"])
                )


if __name__ == "__main__":
    unittest.main()
