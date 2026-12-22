import unittest
from dataclasses import replace

from auditor.qwen_checklist import numeric_conflict
from auditor.qwen_claims import COUNT, UNIT, Measure, measures, numeric_text, parse
from auditor.qwen_quantities import VALUE, quantity_stem, unit_scale
from auditor.qwen_support import quantity_check, support_issue
from auditor.qwen_tables import table_dispute


def check(source, report, *supplements):
    need = parse(source, False)
    fact = parse(report, True)
    return quantity_check(need, fact, [fact, *(parse(s, True) for s in supplements)])


class QuantityTests(unittest.TestCase):
    def test_matching_measurements_of_separate_objects_are_not_a_total(self):
        for pattern, unit in (
            ("Козырёк шириной {}", "м"),
            ("Масса отливки {}", "кг"),
            ("Щит площадью {}", "м²"),
            ("Контейнер объёмом {}", "л"),
            ("Файл размером {}", "МБ"),
            ("Вместимость {} воды", "л"),
            ("Диаметром {} круг", "см"),
        ):
            with self.subTest(pattern=pattern):
                whole, first, second = [pattern.format(f"{x} {unit}") for x in (23, 9, 14)]
                (required,) = measures(whole)
                (a,) = measures(first)
                (b,) = measures(second)
                self.assertTrue(required.same_slot(a))
                self.assertFalse(required.accepts(b))
                self.assertTrue(required.accepts(next(measures(whole))))
                for parts in ((a, b), (b, a)):
                    self.assertIsNone(required.accepts_parts(parts, additive=True))
                self.assertEqual(len(list(measures(first + " + " + second))), 2)

    def test_additional_shipments_do_not_make_individual_dimensions_additive(self):
        for source, first, extra, expected in (
            ("Установить козырёк шириной 11 м", "Установлен козырёк шириной 7 м",
             "Дополнительно установлен козырёк шириной 400 см", None),
            ("Доставить 11 м пергамента", "Доставлено 7 м пергамента",
             "Дополнительно доставлено 400 см пергамента", True),
            ("Отгрузить 13 кг смолы", "Отгрузили 7 кг смолы",
             "Дополнительно отгрузили 5900 г смолы", False),
            ("Передать 16 рам", "Передано 12 рам", "Ещё переданы четыре рамы", True),
            ("Выдать 8 л лака", "Выдано 3 л лака", "Выдано дополнительно 5000 мл лака", True),
            ("Потребуется 8 м ткани", "Выдано в сумме 5 м ткани", "Добавлено 3 м ткани", True),
        ):
            with self.subTest(source=source):
                (need,) = parse(source, False).values
                parts = [parse(text, True).values[0] for text in (first, extra)]
                self.assertIs(need.accepts_parts(parts, additive=True), expected)
                self.assertIs(need.accepts_parts(reversed(parts), additive=True), expected)
                self.assertIsNone(need.accepts_parts(parts, additive=False))

    def test_single_measurement_can_be_rephrased_without_permission_to_add(self):
        self.assertEqual(check("Полка глубиной 28 см", "Глубина полки 280 мм"), "")
        self.assertEqual(check("Полка глубиной 28 см", "Глубина полки 27 см"), "quantity")
        (need,) = measures("Получить 17 л воды")
        (supply,) = measures("Получено 9 л воды")
        (size,) = measures("Сосуд вместимостью 8 л воды")
        self.assertIsNone(need.accepts_parts([supply, size], additive=True))
        self.assertIsNone(need.accepts_parts([size, supply], additive=True))
        self.assertIs(need.accepts_parts([supply, next(measures("8 л воды"))], additive=True), True)

    def test_explicit_combined_measure_is_checked_across_parts(self):
        for caption, first, last in (
            ("Суммарная масса отгрузки 16 кг", "Масса отгрузки 12 кг", "Масса отгрузки 4 кг"),
            ("Суммарная длина отрезков 16 м", "Длина отрезков 12 м", "Длина отрезков 4 м"),
        ):
            with self.subTest(caption=caption):
                (need,) = measures(caption)
                (a,) = measures(first)
                (b,) = measures(last)
                self.assertIs(need.accepts_parts([b, a], additive=True), True)
                self.assertIs(need.accepts_parts([a, replace(b, value="1")], additive=True), False)
                self.assertIsNone(need.accepts_parts([a, b], additive=False))
                self.assertIsNone(replace(a, value=need.value).accepts_parts([a, b], additive=True))

    def test_adjectives_preserve_a_real_cardinal_and_never_supply_one(self):
        for adjective in ("трёхсекционная", "3-секционная", "3секционная"):
            with self.subTest(adjective=adjective):
                self.assertFalse(list(measures(f"Передана {adjective} рама")))
                self.assertFalse(list(measures(f"Передана {adjective} стойка")))
        for adjective in ("трёхсекционные", "3-секционные", "3секционные"):
            with self.subTest(adjective=adjective):
                (count,) = measures(f"Переданы две {adjective} рамы")
                self.assertEqual((count.value, count.qualifiers), ("2", (adjective.replace("ё", "е"),)))
        self.assertEqual(check("Передать три рамы", "Переданы 3 рамы"), "")

    def test_quantity_stem_is_shared_by_the_object_and_count(self):
        for item, inflected, other in (
            ("Рама", "рамы", "рамка"),
            ("Дуга", "дуги", "дуэт"),
            ("Катушка", "катушки", "катер"),
            ("Балка", "балки", "баллон"),
            ("Фотография", "фотографии", "фотограф"),
        ):
            with self.subTest(item=item):
                (required,) = measures(f"Поставить 3 {inflected}")
                self.assertEqual(quantity_stem(item), required.target)
                self.assertEqual(quantity_stem(inflected), required.target)
                self.assertNotEqual(quantity_stem(other), required.target)
                self.assertNotEqual(check(f"Поставить 3 {inflected}", f"Поставлена трёхсекционная {item}"), "")

    def test_adjacent_nouns_and_units_remain_quantities(self):
        for joined, spaced in (
            ("17изделий", "17 изделий"),
            ("12квадратных метров ткани", "12 квадратных метров ткани"),
            ("9секунд", "9 секунд"),
        ):
            with self.subTest(joined=joined):
                (value,) = measures(joined)
                self.assertEqual(value, next(measures(spaced)))
        first, second = measures("Температура воды +7 °С температура пара +108 °С")
        self.assertNotEqual(first.subject, second.subject)
        self.assertEqual(second.subject, next(measures("Температура пара +108 °С")).subject)

    def test_numeric_modifier_is_not_a_second_delivery_count(self):
        for modifier in ("шестилопастная", "6-лопастная", "6‑лопастная"):
            with self.subTest(modifier=modifier):
                report = f"Получена {modifier} крыльчатка"
                self.assertEqual(list(measures(report)), [])
                self.assertNotEqual(check("Получить 6 крыльчаток", report), "")
        for modifier in ("шестилопастных", "6-лопастных", "120-лопастных"):
            with self.subTest(modifier=modifier):
                (count,) = measures(f"Поступило 18 {modifier} крыльчаток")
                (need,) = measures("Получить 18 крыльчаток")
                self.assertTrue(need.accepts(count))
                self.assertEqual(count.qualifiers, (modifier,))
                self.assertFalse(replace(need, value="6").accepts(count))

    def test_inflected_noun_keeps_conflicting_counts_on_the_same_item(self):
        for many, few in (("палаток", "палатки"), ("балок", "балки"), ("фотографий", "фотографии")):
            with self.subTest(many=many):
                source = f"Передать 9 {many}"
                report = f"Передано 9 {many}"
                need = parse(source, False)
                (required,) = need.values
                update = parse(f"Уточнение: переданы 4 {few}", True)
                others = parse("Переданы 4 кассеты", True)
                candidates = [parse(report, True), others, update]
                matching = [v for fact in candidates for v in fact.values if required.same_slot(v)]
                self.assertEqual([required.accepts(v) for v in matching], [True, False])
                self.assertTrue(numeric_conflict(need, [update]))
                self.assertFalse(required.same_slot(others.values[0]))
        (images,) = measures("Получено 9 фотографий")
        (people,) = measures("Приглашено 9 фотографов")
        self.assertFalse(images.same_slot(people))

    def test_verified_parts_require_the_correct_total_and_preserve_units(self):
        for requirement, first, rest, short in (
            ("17 коробок", "14 коробок", "три коробки", "две коробки"),
            ("Не менее 6 кг марли", "3500 г марли", "2,5 кг марли", "2,499 кг марли"),
            ("5 м троса", "75 см троса", "4,25 м троса", "410 см троса"),
        ):
            with self.subTest(requirement=requirement):
                (total,) = measures(requirement)
                (a,) = measures(first)
                (b,) = measures(rest)
                (c,) = measures(short)
                self.assertFalse(total.accepts(a))
                self.assertFalse(total.accepts(b))
                self.assertIsNone(total.accepts_parts([a, b], additive=False))
                self.assertIs(total.accepts_parts([a, b], additive=True), True)
                self.assertIs(total.accepts_parts([b, a], additive=True), True)
                self.assertIs(total.accepts_parts([c, a], additive=True), False)
                self.assertIs(total.accepts_parts([a, b, c], additive=True), total.operator == "≥")

    def test_aggregation_requires_one_unambiguous_quantity_in_the_same_context(self):
        for requirement, first, other in (
            ("13 барабанов", "8 барабанов", "5 рулонов"),
            ("13 новых барабанов", "8 новых барабанов", "5 старых барабанов"),
            ("10 м сети", "6 м сети", "4 м ткани"),
            ("10 м сети", "6 м сети", "4 кг сети"),
            ("10 м сети", "6 м сети", "не менее 4 м сети"),
            ("10 м сети", "6 м сети", "4 м"),
            ("10 м сети для лодки", "6 м сети для лодки", "4 м сети для причала"),
            ("13 баков для кухни", "8 баков для кухни", "5 баков для котельной"),
            ("10 м сети на складе №51", "6 м сети на складе №51", "4 м сети на складе №62"),
            ("Температура воды 35°C", "Температура воды 15°C", "Температура воды 20°C"),
            ("Время входа 18:25", "Время входа 13:15", "Время входа 05:10"),
            ("3 пакета по 20 г", "3 пакета по 14 г", "3 пакета по 6 г"),
        ):
            with self.subTest(requirement=requirement, other=other):
                total, a, b = (
                    [v for v in measures(s) if not v.role.startswith("id:")][-1]
                    for s in (requirement, first, other)
                )
                self.assertIsNone(total.accepts_parts([a, b], additive=True))

    def test_measurement_abbreviation_at_the_first_boundary(self):
        for label, interval, inside, outside in (
            ("Ширина паза", "24мм–36", "3 см", "37 мм"),
            ("Давление", "42кПа-57", "42000 Па", "41000 Па"),
            ("Период", "8мин-16", "960 с", "17 мин"),
            ("Ток", "23А-49", "26 А", "50 А"),
            ("Задержка", "от19мин до26мин", "20 мин", "27 мин"),
            ("Выдержка", "от45сдо2мин", "1 мин", "121 с"),
            ("Продолжительность", "36мин.–52мин.", "40 мин", "35 мин"),
            ("Длина", "от8см по12см", "100 мм", "7 см"),
            ("Ток катушки", "21А-28", "23 А", "29 А"),
        ):
            with self.subTest(interval=interval):
                source = f"{label} {interval}"
                self.assertEqual(check(source, f"{label} {inside}"), "")
                self.assertEqual(check(source, f"{label} {outside}"), "quantity")
                self.assertTrue(numeric_conflict(parse(source, False), [parse(f"{label} {outside}", True)]))
        self.assertEqual(check("Ток катушки 21А-28", "Ток насоса 23 А"), "binding")

    def test_signature_and_following_measurement_stay_separate(self):
        for label in ("Привод", "Привод серии"):
            code, power = measures(f"{label} 62В-618 280 Вт")
            self.assertEqual((code.value, power.target, power.value), ("62В-618", "power", "280"))
        source = "Обеспечить ток катушки 21А-28"
        self.assertEqual(check(source, "Ток катушки 24 А"), "")
        self.assertEqual(check(source, "Ток катушки 29 А"), "quantity")
        self.assertNotEqual(check(source, "Ток катушки 22А-27"), "")
        self.assertFalse(numeric_conflict(parse(source, False), [parse("Ток насоса 29 А", True)]))

    def test_explicit_addition_keeps_each_object_and_unit(self):
        for requirement, parts, short in (
            ("16 мешков", "12 мешков + 4 мешка", "11 мешков + 4 мешка"),
            ("9 кг льна", "6,4 кг льна + 2600 г льна", "2500 г льна + 6,4 кг льна"),
        ):
            with self.subTest(requirement=requirement):
                self.assertEqual(check(requirement, parts), "")
                self.assertEqual(check(requirement, short), "quantity")
        for text in (
            "12 мешков и 4 мешка", "12 мешков + 4 корзины", "12 мешков. Выдано ещё 4 мешка",
            "500 г льна + 2 кг хлопка", "25°C + 5°C", "3 м троса + 4 кг троса",
            "2 бака в порт + 3 бака на склад", "5 м каната для шлюпки + 4 м каната для баржи",
        ):
            with self.subTest(text=text):
                self.assertEqual(len(list(measures(text))), 2)

    def test_local_measurement_owners_and_scopes_stop_at_sentence_boundaries(self):
        first = "Высота ограды 7 м"
        second = "Толщина борта 8 см"
        for left, right in ((first, second), ("Масса рамы №36 25 кг", "Масса рамы №85 19 кг")):
            with self.subTest(left=left):
                self.assertEqual(list(measures(f"{left}. {right}")), [*measures(left), *measures(right)])
                self.assertEqual(list(measures(f"{left}. {right.lower()}")), [*measures(left), *measures(right)])
        source = "Смонтировать опору высотой 7 м"
        self.assertEqual(check(source, "Опора смонтирована", "Высота ограды 7 м"), "binding")
        self.assertEqual(check(source, "Опора смонтирована", "Высота опоры 700 см"), "")
        self.assertEqual(check(source, "Высота опоры 6 м", "Высота ограды 7 м"), "quantity")
        self.assertEqual(check("Выдать 12 шт. шайб по 8 г", "Выдано 12 шайб по 8 г"), "")

    def test_modal_upper_bound_keeps_the_owner_and_includes_equality(self):
        source = "Масса упаковки не должна превышать 1,45 кг"
        for grams, issue in ((1200, ""), (1450, ""), (1451, "quantity")):
            with self.subTest(grams=grams):
                self.assertEqual(check(source, f"Масса упаковки {grams} г"), issue)
        self.assertEqual(check(source, "Масса груза 1300 г"), "binding")

    def test_sign_with_spacing_in_either_document(self):
        for negative, equivalent, positive in (
            ("− 6,25 В", "-6250 мВ", "+ 6,25 В"),
            ("−\u202f17 °С", "−17°C", "17 °С"),
            ("−  три кПа", "-3000 Па", "+3 кПа"),
            ("- 42 мА", "−0,042 А", "42 мА"),
        ):
            with self.subTest(negative=negative):
                self.assertEqual(check(negative, equivalent), "")
                self.assertEqual(check(equivalent, negative), "")
                self.assertEqual(check(negative, positive), "quantity")
                self.assertEqual(check(positive, negative), "quantity")

    def test_dashes_separate_labels_and_signed_range_endpoints(self):
        for label in ("Масса — 7 кг", "Масса –7 кг", "Масса - 7 кг"):
            with self.subTest(label=label):
                self.assertEqual(check(label, "Масса 7000 г"), "")
                self.assertEqual(check(label, "Масса − 7 кг"), "quantity")
        for interval in ("− 18 – − 12 °C", "от - 18 до - 12 °С", "-18--12°C"):
            with self.subTest(interval=interval):
                self.assertEqual(check(interval, "− 14 °C"), "")
                self.assertEqual(check(interval, "14 °C"), "quantity")
        self.assertEqual(check("не выше − 4°С", "-5°C"), "")
        self.assertEqual(check("не выше − 4°С", "0°C"), "quantity")
        self.assertEqual(check("от − 0,7 до + 0,2 В", "-650 мВ"), "")
        self.assertEqual(check("от − 0,7 до + 0,2 В", "210 мВ"), "quantity")

    def test_symmetric_tolerance_keeps_sign_and_scale(self):
        for required, within, outside in (
            ("− 36 ± 4 °C", "-40–-32 °С", "+36 °C"),
            ("± 31 мВ", "− 0,031 В", "-32 мВ"),
            ("+ 4 В ± 25 мВ", "3,98 В", "3,97 В"),
            ("18 +/- 0,5 кг", "18,4 кг", "19 кг"),
            ("± 2 %", "0 %", "± 3 %"),
        ):
            with self.subTest(required=required):
                self.assertEqual(check(required, within), "")
                self.assertEqual(check(required, outside), "quantity")
        self.assertEqual(check("15 ± − 2 мм", "15 мм"), "binding")

    def test_calendar_and_clock_share_a_single_limit(self):
        for required, within, outside in (
            ("До 16:40 16 мая 2035", "16.05.2035 в 16:39", "16.05.2035 в 16:41"),
            ("Не позже 07.11.2033 08:00", "6 ноября 2033 года в 23:52", "08.11.2033 07:10"),
            ("После 2030-06-11 13:25", "12.06.2030 00:01", "11.06.2030 13:25"),
            ("До 14.02.2034", "14.02.2034 в 23:59", "15.02.2034 в 00:00"),
            ("После 12.01.2036", "13.01.2036 в 00:00", "12.01.2036 в 23:59:59"),
            ("Ранее 28.09.2037", "27.09.2037 в 23:59:59", "28.09.2037 в 00:00"),
            ("До 2 августа 09:00", "1 августа 17:20", "2 августа 10:30"),
        ):
            with self.subTest(required=required):
                self.assertEqual(check(required, within), "")
                self.assertEqual(check(required, outside), "quantity")
        self.assertNotEqual(check("До 17:00 30.09.2031", "30.09.2031"), "")
        self.assertEqual(check("С 2034-01-19 по 2034-01-23", "20 января 2034"), "")

    def test_numeric_spans_leave_the_surrounding_words_intact(self):
        for expression in (
            "не ниже − 0,13 МПа",
            "± 4,25 мм",
            "от − 12 до + 9 °C",
            "до 18:30 17 мая 2029 года",
            "− 16 °С ± 2 °С",
        ):
            with self.subTest(expression=expression):
                text = numeric_text(f"Замер {expression} в камере")
                self.assertEqual(VALUE.sub("#", text), "Замер # в камере")

    def test_interval_inclusion(self):
        for requirement, accepted, rejected in (
            ("свыше 12 л", ">12л", "не менее 12 литров"),
            ("≤ 45 мин", "менее 45 минут", "не более 46 минут"),
            ("не меньше 7 кг", "минимум 8 кг", "до 9 кг"),
            ("< 0,7 м", "≤69 см", "70 см"),
            ("ровно 19 Вт", "19,00Вт", "не менее 19 Вт"),
            ("от 9 до 14 кг", "10–13 кг", "8-10 кг"),
            ("1,2–1,8 м", "от 125 см до 1,7 м", "2м"),
            ("от -12 до -3 °C", "−3 °С", "0 °C"),
            ("Толщина 20±2 мм", "Толщина 1,8 см", "Толщина 17 мм"),
            ("≠ 40 мм", "менее 4 см", "4 см"),
            ("не равно 200 г", "0,25 кг", "100–300 г"),
        ):
            with self.subTest(requirement=requirement):
                self.assertEqual(check(requirement, accepted), "")
                self.assertEqual(check(requirement, rejected), "quantity")

    def test_interval_phrase_keeps_the_parameter_before_planning(self):
        source = "Обеспечить давление в диапазоне от 2,75 до 4,25 кПа"
        need = parse(source, False)
        for reading, outside in (
            ("2749 Па", True), ("2750 Па", False), ("3,6 кПа", False),
            ("4250 Па", False), ("4251 Па", True),
        ):
            with self.subTest(reading=reading):
                report = f"Обеспечили давление {reading}"
                fact = parse(report, True)
                self.assertEqual(numeric_conflict(need, [fact]), outside)
                self.assertEqual(check(source, report), "quantity" if outside else "")
                issue, _ = support_issue(source, [1], {1: [fact]}, pairs=[(source, 1, report)])
                self.assertEqual(bool(issue), outside)

    def test_compact_interval_keeps_its_role_after_casefold(self):
        source = "Обеспечить ток в рабочем диапазоне 17А–54"
        self.assertEqual(VALUE.sub("#", source.casefold()), "обеспечить ток #")
        for reading, outside in ((16, True), (17, False), (35, False), (54, False), (55, True)):
            with self.subTest(reading=reading):
                report = f"Обеспечили ток {reading} А"
                fact = parse(report, True)
                self.assertEqual(numeric_conflict(parse(source, False), [fact]), outside)
                issue, _ = support_issue(source, [1], {1: [fact]}, pairs=[(source, 1, report)])
                self.assertEqual(bool(issue), outside)

    def test_interval_limits_with_signs_scales_and_time(self):
        for source, accepted, rejected in (
            ("Температура раствора в допустимых пределах от − 6,5 до + 3,25 °C",
             "Температура раствора −6,5 °C", "Температура раствора +3,26 °C"),
            ("Выдержка заготовки в рабочем интервале от 18 до 29 мин",
             "Выдержка заготовки 0,4 часа", "Выдержка заготовки 17мин59с"),
            ("Мощность в диапазоне 65Вт-84",
             "Мощность 84 Вт", "Мощность 85 Вт"),
            ("Время отгрузки в интервале с 08:15 до 11:30",
             "Время отгрузки в 11:30", "Время отгрузки в 11:31"),
        ):
            with self.subTest(source=source):
                self.assertEqual(check(source, accepted), "")
                self.assertEqual(check(source, rejected), "quantity")
                self.assertTrue(numeric_conflict(parse(source, False), [parse(rejected, True)]))

    def test_interval_values_cannot_move_between_properties_or_objects(self):
        for source, accepted, swapped in (
            ("Ширина ниши в диапазоне от 0,7 до 0,95 м и глубина ниши в пределах от 31 до 47 см",
             "Глубина ниши 31 см и ширина ниши 83 см",
             "Глубина ниши 83 см и ширина ниши 31 см"),
            ("Ток катушки в диапазоне от −3 до −1 А и ток привода в диапазоне от 1 до 3 А",
             "Ток привода 2 А и ток катушки −2 А",
             "Ток привода −2 А и ток катушки 2 А"),
            ("Время загрузки в интервале с 06:20 до 06:50 и время выгрузки с 11:10 до 11:40",
             "Время выгрузки 11:20 и время загрузки 06:39",
             "Время выгрузки 06:39 и время загрузки 11:20"),
        ):
            with self.subTest(source=source):
                self.assertEqual(check(source, accepted), "")
                self.assertEqual(check(source, swapped), "quantity")
        for source, unrelated in (
            ("Ток катушки в пределах от 2 до 4 А", "Ток привода 3 А"),
            ("Высота проёма в диапазоне 1–2 м", "Ширина проёма 1,5 м"),
            ("Время отправки в интервале с 08:10 до 08:45", "Время прибытия 08:20"),
            ("Дата ввода в пределах с 16.03.2033 по 19.03.2033", "Дата вывода 21.03.2033"),
        ):
            with self.subTest(source=source):
                self.assertEqual(check(source, unrelated), "binding")
                self.assertFalse(numeric_conflict(parse(source, False), [parse(unrelated, True)]))
        source = "Давление в диапазоне от 18 до 42 кПа на стенде №405"
        self.assertEqual(check(source, "Давление 22 кПа на стенде №405"), "")
        self.assertEqual(check(source, "Давление 22 кПа на стенде №406"), "quantity")

    def test_interval_owner_and_parameter_survive_intervening_labels(self):
        for source, matching, unrelated in (
            ("Ширина рамы №16 в диапазоне от 52 до 71 см",
             "Ширина рамы №16 64 см", "Высота рамы №16 64 см"),
            ("Длина на участке в пределах от 3 до 8 м",
             "Длина на участке 4 м", "Ширина на участке 4 м"),
            ("Мощность в интервале от 7 до 12 Вт для насоса",
             "Мощность для насоса 9 Вт", "Мощность для турбины 9 Вт"),
            ("Время запуска узла №77 в интервале с 08:15 до 11:30",
             "Время запуска узла №77 в 09:00", "Время остановки узла №77 в 09:00"),
        ):
            with self.subTest(source=source):
                self.assertEqual(check(source, matching), "")
                self.assertNotEqual(check(source, unrelated), "")
                self.assertFalse(numeric_conflict(parse(source, False), [parse(unrelated, True)]))

    def test_strict_and_closed_endpoints(self):
        for op, allowed in (
            (">", {">"}),
            ("≥", {"≥", ">", "="}),
            ("<", {"<"}),
            ("≤", {"≤", "<", "="}),
            ("=", {"="}),
        ):
            required = Measure("11", op, "x", True)
            for other in (">", "≥", "<", "≤", "="):
                with self.subTest(op=op, other=other):
                    self.assertEqual(
                        required.accepts(Measure("11", other, "x", True)),
                        other in allowed,
                    )

    def test_equivalent_units_and_wrong_dimensions(self):
        for requirement, accepted, rejected in (
            ("Путь 1,25 км", "Путь 1 250 метров", "Путь 1250 мм"),
            ("Масса 7200 г", "Масса 7.2 кг", "Масса 7,2 л"),
            ("Период 3 суток", "Период 72ч", "Период 72мин"),
            ("Срок 18мес.", "Срок 18 месяцев", "Срок 18 лет"),
            ("Гарантия два года", "Гарантия 24 мес.", "Гарантия 24 дня"),
            ("Мощность 0,6 МВт", "Мощность 600 кВт", "Мощность 0,6 мВт"),
            ("Уровень 32 %", "Уровень 32%", "Уровень 32 °C"),
            ("Напор 2 бар", "Напор 200 кПа", "Напор 2 МПа"),
            ("Площадь 3 м²", "Площадь 30000 см2", "Площадь 3 м"),
            ("Скорость 54 км/ч", "Скорость 15 м/с", "Скорость 54 км"),
            ("Ток 80 мА", "Ток 0,08 А", "Ток 80 МА"),
        ):
            with self.subTest(requirement=requirement):
                self.assertEqual(check(requirement, accepted), "")
                self.assertEqual(check(requirement, rejected), "quantity")
        self.assertTrue(UNIT.search("обязательства 18мес."))

    def test_si_prefixes_preserve_case_in_original_and_folded_text(self):
        for mega, milli, base in (
            ("МПа", "мПа", "Па"), ("MPa", "mPa", "Pa"),
            ("МВт", "мВт", "Вт"), ("MW", "mW", "W"),
            ("МА", "мА", "А"), ("MA", "mA", "A"),
            ("МВ", "мВ", "В"), ("MV", "mV", "V"),
            ("Мг", "мг", "г"), ("Mg", "mg", "g"),
            ("Мс", "мс", "с"), ("Ms", "ms", "s"),
            ("Мм", "мм", "м"), ("Mm", "mm", "m"),
            ("Мл", "мл", "л"), ("ML", "mL", "L"),
        ):
            with self.subTest(mega=mega):
                source, report = "13" + mega, "13" + milli
                self.assertEqual(source.casefold(), report.casefold())
                self.assertTrue(UNIT.search(source.casefold()))
                self.assertEqual(numeric_text("тринадцать " + mega), "13 " + mega)
                self.assertFalse(parse(source, False).matches(parse(report, True)))
                self.assertEqual(check(source, report), "quantity")
                self.assertEqual(check(report, source), "quantity")
                self.assertEqual(check(source, "13000000 " + base), "")
                self.assertEqual(check(report, "0,013 " + base), "")
                self.assertEqual(check(source, "13000000000 " + milli), "")

    def test_si_limits_and_ranges_use_the_scale_of_each_endpoint(self):
        self.assertEqual(check("не менее 0,07 МПа", "70 кПа"), "")
        self.assertEqual(check("не менее 0,07 МПа", "70 мПа"), "quantity")
        self.assertEqual(check("от 300 мВ до 0,02 МВ", "19 kV"), "")
        self.assertEqual(check("от 300 мВ до 0,02 МВ", "21 kV"), "quantity")
        self.assertEqual(check("не более 6 mW", "0,005 W"), "")
        self.assertEqual(check("не более 6 mW", "0,005 MW"), "quantity")
        self.assertEqual(check("4 мегапаскаля", "4MPa"), "")
        self.assertEqual(check("4 МИЛЛИПАСКАЛЯ", "4mPa"), "")
        self.assertEqual(check("5 мм²", "0,000005 м²"), "")
        self.assertEqual(check("5 мм²", "5 Мм²"), "quantity")
        self.assertEqual(check("50 мм³", "0,05 мл"), "")
        self.assertEqual(check("12 мм/с", "0,012 м/с"), "")
        self.assertEqual(check("12 мм/с", "12 Мм/с"), "quantity")

    def test_si_ambiguous_spelling_cannot_prove_a_quantity(self):
        for symbol in ("МПа", "MPa", "МВт", "MW", "мА", "мВ", "mV"):
            with self.subTest(symbol=symbol):
                raw = "27 " + symbol
                folded = raw.casefold()
                self.assertEqual(check(raw, folded), "binding")
                self.assertEqual(check(folded, raw), "binding")
                self.assertEqual(check(folded, folded), "binding")
                (value,) = measures(folded)
                self.assertFalse(value.accepts(value))
                need = "Проверить модуль на " + folded
                fact = "Модуль проверен на " + folded
                issue, _ = support_issue(
                    need, [1], {1: [parse(fact, True)]}, pairs=[(need, 1, fact)]
                )
                self.assertTrue(issue)

    def test_si_unknown_units_and_noncanonical_symbols_are_distinct(self):
        self.assertIsNone(unit_scale("рулон"))
        self.assertEqual(unit_scale("ГБ"), unit_scale("гигабайт"))
        self.assertEqual(unit_scale("MB"), unit_scale("мегабайт"))
        for symbol in ("МПА", "Mpa", "МВТ", "mv", "Mb", "мБ", "mПа", "МPa"):
            with self.subTest(symbol=symbol):
                with self.assertRaises(ValueError):
                    unit_scale(symbol)
                self.assertEqual(check("11 " + symbol, "11 " + symbol), "binding")

    def test_si_table_and_text_agree_on_canonical_scales(self):
        for source, report, disputed in (
            ("7 MPa", "7 mPa", True),
            ("7 МПа", "7000 кПа", False),
            ("7 мПа", "0,007 Па", False),
            ("7 мВ", "7 МВ", True),
        ):
            with self.subTest(source=source, report=report):
                columns = {"a": {"quantity": source}, "b": {"quantity": report}}
                self.assertEqual(table_dispute(columns, "a", ["b"]), disputed)
                self.assertEqual(bool(check(source, report)), disputed)

    def test_compound_cardinals_and_scales(self):
        self.assertTrue(COUNT.fullmatch("семидесяти"))
        for written, digits in (
            ("сто восемьдесят два", "182"),
            ("две тысячи триста одиннадцать", "2311"),
            ("тридцати семи", "37"),
            ("шестьдесят", "60"),
        ):
            with self.subTest(written=written):
                self.assertEqual(numeric_text(written), digits)
                self.assertEqual(check(written + " шт.", digits + "шт"), "")
        self.assertEqual(check("Выдать сорок две карты", "Выдано 2 карты"), "quantity")
        self.assertEqual(check("Ресурс 2,5 тысячи циклов", "Ресурс 2500 циклов"), "")
        self.assertEqual(check("Ресурс 72 тыс. циклов", "Ресурс 72 цикла"), "quantity")

    def test_time_and_calendar_limits(self):
        for requirement, accepted, rejected in (
            ("Завершить к 09:30", "Завершено в 8:59", "Завершено в 10:02"),
            ("Позже 08:15", "В 08:16", "В 08:15"),
            ("До 2 мая 2034", "2034-04-30", "03.05.2034"),
            ("С 28.02.2032 по 02.03.2032", "29 февраля 2032", "29.02.2036"),
            ("Не ранее 04.01.2031", "4 января 2031 года", "31.12.2030"),
        ):
            with self.subTest(requirement=requirement):
                self.assertEqual(check(requirement, accepted), "")
                self.assertEqual(check(requirement, rejected), "quantity")
        self.assertNotEqual(check("До 03.03.2031", "31.02.2031"), "")

    def test_directed_ids_and_counts_are_not_interchangeable(self):
        source = "Переместить 7 шкафов из секции 14 в секцию 9"
        self.assertEqual(
            check(source, "Из секции 14 в секцию 9 перемещено 7 шкафов"), ""
        )
        for report in (
            "Перемещено 7 шкафов из секции 9 в секцию 14",
            "Перемещено 14 шкафов из секции 7 в секцию 9",
        ):
            with self.subTest(report=report):
                self.assertEqual(check(source, report), "quantity")
        for report in (
            "Кресло проверено в павильоне 13",
            "Кресло проверено 13 декабря",
            "Проверено кресло № 13",
            "Проверено кресло в 13 помещениях",
        ):
            with self.subTest(report=report):
                self.assertNotEqual(check("Проверить 13 кресел", report), "")

    def test_constraints_belong_to_distinct_objects(self):
        source = "Закупить минимум 12 вилок и максимум 16 ложек"
        self.assertEqual(check(source, "Куплено 15 ложек и 17 вилок"), "")
        self.assertEqual(check(source, "Куплено 17 ложек и 11 вилок"), "quantity")
        source = "Нарезать 15 м ткани и 28 м ленты"
        self.assertEqual(check(source, "Нарезано 28 м ленты и 15 м ткани"), "")
        self.assertEqual(check(source, "Нарезано 15 м ленты и 28 м ткани"), "quantity")
        self.assertNotEqual(check("Выдать 5 книг и 5 папок", "Выдано 5 книг"), "")

    def test_binding_without_contradiction(self):
        self.assertEqual(check("Выдать 6 плащей и 4 куртки", "Выдано 6 плащей"), "binding")
        self.assertEqual(check("Открыть не менее 4 люков", "Открыто 4 люка"), "")
        self.assertEqual(check("Осмотреть 26 люков", "Люки осмотрены"), "binding")
        self.assertEqual(check("Осмотреть 26 люков", "Осмотрено 28 люков"), "quantity")
        self.assertEqual(
            check("Осмотреть 26 люков", "Люки осмотрены", "Число открытых люков - 26"),
            "binding",
        )
        self.assertEqual(
            check("Осмотреть 26 люков", "Люки осмотрены", "Количество люков - 18"),
            "quantity",
        )

    def test_explicit_property_requires_the_same_subject(self):
        requirement = replace(
            parse("Смонтировать двигатель", False), values=tuple(measures("Мощность 2 кВт"))
        )
        fact = parse("Двигатель смонтирован", True)
        for extra, status in (
            ("Мощность двигателя 2000 Вт", ""),
            ("Мощность двигателя 2 Вт", "quantity"),
            ("Мощность обогревателя 2 кВт", "binding"),
        ):
            with self.subTest(extra=extra):
                self.assertEqual(
                    quantity_check(requirement, fact, [fact, parse(extra, True)]), status
                )

    def test_location_id_with_number_sign_keeps_direction(self):
        plan = "Перевезти груз из отдела № 81 в отдел № 31"
        self.assertEqual(
            check(plan, "Груз перевезён из отдела № 31 в отдел № 81"), "quantity"
        )
        self.assertEqual(
            check(plan, "В отдел № 31 перевезён груз из отдела № 81"), ""
        )

    def test_property_is_not_borrowed_from_another_constraint(self):
        specification = "Ширина полотна 125 см и длина полотна 840 см"
        self.assertEqual(check(specification, "Длина полотна 8,4 м и ширина полотна 1,25 м"), "")
        self.assertEqual(check(specification, "Длина полотна 125 см и ширина полотна 840 см"), "quantity")
        self.assertEqual(check(specification, "Размеры полотна 125 см и 840 см"), "binding")
        self.assertEqual(
            check("Мощность вентилятора 5 кВт и мощность двигателя 12 кВт",
                  "Мощность 5 кВт и мощность 12 кВт"),
            "binding",
        )

    def test_quantity_per_group(self):
        requirement = "Отгрузить не менее 9 грузов по 30 кг"
        self.assertEqual(check(requirement, "Отгружено 12 грузов по 30000 г"), "")
        self.assertEqual(
            check(requirement, "Отгружено 9 грузов по 10 кг и 8 грузов по 30 кг"),
            "quantity",
        )
        self.assertNotEqual(check(requirement, "Отгружено 9 грузов общей массой 30 кг"), "")
        requirement = "Уложить 3 м ткани в секции 45 и 8 м ткани в секции 82"
        self.assertEqual(
            check(requirement, "Уложено 3 м ткани в секции 82 и 8 м ткани в секции 45"),
            "quantity",
        )
        self.assertEqual(
            check(requirement, "Уложено 800 см ткани в секции 82 и 300 см ткани в секции 45"),
            "",
        )

    def test_unrelated_or_detached_evidence_cannot_correct_an_explicit_value(self):
        self.assertEqual(
            check("Осмотреть 26 люков", "Осмотрено 20 люков", "Количество люков - 26"),
            "quantity",
        )

    def test_counts_stay_with_their_own_group_in_a_single_claim(self):
        requirement = "Разместить 3 панели в секции 24 и 8 панелей в секции 18"
        self.assertEqual(
            check(requirement, "В секции 18 размещено 8 панелей и в секции 24 размещены 3 панели"),
            "",
        )
        self.assertEqual(
            check(requirement, "В секции 18 размещены 3 панели и в секции 24 размещено 8 панелей"),
            "quantity",
        )

    def test_period_is_not_elapsed_time(self):
        self.assertEqual(check("Каждые 12 часов", "Каждые 720 мин"), "")
        self.assertNotEqual(check("Каждые 12 часов", "В течение 12 часов"), "")

    def test_count_is_preserved_when_beneficiary_becomes_the_subject(self):
        requirement = "Открыть доступ для 9 групп"
        self.assertEqual(check(requirement, "Доступ получили девять групп"), "")
        self.assertEqual(check(requirement, "Доступ получили 2 группы"), "quantity")
        self.assertEqual(check(requirement, "Доступ получили 9 коллективов"), "binding")
        self.assertEqual(
            check("Подготовить пропуска для 17 учащихся", "Смонтировано 17 камер"),
            "quantity",
        )

    def test_plural_nouns_in_genitive_keep_their_own_numbers(self):
        requirement = "Оцифровать 14 фотографий и 27 иллюстраций"
        self.assertEqual(check(requirement, "Оцифровано 27 иллюстраций и 14 фотографий"), "")
        self.assertEqual(
            check(requirement, "Оцифровано 14 иллюстраций и 27 фотографий"), "quantity"
        )

    def test_technical_ids_are_not_decimal_measurements(self):
        self.assertNotEqual(check("Подключить блок № 007", "Подключен блок № 7"), "")
        self.assertNotEqual(check("Подключить блок X-17", "Подключен блок Y-17"), "")
        self.assertEqual(len(tuple(measures("Модель X-17, длина 16 см"))), 2)

    def test_entire_alphanumeric_code_must_match_even_with_a_cited_pair(self):
        for expected, different in (
            ("046А82", "046А83"),
            ("046А82", "046В82"),
            ("61XZ009", "61XZ9"),
            ("39-Б17", "39-Б71"),
            ("54-КР-23", "54-КТ-23"),
            ("74Z-35", "74Z-36"),
            ("37А-4Ж", "37А-4П"),
            ("83А-98-К", "83А-98-Л"),
            ("21В6А", "21В8А"),
            ("62А9В", "62А9А"),
            ("62А9А", "62А9В"),
            ("80РТ7X2", "80РТ7X3"),
            ("54К8", "54К8Р"),
            ("54К8Р", "54К8"),
            ("М4-6Р78", "М4-6Р79"),
            ("РК-052В", "РК-052А"),
            ("TR7K64", "TR7L64"),
            ("3RT27Q", "3RT27P"),
            ("037Ж6Т", "037Ж6К"),
            ("Ж_85П", "Ж_85"),
            ("ДОК8П", "К8П"),
            ("MX/29F", "MX/29G"),
            ("AA-S4X", "AB-S4X"),
            ("АБ-4Н/3.2", "АБ-4К/3.2"),
            ("ZX-77W", "ZX-77"),
            ("№ 24.7Н", "№ 24.7М"),
        ):
            source = f"Проверить модуль {expected}."
            for code, issue in ((expected, ""), (different, "quantity")):
                with self.subTest(expected=expected, code=code):
                    report = f"Модуль {code} проверен."
                    (identifier,) = measures(report)
                    self.assertEqual(identifier.value, code.removeprefix("№ "))
                    self.assertEqual(check(source, report), issue)
                    result, _ = support_issue(
                        source, [1], {1: [parse(report, True)]}, pairs=[(source, 1, report)]
                    )
                    self.assertEqual(result, issue)

    def test_code_and_adjacent_measurement_have_separate_spans(self):
        source = "Напряжение узла ЛН‑73В — 24 В"
        code, voltage = measures(source)
        self.assertEqual(code.value, "ЛН-73В")
        self.assertTrue(code.role.startswith("id:"))
        self.assertEqual((voltage.target, voltage.value), ("voltage", "24"))
        self.assertEqual(check(source, "Напряжение узла ЛН-73В — 24000 мВ"), "")
        self.assertEqual(check(source, "Напряжение узла ЛН-73В — 18 В"), "quantity")
        for label in ("HV-400", "ТРИ-6Х", "УЗ.54Р", "08А917", "32-К9", "8Х-73"):
            with self.subTest(label=label):
                code, power = measures(f"Блок {label} 125 Вт")
                self.assertEqual(code.value, label)
                self.assertEqual((power.target, power.value), ("power", "125"))

    def test_separated_codes_keep_every_component(self):
        for expected, same, other in (
            ("07Ж_415", "07Ж_415", "07Ж_416"),
            ("52_F/73.К", "52_F/73.К", "52_F/73.Л"),
            ("64Т.003/В", "64Т.003/В", "64Т.03/В"),
            ("54А/09", "54А/09", "54А/9"),
            ("31В.002", "31В.002", "31В.003"),
            ("7Ж/6ч15мин", "7Ж/6ч15мин", "7Ж/6ч16мин"),
            ("5А77мА-Ж", "5А77мА-Ж", "5А77мА-К"),
            ("23Р–045", "23Р-045", "23Р—046"),
            ("15‑Ф_6-XY", "15-Ф_6-XY", "15-Ф_6-XZ"),
            ("№ 18Д_034", "№18Д_034", "№18Д_043"),
        ):
            source = f"Испытать блок {expected}"
            with self.subTest(expected=expected):
                (code,) = measures(source)
                self.assertEqual(code.value, same.lstrip("№"))
                self.assertEqual(check(source, f"Блок {same} испытан"), "")
                self.assertEqual(check(source, f"Блок {other} испытан"), "quantity")
                self.assertEqual(check(f"Блок {other}", f"Блок {same}"), "quantity")

    def test_code_label_takes_precedence_over_a_measurement(self):
        for label, required, changed in (
            ("с кодом", "42В-358", "42В-357"),
            ("номер", "76А-021", "76А-21"),
            ("ID:", "38кг–951", "38кг–952"),
            ("с обозначением", "09ч17мин", "9ч17мин"),
        ):
            source = f"Проверить привод {label} {required}."
            for value, expected in ((required, ""), (changed, "quantity")):
                report = f"Привод {label} {value} проверен."
                with self.subTest(source=source, report=report):
                    (code,) = measures(source)
                    self.assertTrue(code.role.startswith("id:"))
                    self.assertEqual(code.value, required.replace("–", "-"))
                    self.assertEqual(check(source, report), expected)
                    issue, _ = support_issue(
                        source, [1], {1: [parse(report, True)]}, pairs=[(source, 1, report)]
                    )
                    self.assertEqual(issue, expected)
        code, power = measures("Код: 015А-028 380 Вт")
        self.assertEqual((code.value, power.target, power.value), ("015А-028", "power", "380"))

    def test_unmarked_designation_keeps_the_whole_token(self):
        for item, token, changed in (
            ("редуктор серии", "38В-725", "38В-719"),
            ("редуктор серии", "38В-725", "39В-725"),
            ("редуктор серии", "38В-725", "38В-0725"),
            ("патрон исполнения", "84А-016", "84А-16"),
            ("адаптер", "052кВт-173", "52кВт-173"),
        ):
            source = f"Заменить {item} {token}"
            with self.subTest(source=source, changed=changed):
                (code,) = measures(source)
                self.assertTrue(code.role.startswith("id:"))
                self.assertEqual(code.value, token)
                for actual, expected in ((token.replace("-", "‑"), ""), (changed, "quantity")):
                    report = f"{item.capitalize()} {actual} заменён"
                    self.assertEqual(check(source, report), expected)
                    issue, _ = support_issue(
                        source, [1], {1: [parse(report, True)]}, pairs=[(source, 1, report)]
                    )
                    self.assertEqual(issue, expected)
        code, power = measures("Установлен преобразователь 64А-028 375 Вт")
        self.assertEqual((code.value, power.target, power.value), ("64А-028", "power", "375"))

    def test_ambiguous_compact_ranges_do_not_prove_a_changed_designation(self):
        for original, changed in (
            ("21В-853", "21В-820"),
            ("18А-362", "19А-360"),
            ("032мА-411", "32мА-411"),
            ("24шт-318", "24шт-307"),
            ("Исполнение: 32А-605", "Исполнение: 32А-604"),
            ("Вариант: 72В-014", "Вариант: 72В-14"),
        ):
            with self.subTest(original=original):
                self.assertEqual(check(original, original.replace("-", "–")), "")
                self.assertNotEqual(check(original, changed), "")
                self.assertNotEqual(check(changed, original), "")

    def test_interval_syntax_still_allows_values_and_subranges(self):
        for requirement, within, outside in (
            ("Ток обмотки 16А-58А", "Ток обмотки 34 А", "Ток обмотки 59 А"),
            ("Нагрузка 25кг–84 кг", "Нагрузка 26–80 кг", "Нагрузка 24 кг"),
            ("Напряжение 33-73В", "Напряжение 54 В", "Напряжение 75 В"),
            ("Усилие 13 кг - 89", "Усилие 80 кг", "Усилие 90 кг"),
            ("Мощность от 61Вт до 83Вт", "Мощность 70 Вт", "Мощность 84 Вт"),
            ("Ток: 14А-67", "Ток: 53 А", "Ток: 68 А"),
            ("Диапазон задержки 13с-42", "Диапазон задержки 23 с", "Диапазон задержки 43 с"),
            ("Диапазон 1 800В-2190", "Диапазон 2000 В", "Диапазон 1700 В"),
            ("Интервал 1500Вт-2 500", "Интервал 2 кВт", "Интервал 3 кВт"),
            ("В интервале 24В-56", "В интервале 28В-55", "В интервале 23В-54"),
            ("Длина 1,4м-5", "Длина 350 см", "Длина 510 см"),
            ("8В-47", "35 В", "48 В"),
        ):
            with self.subTest(requirement=requirement):
                self.assertEqual(check(requirement, within), "")
                self.assertEqual(check(requirement, outside), "quantity")

    def test_compound_units_use_all_parts_in_both_directions(self):
        for joined, equivalent, changed in (
            ("7ч42мин", "462 мин", "7ч41мин"),
            ("4ч8мин19с", "4 ч 8 мин 19 с", "4ч8мин18с"),
            ("18А67мА", "18,067 А", "18А68мА"),
            ("3кг75г", "3075 г", "3кг57г"),
            ("2м35см", "235 см", "2м36см"),
            ("9V15mV", "9015 mV", "9V14mV"),
        ):
            with self.subTest(joined=joined):
                (measure,) = measures(joined)
                self.assertTrue(measure.symbol)
                self.assertFalse(measure.role.startswith("id:"))
                self.assertEqual(check(joined, equivalent), "")
                self.assertEqual(check(equivalent, joined), "")
                self.assertEqual(check(joined, changed), "quantity")
                self.assertEqual(check(changed, joined), "quantity")
        source = "Обеспечить работу 6ч34мин."
        for fact, expected in (("6ч34мин", ""), ("6ч35мин", "quantity")):
            report = f"Работа обеспечена {fact}."
            self.assertEqual(check(source, report), expected)
            issue, _ = support_issue(
                source, [1], {1: [parse(report, True)]}, pairs=[(source, 1, report)]
            )
            self.assertEqual(bool(issue), bool(expected))
        current, time = measures("8А37мА 4ч14мин")
        self.assertEqual((current.target, current.value), ("current", "8.037"))
        self.assertEqual((time.target, time.value), ("duration", "15240"))

    def test_compound_units_and_codes_do_not_replace_intervals(self):
        for interval, inside, outside in (
            ("42В-358", "357 В", "359 В"),
            ("5А–9А", "7 А", "10 А"),
            ("6А-9.5А", "9,4 А", "9,6 А"),
            ("7кг–18", "12 кг", "19 кг"),
            ("2ч15мин–3ч5мин", "175 мин", "190 мин"),
            ("не менее 5ч20мин", "320 мин", "319 мин"),
            ("до3ч5мин", "185 мин", "186 мин"),
            ("−2В30мВ", "-2,03 В", "-1,97 В"),
        ):
            with self.subTest(interval=interval):
                self.assertEqual(check(interval, inside), "")
                self.assertEqual(check(interval, outside), "quantity")

    def test_numeric_code_is_separate_from_quantity_and_unit(self):
        source = "Проверить 6 модулей 27В4 с током 35мА"
        count, code, current = measures(source)
        self.assertEqual((count.value, code.value, current.value), ("6", "27В4", "0.035"))
        self.assertEqual(current.target, "current")
        for report, issue in (
            ("Проверены 6 модулей 27В4 с током 0,035 А", ""),
            ("Проверены 6 модулей 27В5 с током 35мА", "quantity"),
            ("Проверены 6 модулей 27В4 с током 53мА", "quantity"),
        ):
            with self.subTest(report=report):
                self.assertEqual(check(source, report), issue)

    def test_measurement_syntax_is_not_an_alphanumeric_code(self):
        for expression, target, value in (
            ("2031-07-14", "date", "14 июля 2031"),
            ("23/09/2036", "date", "2036-09-23"),
            ("1,25м2", "area", "12500 см²"),
            ("0.45кВ", "voltage", "450 В"),
            ("4А-8А", "current", "6500 мА"),
            ("6м2–9м2", "area", "7 м²"),
            ("5м2- 8м2", "area", "6 м²"),
            ("11кг-14", "mass", "13500 г"),
            ("12–19 мм", "length", "15 мм"),
            ("− 0,7 А", "current", "-700 мА"),
            ("28м2", "area", "28 м²"),
            ("45cm2", "area", "0,0045 м²"),
            ("12м3", "volume", "12000 л"),
            ("4кВт", "power", "4000 Вт"),
            ("90–110мВ", "voltage", "0,1 В"),
            ("до-5°C", "celsius", "−7°C"),
            ("до14 000 г", "mass", "13 кг"),
            ("не менее 12 000 г", "mass", "13 кг"),
        ):
            with self.subTest(expression=expression):
                (measure,) = measures(expression)
                self.assertEqual(measure.target, target)
                self.assertFalse(measure.role.startswith("id:"))
                self.assertEqual(check(expression, value), "")
        for compound in ("9кг300г", "8ч45мин", "2/7", "3/4 кг"):
            self.assertFalse(any(v.role.startswith("id:") for v in measures(compound)))
        area, power = measures("76м2 315 Вт")
        self.assertEqual((area.target, area.value), ("area", "76"))
        self.assertEqual((power.target, power.value), ("power", "315"))
