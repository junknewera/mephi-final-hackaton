import unittest
from itertools import permutations
from unittest.mock import patch

from auditor.grid_roles import infer_roles, is_grand_total
from auditor.grid_semantics import corroborate

ROLES = ("name", "quantity", "price", "amount")


class LocalRolesTest(unittest.TestCase):
    @patch.dict("os.environ", {"AUDIT_GRID_ENCODER": ""})
    @patch("auditor.grid_semantics._load")
    def test_counted_noun_in_all_orders(self, load):
        for quantity, price in (
            ("Число сеансов", "₽/сеанс"),
            ("Смены", "Рублей за одну смену"),
            ("Кол-во проверок", "За проверку, руб."),
            ("Количество операций", "Тариф за операцию"),
            ("Занятия", "Стоимость одного занятия, руб."),
            ("Количество заявок", "Цена одной заявки"),
            ("Переходы", "Стоимость одного перехода, ₽"),
            ("Отправлений", "руб./отправление"),
            ("Деталей", "Цена за деталь"),
            ("Поставки", "руб. / поставка"),
        ):
            labels = ["Услуга", quantity, price, "Сумма"]
            self.assertIsNone(infer_roles(labels, name_col=0, amount_col=3))
            for order in permutations(range(4)):
                headings = [labels[i] for i in order]
                with self.subTest(headings=headings):
                    self.assertEqual(
                        corroborate(headings, order.index(0), order.index(3)),
                        tuple(ROLES[i] for i in order),
                    )
        load.assert_not_called()

    @patch.dict("os.environ", {"AUDIT_GRID_ENCODER": ""})
    def test_free_description_with_explicit_roles(self):
        for quantity, price in (
            ("Часы работы", "Почасовая ставка"),
            ("Объём материала, кг", "руб./кг"),
            ("Количество", "Цена, руб."),
            ("Число выездов", "Тариф за единицу"),
            ("Трудозатраты", "Оплата за час"),
            ("Число выездов", "Руб. за выезд"),
        ):
            labels = ["Вид обслуживания", price, "Итого, ₽", quantity]
            with self.subTest(labels=labels):
                self.assertIsNone(infer_roles(labels, name_col=0, amount_col=2))
                self.assertEqual(
                    corroborate(labels, 0, 2), ("name", "price", "amount", "quantity")
                )

    @patch.dict("os.environ", {"AUDIT_GRID_ENCODER": "missing"})
    @patch("auditor.grid_semantics._load", side_effect=FileNotFoundError)
    def test_absent_weights(self, load):
        with self.assertLogs("auditor.grid_semantics", level="WARNING"):
            result = corroborate(["Работа", "Смены", "₽ за смену", "Всего"], 0, 3)
        self.assertEqual(result, ROLES)
        load.assert_called_once()
        with self.assertLogs("auditor.grid_semantics", level="WARNING"):
            self.assertIsNone(
                corroborate(["Работа", "Смены", "За смену", "Всего"], 0, 3)
            )

    @patch("auditor.grid_semantics._prefers")
    def test_partial_evidence_requires_positive_vote(self, prefers):
        for quantity, price in (
            ("Тиражей", "За тираж"),
            ("Репетиций", "За репетицию"),
            ("Смены", "За смену"),
            ("Поверок", "За поверку"),
            ("Посещений", "За посещение"),
            ("Страниц", "За страницу"),
            ("Месяцев", "За месяц"),
            ("Недель", "За неделю"),
            ("Штук", "За штуку"),
            ("Количество", "За единицу"),
            ("Кол-во, ед.", "За ед."),
            ("Масса нетто, кг", "Цена за килограмм"),
            ("Вес, г", "руб./г"),
            ("Время проката", "Рублей в час"),
            ("Рабочее время, ч", "Ставка в час"),
            ("Затрачено времени, ч", "₽ в час"),
            ("Длительность записи, ч", "В час"),
            ("Учебных занятий", "За занятие"),
            ("Полных циклов", "За цикл"),
            ("Количество выездных проверок", "₽/проверку"),
            ("Оплачиваемые часы", "руб. в час"),
        ):
            labels = [price, "Предмет расчёта", "Всего", quantity]
            with self.subTest(labels=labels):
                self.assertIsNone(infer_roles(labels, name_col=1, amount_col=2))
                prefers.reset_mock()
                with patch.dict("os.environ", {"AUDIT_GRID_ENCODER": ""}):
                    self.assertIsNone(corroborate(labels, 1, 2))
                    prefers.assert_not_called()
                with patch.dict("os.environ", {"AUDIT_GRID_ENCODER": "test"}):
                    prefers.return_value = False
                    self.assertIsNone(corroborate(labels, 1, 2))
                    prefers.return_value = None
                    self.assertIsNone(corroborate(labels, 1, 2))
                    prefers.return_value = True
                    self.assertEqual(
                        corroborate(labels, 1, 2),
                        ("price", "name", "amount", "quantity"),
                    )
                    prefers.assert_called_with("test", quantity, price)

    @patch.dict("os.environ", {"AUDIT_GRID_ENCODER": "test"})
    @patch("auditor.grid_semantics._load")
    def test_loaded_encoder_failure_or_truncation_is_a_veto(self, load):
        labels = ["Работа", "Смены", "₽ за смену", "Всего"]
        embed = load.return_value.embed
        embed.return_value = ([], [True])
        self.assertIsNone(corroborate(labels, 0, 3))
        embed.side_effect = RuntimeError
        with self.assertLogs("auditor.grid_semantics", level="WARNING"):
            self.assertIsNone(corroborate(labels, 0, 3))

    @patch.dict("os.environ", {"AUDIT_GRID_ENCODER": "test"})
    @patch("auditor.grid_semantics._prefers", return_value=True)
    def test_ambiguous_or_incompatible_pair_never_reaches_ranker(self, prefers):
        for quantity, price in (
            ("Смены", "Сеансы"),
            ("Смены", "Тариф"),
            ("Смена", "₽ за смену"),
            ("Занятия", "руб. за занятия"),
            ("Смены", "За выезд"),
            ("Смена", "За смену"),
            ("Смены", "/смену"),
            ("Смены", "За две смены"),
            ("Смены", "За смену в час"),
            ("Смены", "За смену со скидкой"),
            ("Смены", "За 100 смен"),
            ("Штук", "За минуту"),
            ("Тиражей", "За тираж, кг"),
            ("Номер тиража", "За тираж"),
            ("Число выездов", "Цена за час, руб./ед."),
            ("Количество скидок", "Тариф за единицу"),
            ("Суммы", "₽ за сумму"),
            ("Тарифы", "руб. за тариф"),
            ("Число смен", "Отчёт за смену"),
            ("Количество смен", "Рубрика за смену"),
            ("Число смен", "₽/сеанс"),
            ("Число смен", "Тариф за час"),
            ("Число месяца", "Тариф за единицу"),
            ("Время смены", "Цена за смену"),
            ("Число смен в месяц", "₽ за смену"),
            ("Количество смен (ч)", "₽ за смену"),
            ("Часы работы", "₽/мин"),
            ("Чел.-ч", "Цена за нормо-час"),
            ("Трудозатраты, шт.", "Цена"),
            ("Количество", "Часовой тариф, руб./шт."),
            ("Число часов, шт.", "Ставка"),
            ("Количество", "Цена за шт./ч"),
            ("Длительность", "Цена за деталь"),
            ("Запас кг", "₽/кг"),
            ("Масса, кг", "Цена за грамм"),
            ("Вес партии, л", "руб./л"),
            ("Вес партии, ед.", "руб./кг"),
            ("Время проката, ч", "В рублях"),
            ("Часы", "В час, руб./мин"),
            ("Масса, тыс. кг", "Цена за кг"),
            ("Время проката, мин", "Рублей в час"),
            ("Продолжительность, шт.", "В час"),
            ("Рабочее время, ч", "Цена за штуку"),
            ("Трудозатраты проекта, мин", "₽/мин"),
            ("Учебных занятий", "За урок"),
            ("Учебных занятий, ч", "За занятие"),
            ("Код выездных проверок", "За проверку"),
            ("Количество, кг", "За единицу"),
            ("Число", "За 100 единиц"),
            ("Количество", "За единиц"),
            ("Показатель", "За единицу"),
            ("Количество", "В час"),
            ("Величина", "Цена"),
            ("Цена", "Ставка"),
            ("Сумма", "Цена"),
        ):
            with self.subTest(quantity=quantity, price=price):
                self.assertIsNone(
                    corroborate(["Описание работ", quantity, price, "Итого"], 0, 3)
                )
        prefers.assert_not_called()

    @patch.dict("os.environ", {"AUDIT_GRID_ENCODER": "test"})
    @patch("auditor.grid_semantics._prefers", return_value=True)
    def test_geometry_and_modifiers(self, prefers):
        labels = ["Способ доставки", "Число партий", "₽ за партию", "Стоимость"]
        for name, amount in ((0, 0), (1, 3), (2, 3), (-1, 3), (0, 4), (0, 1)):
            self.assertIsNone(corroborate(labels, name, amount))
        for headings in (labels[:3], labels + ["Число"]):
            self.assertIsNone(corroborate(headings, 0, 2))
        for index, variants in enumerate(
            (
                (
                    "",
                    "ID",
                    "Код товара",
                    "Шифр",
                    "№",
                    "Ед. изм.",
                    "Время работы",
                    "Количество партий",
                    "Партии",
                ),
                ("Номер партии", "Индекс партии", "Стоимость партий", "ID партии"),
                ("₽ за 100 партий", "Скидка за партию", "₽/партию с НДС", "USD/партию"),
                ("", "Сумма в тыс. руб.", "Итого за этап", "Ставка", "Число партий"),
            )
        ):
            for value in variants:
                headings = labels.copy()
                headings[index] = value
                with self.subTest(headings=headings):
                    self.assertIsNone(corroborate(headings, 0, 3))
        prefers.assert_not_called()

    @patch.dict("os.environ", {"AUDIT_GRID_ENCODER": ""})
    def test_duplicate_description(self):
        self.assertIsNone(corroborate(["Смены", "Смены", "₽/смена", "Всего"], 0, 3))
        with (
            patch.dict("os.environ", {"AUDIT_GRID_ENCODER": "test"}),
            patch("auditor.grid_semantics._prefers", return_value=True),
        ):
            labels = ["Пробных циклов", "Полных циклов", "За цикл", "Всего"]
            self.assertIsNone(corroborate(labels, 0, 3))


