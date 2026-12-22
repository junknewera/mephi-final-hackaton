import unittest
from itertools import permutations

from auditor.grid_roles import infer_roles, is_grand_total

ROLES = ("name", "quantity", "price", "amount")


class GridRolesTest(unittest.TestCase):
    def test_all_orders(self):
        for headings in (
            ["Наименование", "Количество", "Цена", "Сумма"],
            ["Вид работы", "Трудоёмкость (чел.-ч)", "Ставка, ₽/чел.-ч", "Стоимость"],
            ["Статья расходов", "Объём работ", "Расценка за ед.", "Всего, руб."],
            ["Описание услуги", "Число часов", "Стоимость одного часа", "Итого по строке"],
        ):
            for order in permutations(range(4)):
                labels = [headings[i] for i in order]
                with self.subTest(labels=labels):
                    actual = infer_roles(labels, name_col=order.index(0), amount_col=order.index(3))
                    self.assertEqual(actual, tuple(ROLES[i] for i in order))
                    self.assertEqual(labels, [headings[i] for i in order])

    def test_phrasing_and_units(self):
        for headings in (
            ["Товар", "Кол‑во, шт.", "Цена за 1 шт., р.", "Общая стоимость (руб.)"],
            ["Содержание работ", "Затраты времени, ч.", "Часовой тариф", "Сумма затрат"],
            ["Наименование позиции", "Единиц", "руб. / ед.", "Итого, ₽"],
            ["Вид услуг", "Время в часах", "Оплата за час (в рублях)", "К оплате"],
            ["Ресурс", "Объем, кг", "Цена за килограмм", "Стоимость по позиции"],
            ["Операция", "Нормо-часы", "Цена нормо-часа", "Стоимость всего"],
            ["Задача", "ЧАСЫ", "Почасовая\nставка, руб./ч", "Всего по позиции"],
            ["Услуга", "Количество часов (ч)", "Стоимость часа, руб.", "Сумма, руб."],
            ["Предмет закупки", "Количество единиц", "Цена за одну единицу", "Сумма по строке"],
            ["Позиция", "Объём, м³", "Тариф (руб./м³)", "Итоговая сумма"],
            ["Вид выполняемых работ", "Отработано часов", "Цена часа работы", "Итого"],
            ["Работа / услуга", "Трудоёмкость", "Стоимость в руб. за 1 ч.", "Всего"],
            ["Название товара", "Штук", "Единичная цена", "Стоимость товара"],
            ["Наименование работ (услуг)", "Объем услуг", "Тариф за единицу", "Сумма"],
            ["Описание", "Всего часов", "За час, руб.", "Итого"],
            ["Статья затрат", "Часы, ч.", "Сумма за час", "Всего по строке"],
            ["Работа", "Кол. часов", "Тариф в час", "Стоимость работ"],
            ["Работа", "Длительность, мин.", "Цена за минуту", "Итог"],
        ):
            with self.subTest(headings=headings):
                self.assertEqual(infer_roles(headings, name_col=0, amount_col=3), ROLES)

    def test_geometry_is_required_and_must_agree(self):
        headings = ["Работа", "Часы", "Цена", "Итого"]
        for name, amount in ((3, 0), (0, 2), (1, 3), (0, 0), (-4, 3), (0, -1), (0, 4)):
            with self.subTest(name=name, amount=amount):
                self.assertIsNone(infer_roles(headings, name_col=name, amount_col=amount))
        for labels in ([], headings[:-1], headings + ["Номер"]):
            self.assertIsNone(infer_roles(labels, name_col=0, amount_col=3))

    def test_neither_geometry_nor_elimination_excuses_a_bad_heading(self):
        for index, variants in enumerate(
            (
                ["", "№ п/п", "Сумма", "Работа со скидкой", "Ед. изм."],
                [
                    "",
                    "Цена",
                    "Объём скидки",
                    "Остаток, ч",
                    "Единица измерения",
                    "Кол-во, ₽",
                    "Единица",
                ],
                ["", "Часы", "Сумма", "Ставка НДС", "Цена до скидки", "Цена за 100 шт."],
                [
                    "",
                    "Часы",
                    "Цена",
                    "Стоимость часа",
                    "Всего за этап",
                    "Сумма аванса",
                    "Всего работ",
                ],
            )
        ):
            for label in variants:
                headings = ["Работа", "Часы", "Тариф", "Сумма"]
                headings[index] = label
                with self.subTest(headings=headings):
                    self.assertIsNone(infer_roles(headings, name_col=0, amount_col=3))

    def test_modifiers_are_significant(self):
        for index in range(4):
            for extra in ("%", " без НДС", " со скидкой", " + сбор", " (план)", " *"):
                headings = ["Услуга", "Объём", "Цена", "Всего"]
                headings[index] += extra
                with self.subTest(headings=headings):
                    self.assertIsNone(infer_roles(headings, name_col=0, amount_col=3))
        for extra in ("тыс. руб.", "USD", "руб./шт.", "руб. с НДС", "евро"):
            headings = ["Услуга", "Объём", "Цена", "Всего, " + extra]
            with self.subTest(headings=headings):
                self.assertIsNone(infer_roles(headings, name_col=0, amount_col=3))

    def test_incompatible_measures(self):
        for quantity, price in (
            ("Кол-во, шт.", "Часовая ставка"),
            ("Время", "Цена за штуку"),
            ("Часы", "Ставка за день"),
            ("Объем, м²", "руб./м³"),
            ("Количество, кг", "Цена за грамм"),
            ("Чел.-ч", "Цена за нормо-час"),
            ("Трудозатраты, шт.", "Цена"),
            ("Число часов, шт.", "Цена"),
            ("Количество", "Часовой тариф, руб./шт."),
            ("Количество", "Ставка за час, руб./кг"),
            ("Количество", "Цена за шт./ч"),
            ("Штуки", "Цена за 100 шт."),
            ("Количество", "Ставка в процентах"),
            ("Часы", "Стоимость в часах"),
            ("Часы", "Цена за 1,5 ч"),
            ("Часы, шт.", "Цена"),
            ("Часы", "За час"),
            ("Часы", "руб."),
            ("Количество", "Стоимость"),
            ("Количество", "Сумма, руб."),
            ("Количество", "Цена за час (₽/мин)"),
        ):
            with self.subTest(quantity=quantity, price=price):
                headings = ["Работа", quantity, price, "Сумма"]
                self.assertIsNone(infer_roles(headings, name_col=0, amount_col=3))


