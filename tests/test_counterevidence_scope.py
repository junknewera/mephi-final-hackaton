"""A positive selection cannot suppress a separate adverse assertion."""

import unittest

from auditor.qwen_claims import clauses
from auditor.qwen_support import ledger
from tests.test_semantic_conflicts import STRATEGIES, audit


class CounterevidenceScopeTests(unittest.TestCase):
    def check_selection(self, source, good, detail, *, adverse):
        for rows in ([good, detail], [detail, good]):
            selected = (rows.index(good) + 1,)
            for strategy in STRATEGIES:
                with self.subTest(rows=rows, strategy=strategy):
                    entry = audit(source, rows, strategy, selected, candidates=(1, 2))
                    self.assertEqual(
                        entry["verdict"], "manual" if adverse else "covered"
                    )
                    self.assertCountEqual(
                        entry["evidence_quotes"], rows if adverse else [good]
                    )

    def test_owner_of_a_list_includes_the_last_qualified_item(self):
        source = "Напечатать сувенирный буклет № 54 без эмблемы."
        good = "Сувенирный буклет № 54 напечатан без эмблемы."
        for detail in (
            "Буклет № 54 содержит текст и эмблему.",
            "Буклет № 54 содержит эмблему и текст.",
            "Буклет № 54 содержит текст, портрет и цветную эмблему.",
            "Буклет № 54 содержит текст и эмблему организации.",
            "Буклет № 54 содержит подпись и эмблему, а буклет № 55 содержит текст.",
            "Буклет № 55 содержит текст, а буклет № 54 содержит подпись и эмблему.",
            "Буклет № 54 содержит не только текст, но и цветную эмблему.",
            "Буклет № 54 содержит не только цветную эмблему, но и текст.",
            "На буклете № 54 указаны серия и эмблема.",
            "На буклете № 54 размещены иллюстрации и эмблема.",
            "В буклете № 54 есть подпись и эмблема.",
        ):
            self.check_selection(source, good, detail, adverse=True)
            self.check_selection(
                source, good, detail.replace("54", "55"), adverse=False
            )

    def test_new_owner_or_a_negative_list_does_not_assert_presence(self):
        source = "Напечатать сувенирный буклет № 54 без эмблемы."
        good = "Сувенирный буклет № 54 напечатан без эмблемы."
        for detail in (
            "Буклет № 54 содержит текст и буклет № 55 содержит эмблему.",
            "Буклет № 54 содержит текст, на конверте № 54 есть эмблема.",
            "Буклет № 54 не содержит текста и эмблемы.",
            "На буклете № 54 нет подписи и эмблемы.",
            "Буклет № 54 содержит иллюстрации и текст.",
        ):
            self.check_selection(source, good, detail, adverse=False)

    def test_declined_operation_and_plan_are_different_kinds_of_evidence(self):
        source = "Проверить вентилятор № 86."
        good = "Вентилятор № 86 проверен."
        for detail, denied in (
            ("Подрядчик отказался проверить вентилятор № 86.", True),
            ("Подрядчик отказался выполнить проверку вентилятора № 86.", True),
            ("Подрядчик отказался выполнять проверку вентилятора № 86.", True),
            ("Подрядчик отказался проводить проверку вентилятора № 86.", True),
            ("Исполнитель отказался от проверки вентилятора № 86.", True),
            ("Исполнитель отказывается проверить вентилятор № 86.", True),
            ("Исполнители отказываются от проверки вентилятора № 86.", True),
            ("От проверки вентилятора № 86 отказались.", True),
            ("Оформлен отказ от проверки вентилятора № 86.", True),
            ("Проверка вентилятора № 86 только запланирована.", False),
            ("Проверить вентилятор № 86 только запланировано.", False),
            ("Вентилятор № 86 только запланировано проверить.", False),
            ("Бригада решила проверить вентилятор № 86.", False),
            ("Мастер решил проверить вентилятор № 86.", False),
            ("Мастера решили позже проверить вентилятор № 86.", False),
        ):
            with self.subTest(detail=detail):
                facts = {1: clauses(good, True), 2: clauses(detail, True)}
                (row,) = ledger(source, [1], facts, semantic=True)
                self.assertEqual(row.negative, [2] if denied else [])
                self.assertEqual(row.uncertain, [] if denied else [2])
            self.check_selection(source, good, detail, adverse=True)
            self.check_selection(
                source, good, detail.replace("86", "68"), adverse=False
            )

    def test_decision_requires_a_dependent_action_to_express_intent(self):
        for line in ("Инженер решил задачу.", "Инженеры решили задачу."):
            (fact,) = clauses(line, True)
            self.assertEqual(fact.status, "asserted")

    def test_scope_of_a_negative_predicate(self):
        source = "Установить привод № 76."
        good = "Привод № 76 установлен."
        for detail in (
            "До установки привод № 76 не работал.",
            "До монтажа привод № 76 не был установлен.",
            "Привод № 76 до монтажа не работал.",
            "До начала работ привод № 76 не был установлен.",
            "Цена привода № 76 не изменилась.",
            "Стоимость установки привода № 76 не изменилась.",
            "У привода № 76 не изменилась цена.",
            "На привод № 76 цена не менялась.",
            "Привод № 76 не испытан.",
            "От проверки привода № 76 отказались.",
            "Подрядчик отказался оплачивать установку привода № 76.",
            "Подрядчик отказался подписывать акт установки привода № 76.",
            "Проверка привода № 76 только запланирована.",
            "От установки кожуха № 76 отказались.",
        ):
            self.check_selection(source, good, detail, adverse=False)
        for detail in (
            "Установка привода № 76 не состоялась.",
            "Установка привода № 76 не состоялась из-за цены.",
            "До монтажа привода № 76 не дошли.",
            "До конца срока привод № 76 не установлен.",
            "Привод № 76 не установлен до 12 апреля.",
            "От установки привода № 76 отказались.",
            "Монтаж привода № 76 только запланирован.",
        ):
            self.check_selection(source, good, detail, adverse=True)