class RowAmountTest(unittest.TestCase):
    def test_accrual_in_any_column(self):
        for amount in (
            "Начислено",
            "НАЧИСЛЕНО\nпо строке (руб.)",
            "Начисления по позиции, ₽",
            "Начисление, в рублях",
            "Начисленная сумма",
            "Сумма начисления по операции",
            "Итоговая сумма начислений, руб.",
            "К начислению",
            "Сумма к начислению по строке",
            "Всего начислено, руб.",
            "Начислено всего",
            "Итого к начислению",
            "Сумма операции, RUB",
            "Стоимость оказанных услуг",
            "Общая стоимость выполненных работ, руб.",
        ):
            self.assertFalse(is_grand_total(amount), amount)
            labels = ["Услуга", "Длительность, ч", "Ставка в час", amount]
            for order in permutations(range(4)):
                with self.subTest(amount=amount, order=order):
                    self.assertEqual(
                        infer_roles(
                            [labels[i] for i in order],
                            name_col=order.index(0),
                            amount_col=order.index(3),
                        ),
                        tuple(ROLES[i] for i in order),
                    )

    @patch.dict("os.environ", {"AUDIT_GRID_ENCODER": ""})
    def test_local_pair_uses_same_amount_rule(self):
        labels = ["Предмет расчёта", "Смены", "₽/смена", "Начислено по позиции"]
        self.assertEqual(corroborate(labels, 0, 3), ROLES)

    @patch.dict("os.environ", {"AUDIT_GRID_ENCODER": "test"})
    @patch("auditor.grid_semantics._prefers", return_value=True)
    def test_reject_other_payments_rates_and_partial_amounts(self, prefers):
        for amount in (
            "Оплата",
            "Сумма оплаты",
            "Оплачено по строке",
            "К выплате",
            "Ставка начисления",
            "Начислено за час",
            "Начисление на единицу",
            "Начислено, руб./шт.",
            "Начислено в часах",
            "Начислено, тыс. руб.",
            "Сумма начислений в евро",
            "Начислено, USD",
            "Начислено, %",
            "План начислений",
            "Начислено (факт)",
            "Начислено, план/факт",
            "Начислено НДС",
            "Сумма начисленного налога",
            "Начислено без НДС",
            "Сумма начислений со скидкой",
            "Лимит начислений",
            "Начислено авансом",
            "Начислено за этап",
            "Начислено по разделу",
            "Промежуточный итог",
            "Итого начислено по странице",
            "Начислено по договору",
            "Начислено с начала года",
        ):
            with self.subTest(amount=amount):
                labels = ["Материал", "Масса, кг", "Цена за кг", amount]
                self.assertIsNone(corroborate(labels, 0, 3))
                labels[1] = "Количество, кг"
                self.assertIsNone(infer_roles(labels, name_col=0, amount_col=3))
        prefers.assert_not_called()