class GrandTotalTest(unittest.TestCase):
    def test_complete(self):
        for label in (
            "ИТОГО:",
            " Итог. ",
            "Всего к оплате, руб.",
            "К оплате",
            "Общая стоимость работ",
            "Итоговая сумма",
            "Итого по всей смете",
            "Общий итог",
            "Всего по всем позициям",
            "Итого\nпо договору (₽):",
            "Итого по таблице",
            "Сумма к оплате",
            "Общая стоимость всех услуг",
        ):
            with self.subTest(label=label):
                self.assertTrue(is_grand_total(label))

    def test_partial_or_adjusted(self):
        for label in (
            "",
            "Сумма",
            "Итого по разделу",
            "Промежуточный итог",
            "Подытог",
            "Всего по странице",
            "Итог по позиции",
            "Итого по смете за январь",
            "В том числе",
            "Не итого",
            "Итого без НДС",
            "Всего со скидкой",
            "Остаток к оплате",
            "Итого 10%",
            "Итого, тыс. руб.",
            "Итого: 500",
            "Всего к оплате*",
            "Всего часов",
            "Итого, $",
            "Итого по этапу работ",
            "Всего работ",
            "Всего услуг",
            "Общая стоимость части работ",
        ):
            with self.subTest(label=label):
                self.assertFalse(is_grand_total(label))
