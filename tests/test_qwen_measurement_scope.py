import unittest

from auditor.qwen_quantities import measurement_scope_issue


class MeasurementScopeTests(unittest.TestCase):
    def test_scale_is_read_before_casefold(self):
        for label, small, large, equivalent in (
            ("Ёмкость конденсатора", "24 мФ", "24 МФ", "0,024 F"),
            ("Сила тяги", "93mN", "93MN", "0,093 Н"),
            ("Напряжение обмотки", "7,5 мВ", "7,5 МВ", "0,0075 V"),
            ("Энергия вспышки", "12 mJ", "12 MJ", "0,012 Дж"),
            ("Задержка сигнала", "28 мс", "28 Мс", "0,028 s"),
            ("Толщина плёнки", "8 мм", "8 Мм", "0,8 см"),
        ):
            with self.subTest(label=label):
                left, right, converted = (f"{label} {x}" for x in (small, large, equivalent))
                self.assertEqual(left.casefold(), right.casefold())
                self.assertEqual(measurement_scope_issue(left, left), "")
                self.assertEqual(measurement_scope_issue(left, converted), "")
                self.assertEqual(measurement_scope_issue(left, right), "manual")
                self.assertEqual(measurement_scope_issue(right, left), "manual")

    def test_directional_limits_and_intervals(self):
        for requirement, inside, outside in (
            ("Частота не ниже 1,4 МГц", "1400 кГц", "1399 kHz"),
            ("Нагрузка менее 3 кВт", "2999 Вт", "3000 Вт"),
            ("Смещение от −6 до +9 мм", "−0,6 см", "−0,61 см"),
            ("Ток 45 ± 3 мА", "0,048 A", "0,049 A"),
            ("Сечение 2 см²", "200 мм²", "20 мм²"),
        ):
            with self.subTest(requirement=requirement):
                self.assertEqual(measurement_scope_issue(requirement, inside), "")
                self.assertEqual(measurement_scope_issue(requirement, outside), "manual")
        self.assertEqual(measurement_scope_issue("6 В", "не менее 6 В"), "manual")

    def test_unclear_spelling_or_missing_evidence(self):
        for bad in ("13 мпа", "13 MПа", "13 mpa", "13 МПА", "13 mГц", "13–9 Н"):
            with self.subTest(bad=bad):
                self.assertEqual(measurement_scope_issue(bad, bad), "manual")
                self.assertEqual(measurement_scope_issue("13 МПа", bad), "manual")
        for report in ("", "Расход измерен", "66", "66 мА", "66 В; 67 В"):
            with self.subTest(report=report):
                self.assertEqual(measurement_scope_issue("66 В", report), "manual")
                self.assertEqual(measurement_scope_issue(report, "66 В"), "manual")

    def test_unsupported_prefix_spelling_cannot_prove_a_measurement(self):
        for source, report in (
            ("Напор 54 мбар", "Напор 54 Мбар"),
            ("Импульс 39 мкА", "Импульс 39 МкА"),
            ("Нагрузка 56 МВА", "Нагрузка 56 мВА"),
        ):
            with self.subTest(source=source):
                self.assertEqual(measurement_scope_issue(source, report), "manual")
                self.assertEqual(measurement_scope_issue(report, source), "manual")

    def test_pair_by_subject_before_comparing_values(self):
        source = "Ширина пластины 13 см, толщина пластины 6 мм, масса 75 г"
        equivalent = "Масса 0,075 кг, толщина пластины 0,6 см, ширина пластины 130 мм"
        self.assertEqual(measurement_scope_issue(source, equivalent), "")
        for other in (
            "Толщина пластины 13 см, масса 75 г, ширина пластины 6 мм",
            "Масса 75 г, ширина пластины 13 см",
            "Масса 75 г, 13 см, 6 мм",
        ):
            with self.subTest(other=other):
                self.assertEqual(measurement_scope_issue(source, other), "manual")
        self.assertEqual(measurement_scope_issue("Масса меди 72 г", "Масса стали 72 г"), "manual")
        self.assertEqual(measurement_scope_issue("11 В и 12 В", "11 В и 12 В"), "manual")

    def test_scope_ignores_nonphysical_data(self):
        for source, report in (
            ("", ""),
            ("Сдать 28 мая 2032 в 17:20", "Передано 1 июня 2032 в 09:00"),
            ("Цена 83 тыс. руб. с НДС 7 %", "Оплачено 90 000 рублей"),
            ("Трудозатраты 17 ч 30 мин", "Затрачено 2 дня"),
            ("9 модулей, 10 шт.", "Поставлено 12 модулей"),
            ("18 МЕШКОВ", "Загружено 39 мешков"),
            ("Шифр 712МВт", "Шифр 712мВт"),
            ("12 ламп по 45 Вт", "8 ламп по 0,045 кВт"),
            ("7 часов, 21 мА, 56 руб.", "8 часов, 0,021 А, 86 руб."),
        ):
            with self.subTest(source=source):
                self.assertEqual(measurement_scope_issue(source, report), "")
