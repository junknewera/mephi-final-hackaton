import unittest

from auditor.documents import Document, Fragment
from auditor.rules_conditions import condition_conflict
from auditor.rules_tasks_extract import read_works


def work(role, text, number="К-74"):
    head = f"Задача № {number}" if number else "Задача"
    parts = [
        Fragment(f"{role}-{i}", str(i), line)
        for i, line in enumerate(f"{head}: {text}".splitlines())
    ]
    (item,) = read_works(Document(role, role, parts)).works
    return item


def compare(plan, fact, **options):
    return condition_conflict(
        work("specification", plan), work("report", fact, **options)
    )


class BoundConditions(unittest.TestCase):
    def assertConflict(self, plan, fact, index=0):
        conflict = compare(plan, fact)
        if conflict is None:
            self.fail(f"Пропущено противоречие между «{plan}» и «{fact}»")
        message, refs = conflict
        self.assertEqual(refs, ["specification-0", f"report-{index}"])
        self.assertIn(plan.split(". ")[-1].rstrip("."), message)
        self.assertIn(fact.splitlines()[index].rstrip("."), message)

    def test_move_negation_change_result_and_field(self):
        for target, field in (
            ("сводку рейсов", "личные телефоны"),
            ("печатную карточку", "координаты маяка"),
            ("архив R-34", "источники поправок"),
        ):
            with self.subTest(target=target):
                ban = f"В {target} не включать {field}."
                added = f"{field.capitalize()} включены в {target}."
                omitted = f"В {target} не включены {field}."
                self.assertConflict(ban, added)
                self.assertConflict(f"Включить {field} в {target}.", omitted)
                self.assertIsNone(compare(ban, omitted))
                self.assertIsNone(compare(ban, added.replace(target, "иную сводку")))

    def test_details_use_their_own_evidence(self):
        plan = "Создать карту пещер. В карту не включать резервные пути."
        fact = "Создана карта пещер.\nВ карту включены резервные пути."
        self.assertConflict(plan, fact, 1)
        self.assertIsNone(compare(plan, fact.replace("пещер", "убежищ")))
        self.assertIsNone(compare(plan, fact + "\nВ карту не включены резервные пути."))

    def test_table_object_and_content_must_both_match(self):
        def row(role, place, text):
            lines = [
                "Номер задачи | Объект | Описание работы",
                f"Т-8 | {place} | {text}",
            ]
            parts = [Fragment(f"{role}-{i}", str(i), s) for i, s in enumerate(lines)]
            (item,) = read_works(Document(role, role, parts)).works
            return item

        plan = row("specification", "Сектор Ю", "В сводку не включать остатки.")
        fact = row("report", "Сектор Ю", "В сводку включены остатки.")
        other = row("report", "Сектор Я", "В сводку включены остатки.")
        conflict = condition_conflict(plan, fact)
        if conflict is None:
            self.fail("Пропущено противоречие для одного объекта таблицы")
        self.assertEqual(conflict[1], ["specification-1", "report-1"])
        self.assertIsNone(condition_conflict(plan, other))

    def test_destination_has_to_be_delimited_on_at_least_one_side(self):
        plan = "Не включать в памятку телефоны диспетчеров."
        self.assertConflict(plan, "Телефоны диспетчеров включены в памятку.")
        self.assertConflict(
            "В памятку не включать телефоны диспетчеров.",
            "Памятка содержит телефоны диспетчеров.",
        )
        self.assertIsNone(compare(plan, "Включены в памятку телефоны диспетчеров."))
        self.assertIsNone(compare(plan, "Телефоны включены в памятку диспетчеров."))

    def test_format_does_not_decide_content(self):
        for fmt in ("XML", "TSV"):
            with self.subTest(fmt=fmt):
                plan = f"Выгрузить каталог в формате {fmt} без внутренних кодов."
                fact = f"Выгружен каталог в формате {fmt} с внутренними кодами."
                self.assertConflict(plan, fact)
                self.assertIsNone(compare(plan, fact.replace("каталог", "справочник")))
                self.assertIsNone(
                    compare(plan, fact.replace("внутренними", "внешними"))
                )
                self.assertIsNone(compare(plan, "Выгружен каталог в формате CSV."))
                for modifier in (f"в {fmt}", f"в формате {fmt}"):
                    self.assertIsNone(
                        compare(
                            f"Не выводить измерения {modifier}.",
                            f"Измерения выведены {modifier}.",
                        )
                    )

    def test_channel_is_part_of_the_condition(self):
        plan = "На экран не выводить метки зон."
        self.assertConflict(plan, "На экран выведены метки зон.")
        for fact in (
            "На печать выведены метки зон.",
            "В распечатку включены метки зон.",
            "Выведены метки зон.",
            "На экран выведены метки зон ожидания.",
        ):
            with self.subTest(fact=fact):
                self.assertIsNone(compare(plan, fact))

    def test_requirements_and_observations_have_different_roles(self):
        plan = "Ведомость не должна содержать координаты."
        self.assertConflict(plan, "В ведомость включены координаты.")
        self.assertIsNone(compare(plan, "Ведомость должна содержать координаты."))
        plan = "На табло показывать только события третьей группы."
        self.assertConflict(plan, "На табло отображаются события второй группы.")
        self.assertIsNone(
            compare(plan, "На табло могут отображаться события второй группы.")
        )

    def test_feature_belongs_to_a_result_or_a_selection(self):
        self.assertConflict(
            "Сформировать реестр без серийных номеров.",
            "В реестр включены серийные номера.",
        )
        self.assertConflict(
            "В протокол не включать адреса.",
            "Протокол содержит адреса.",
        )
        self.assertConflict(
            "Отображать только заказы с печатями.",
            "Отображены заказы без печатей.",
        )
        plan = "В сводку не включать рейсы без пересадок."
        self.assertConflict(plan, "В сводку включены рейсы без пересадок.")
        self.assertIsNone(compare(plan, "В сводку включены рейсы с пересадками."))
        self.assertIsNone(
            compare("Вывести заявки с визами.", "Выведены заявки без виз.")
        )
        self.assertConflict(
            "Вывести только заявки без виз.", "Выведены заявки с визами."
        )

    def test_change_case_without_losing_the_object(self):
        self.assertConflict(
            "В список не включать дату открытия.",
            "В список включена дата открытия.",
        )
        self.assertConflict(
            "Сформировать карточку без часовых поясов.",
            "Карточка сформирована с часовыми поясами.",
        )
        self.assertIsNone(
            compare(
                "В список не включать дату открытия.",
                "В список включена дата закрытия.",
            )
        )
        self.assertIsNone(
            compare(
                "Создать список без меток.", "Список создан с метками без подписей."
            )
        )

    def test_exclusive_filter_is_bound_to_the_same_selection(self):
        for rows, criterion, different, same in (
            ("заявки", "пятой очереди", "седьмой очереди", "5-й очереди"),
            ("сигналы", "14-го уровня", "9-го уровня", "четырнадцатого уровня"),
            ("сеансы", "группы 154", "группы 87", "группы 154"),
            ("резервы", "с рангом 26", "с рангом 18", "с рангом 26"),
        ):
            with self.subTest(rows=rows):
                plan = f"Выводить только {rows} {criterion}."
                fact = f"Выведены {rows} {different}."
                self.assertConflict(plan, fact)
                self.assertIsNone(compare(plan, f"Выведены {rows} {same}."))
                self.assertIsNone(compare(plan.replace("только ", ""), fact))
                self.assertIsNone(compare(plan, fact.replace(rows, "пакеты")))

    def test_bounds_and_quantities_are_not_selectors(self):
        for phrase in (
            "заявки до третьей очереди",
            "ставки выше 15",
            "15 карточек",
            "элементы из групп 15-20",
            "маршруты после 15-го рейса",
            "показы с 15-го мая",
            "отклики старше 15",
            "баллы с уровня 15",
            "рейсы с третьей остановки",
        ):
            other = phrase.replace("третьей", "четвертой").replace("15", "17")
            with self.subTest(phrase=phrase):
                self.assertIsNone(
                    compare(f"Вывести только {phrase}.", f"Выведены {other}.")
                )

    def test_no_inference_from_another_number_or_an_option(self):
        plan = "Отобрать только заявки второй очереди."
        self.assertConflict(plan, "Отобраны заявки 11-й очереди.")
        for fact in (
            "Отобраны заявки второй очереди на 3 дня.",
            "Отобраны заявки третьей очереди или второй очереди.",
            "Отобраны заявки третьей очереди и второй очереди.",
            "Отобраны заявки третьей группы.",
            "Отобраны заявки со второй по пятую очередь.",
            "Не отобраны заявки четвертой очереди.",
            "Возможно, отобраны заявки третьей очереди.",
            "Отобрать только заявки третьей очереди.",
            "Отобраны заявки.",
        ):
            with self.subTest(fact=fact):
                self.assertIsNone(compare(plan, fact))

    def test_ambiguous_evidence_is_not_a_proof(self):
        plan = "В реестр не включать номера кабинетов."
        fact = "В реестр включены номера кабинетов."
        for other in ("К-75", None):
            self.assertIsNone(compare(plan, fact, number=other))
        for ambiguous, claim in (
            ("В него не включать адреса.", "В него включены адреса."),
            ("В список не включать их.", "В список включили их."),
            ("Вывести только для второй группы.", "Выведено для третьей группы."),
        ):
            with self.subTest(ambiguous=ambiguous):
                self.assertIsNone(compare(ambiguous, claim))
        for uncertain in (
            "В реестр включены номера кабинетов и зданий.",
            "В реестр включены номера кабинетов по запросу.",
            "В реестр включены номера кабинетов?",
            "В реестр могут быть включены номера кабинетов.",
            "В реестр будут включены номера кабинетов.",
            "В реестр включены номера кабинетов. В реестр включены номера этажей.",
            "В реестр включены номера кабинетов.\nЗадача не выполнена.",
            "В реестр включены номера кабелей.",
            "Реестр подготовлен.",
        ):
            with self.subTest(uncertain=uncertain):
                self.assertIsNone(compare(plan, uncertain))
