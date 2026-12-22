"""Admission of counted observations to a second, blind context vote."""

import json
import unittest

from auditor.qwen_cycle import CONFIRM
from auditor.qwen_evidence import context_allowed
from tests.test_qwen_cycle import (
    classification,
    documents,
    item,
    message,
    proof_reply,
    semantic,
)
from tests.test_qwen_proof import exchange


class ObservationTests(unittest.TestCase):
    def test_confirm_excludes_acceptance_constraints_and_completed_work(self):
        sources = [
            "В мастерской работали 16 учеников.",
            "Порядок приёмки. Покрытие не пропускает влагу.",
            "В 1998 году в мастерской проверили 16 заготовок.",
        ]
        result, calls = exchange(
            documents(sources, ["Протокол."]),
            classification("", "", ""),
            classification(""),
            message(item(2, verdict="context"), item(3, verdict="context")),
            proof_reply("context"),
            proof_reply("context"),
        )
        confirm = calls[1]["messages"]
        self.assertEqual(confirm[0]["content"], CONFIRM)
        self.assertEqual(json.loads(confirm[1]["content"]), {"t1": sources[0]})
        self.assertEqual(
            [x["verdict"] for x in semantic(result)], ["context", "manual", "manual"]
        )

    def test_confirm_sees_both_forms_of_the_same_observation(self):
        lines = [
            "В оранжерее зимовали 18 птиц.",
            "В приюте находилось 11 животных.",
            "Десять кружков работали в школе.",
            "На двух площадках выступали артисты.",
            "В четырёх залах занимались 17 детей.",
            "В посёлке было 12 домов.",
        ]
        sources = [form for s in lines for form in (s, "В 1998 году " + s.lower())]
        votes = classification(*([""] * len(sources)))
        result, calls = exchange(documents(sources, ["Другая строка."]), votes, votes)
        second = calls[1]["messages"]
        self.assertEqual(second[0]["content"], CONFIRM)
        self.assertEqual(list(json.loads(second[1]["content"]).values()), sources)
        self.assertEqual(result["execution"]["status"], "complete")
        self.assertEqual(
            [x["verdict"] for x in semantic(result)], ["context"] * len(sources)
        )
        self.assertFalse(any(x["evidence"] for x in semantic(result)))

    def test_second_voice_can_disagree(self):
        source = "В саду зимовали 18 птиц."
        result, calls = exchange(
            documents([source], ["Другая строка."]),
            classification(""),
            classification("Проверить количество"),
            message(item(1, verdict="manual")),
            proof_reply("insufficient"),
        )
        self.assertEqual(calls[1]["messages"][0]["content"], CONFIRM)
        self.assertEqual(semantic(result)[0]["verdict"], "manual")

    def test_subject_order_caption_and_full_date(self):
        for line in (
            "В мастерской работали 16 учеников.",
            "16 учеников работали в мастерской.",
            "В мастерской 16 учеников работали.",
            "В мастерской работали 16 учеников в 2007 году.",
            "В 2007 г. в мастерской работали 16 учеников.",
            "17.10.2007 в мастерской работали 16 учеников.",
            "Сведения о мастерской: работали 16 учеников.",
            "В двух деревнях жили рыбаки.",
            "На лугу стояли семь палаток.",
            "В двух залах работала библиотека.",
            "На четырёх этажах располагался архив.",
            "Один преподаватель работал в школе.",
            "В соседнем корпусе работали 18 врачей.",
            "В спортивном клубе занимались 12 учеников.",
            "В игре участвовали 12 команд.",
            "В зале присутствовали 25 посетителей.",
        ):
            with self.subTest(line=line):
                self.assertTrue(context_allowed(line))
                self.assertFalse(context_allowed(line, candidate=True))

    def test_a_date_never_waives_a_quantity_guard(self):
        for line in (
            "проверить 16 шкафов",
            "проверьте 16 шкафов",
            "в цехе проверили 16 шкафов",
            "на участке установлены 16 датчиков",
            "16 мастеров проверили кабель",
            "бригада передала 16 образцов",
            "проведено 16 измерений",
            "выполнили 16 заявок",
            "сдали 16 комплектов",
            "создали пять эскизов",
            "на площадке установили 4 окна",
            "на складе получили 3 ящика",
            "в четырёх залах получили 14 наград",
            "получила три ящика",
            "сотрудник согласовал 12 условий",
            "бригада построила 5 домов",
            "согласовали 12 поставок",
            "в четырёх комнатах планировались работы",
            "в двух отделах требовались сотрудники",
            "доставили 5 ящиков на склад",
            "в бригаде работали 16 человек, установили 4 окна",
            "поставка 16 комплектов выполнена частично",
            "в классе работали не менее 16 учеников",
            "в классе работали ровно 16 учеников",
            "в классе работали 16 часов",
            "в классе работали два дня",
            "в классе работали 16 учеников до 18 мая",
            "в классе работали 16 учеников по графику",
            "в классе работали 16 учеников и требовалось 5 мест",
            "в классе работали 16 учеников, 3 места обязательны",
            "в классе работали 16 учеников; поставить пять столов",
            "в помещении было 16 кВт",
            "в помещении было 16 рабочих дней",
            "в помещении было 16-18 мест",
            "в помещении 16 мест",
            "журнал 15 страниц",
            "материал 5 пачек",
            "детали 5 корпусов",
            "в помещении работали | 16 человек",
            "в помещении работали\t16 человек",
        ):
            for prefix in ("", "В 2008 году "):
                with self.subTest(line=line, prefix=prefix):
                    self.assertFalse(context_allowed(prefix + line + "."))

    def test_caption_does_not_hide_an_independent_negative_constraint(self):
        for separator in (": ", " — ", ". ", "\n"):
            for restriction in (
                "изделие не содержит красителей",
                "покрытие не пропускает влагу",
            ):
                with self.subTest(separator=separator, restriction=restriction):
                    self.assertFalse(
                        context_allowed(
                            "Условия контроля" + separator + restriction + "."
                        )
                    )
        self.assertTrue(context_allowed("В помещении нет окон."))
