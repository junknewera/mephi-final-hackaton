"""The verifier can select just the positive row, in either document order."""

import unittest

from auditor.qwen_claims import clauses
from auditor.qwen_support import ledger
from tests.test_semantic_conflicts import STRATEGIES, audit


class OpposingFragmentTests(unittest.TestCase):
    def check_rows(self, source, good, *extra, opposed=True, initial_manual=False):
        for rows in ([good, *extra], [*extra, good]):
            selected = rows.index(good) + 1
            for strategy in STRATEGIES:
                with self.subTest(source=source, rows=rows, strategy=strategy):
                    entry = audit(
                        source,
                        rows,
                        strategy,
                        (selected,),
                        candidates=tuple(range(1, len(rows) + 1))
                        if initial_manual
                        else (),
                    )
                    self.assertEqual(
                        entry["verdict"], "manual" if opposed else "covered"
                    )
                    expected = list(range(1, len(rows) + 1)) if opposed else [selected]
                    self.assertCountEqual(
                        entry["evidence"], [f"report:{i}" for i in expected]
                    )
                    self.assertCountEqual(
                        entry["evidence_quotes"], rows if opposed else [good]
                    )

    def test_coordinated_properties_share_the_numbered_owner(self):
        for source, good in (
            (
                "Изготовить табличку № 37 без герба.",
                "Табличка № 37 изготовлена без герба.",
            ),
            ("На табличке № 37 герб запрещён.", "На табличке № 37 нет герба."),
        ):
            for detail in (
                "Табличка № 37 содержит и герб, и подпись.",
                "Табличка № 37 содержит и подпись, и герб.",
                "Герб и подпись нанесены на табличку № 37.",
                "Подпись и герб нанесены на табличку № 37.",
                "Цветной герб и подпись размещены на табличке № 37.",
                "На табличку № 37 нанесены и подпись, и герб.",
            ):
                self.check_rows(source, good, detail)
                self.check_rows(source, good, detail.replace("37", "73"), opposed=False)

    def test_another_owner_predicate_or_sentence_ends_the_list(self):
        source = "Изготовить табличку № 37 без герба."
        good = "Табличка № 37 изготовлена без герба."
        for detail in (
            "Табличка № 37 содержит и дату, и подпись.",
            "Табличка № 37 содержит подпись и щит № 37 содержит герб.",
            "Табличка № 37 содержит подпись и табличка № 38 содержит герб.",
            "Герб нанесён на панель № 37 и подписи нанесены на табличку № 37.",
            "Герб. Подписи нанесены на табличку № 37.",
            "Герб и подпись нанесены на конверт № 37.",
            "На табличке № 37 нет герба и подписи.",
            "На табличке № 37 нет ни подписи, ни герба.",
            "Табличка № 37 не содержит ни герба, ни подписи.",
            "На табличке № 37 герб и подпись отсутствуют.",
            "Герб и подпись отсутствуют на табличке № 37.",
        ):
            self.check_rows(source, good, detail, opposed=False)

    def test_the_operation_and_number_survive_inflection_and_shortening(self):
        source = "Смонтировать боковой щиток № 32."
        good = "Боковой щиток № 32 смонтирован."
        for detail, denied in (
            ("От монтажа щитка № 32 отказались.", True),
            ("В монтаже щитка № 32 отказано.", True),
            ("Щиток № 32 только запланирован к монтажу.", False),
        ):
            self.check_rows(source, good, detail)
            self.check_rows(source, good, detail.replace("32", "23"), opposed=False)
            with self.subTest(detail=detail):
                facts = {1: clauses(good, True), 2: clauses(detail, True)}
                (row,) = ledger(source, [1], facts, semantic=True)
                self.assertEqual(row.negative, [2] if denied else [])
                self.assertEqual(row.uncertain, [] if denied else [2])
        for detail in (
            "Щиток № 32 только запланирован к ремонту.",
            "В ремонте щитка № 32 отказано.",
            "От монтажа рычага № 32 отказались.",
        ):
            self.check_rows(source, good, detail, opposed=False)

    def test_refusal_is_bound_to_the_actual_direct_object(self):
        source = "Проверить вал № 72."
        good = "Вал № 72 проверен."
        self.check_rows(source, good, "От проверки вала № 72 отказались.")
        self.check_rows(source, good, "В проверке вала № 72 отказано.")
        self.check_rows(source, good, "В ремонте вала № 72 отказано.", opposed=False)
        self.check_rows(
            source, good, "От проверки вала № 27 отказались.", opposed=False
        )
        self.check_rows(
            "Проверить крышку люка № 18.",
            "Крышка люка № 18 проверена.",
            "Люк № 18 только запланирован к проверке.",
            opposed=False,
        )

    def test_detached_status_keeps_both_the_event_and_the_status_row(self):
        source = "Проверить катушку № 37."
        good = "Катушка № 37 проверена."
        for caption in ("Проверка катушки № 37.", "Проверка катушки № 37 выполнена."):
            self.check_rows(source, good, caption, "Статус: отменена.")
            self.check_rows(source, good, caption + " Статус: отменена.")
        self.check_rows(source, good, "Проверка катушки № 37.", "Отменено.")
        self.check_rows(source, good, "Проверка катушки № 37.", "Статус: не выполнено.")
        for other in (
            "Проверка катушки № 73.",
            "Проверка защёлки № 37.",
            "Окраска катушки № 37.",
        ):
            self.check_rows(source, good, other, "Статус: отменена.", opposed=False)

    def test_a_numbered_subject_alone_prevents_status_transfer(self):
        source = "Проверить катушку № 37."
        good = "Катушка № 37 проверена."
        other = ["Катушка № 73.", "Статус: отменена."]
        for rows in ([good, *other], [*other, good]):
            facts = {i: clauses(row, True) for i, row in enumerate(rows)}
            (row,) = ledger(source, [rows.index(good)], facts, semantic=True)
            self.assertEqual(row.positive, [rows.index(good)])
            self.assertFalse(row.negative or row.uncertain)

    def test_status_qualifies_the_last_operation_even_if_the_first_is_selected(self):
        source = "Смонтировать боковой щиток № 32."
        good = "Боковой щиток № 32 смонтирован."
        self.check_rows(source, good, "Монтаж щитка № 32.", "Статус: работа отменена.")
        self.check_rows(
            source,
            good,
            "Монтаж щитка № 23.",
            "Статус: работа отменена.",
            opposed=False,
        )
        self.check_rows(
            source, good, "Монтаж щитка № 32.", "Статус: не проверено.", opposed=False
        )

    def test_same_id_on_another_location_does_not_move_a_refusal(self):
        source = "Отремонтировать затвор № 65."
        good = "Затвор № 65 отремонтирован."
        self.check_rows(source, good, "В ремонте затвора № 65 отказано.")
        self.check_rows(
            source, good, "В проверке затвора № 65 отказано.", opposed=False
        )
        self.check_rows(
            source, good, "В ремонте затвора № 065 отказано.", opposed=False
        )

    def test_previous_state_and_a_different_operation_do_not_deny_the_result(self):
        source = "Отремонтировать редуктор № 73."
        good = "Редуктор № 73 отремонтирован."
        self.check_rows(
            source,
            good,
            "До ремонта редуктор № 73 не работал, теперь работает.",
            opposed=False,
        )
        self.check_rows(source, good, "В ремонте редуктора № 73 отказано.")
        self.check_rows(
            "Проверить редуктор № 73.",
            "Редуктор № 73 проверен.",
            "Редуктор № 73 не отремонтирован.",
            opposed=False,
        )

    def test_manual_search_cannot_lose_an_inflected_operation(self):
        source = "Напечатать пропускной талон № 61 без рамки."
        good = "Пропускной талон № 61 напечатан без рамки."
        for update in (
            "От печати талона № 61 отказались.",
            "В печати талона № 61 отказано.",
            "Талон № 61 только запланирован к печати.",
            "Мастер отказался от печати талона № 61.",
            "Печать талона № 61 перенесена на июнь.",
        ):
            self.check_rows(source, good, update, initial_manual=True)
            for other in (
                update.replace("61", "16"),
                update.replace("талон", "купон").replace("Талон", "Купон"),
            ):
                self.check_rows(source, good, other, opposed=False, initial_manual=True)
        for other in (
            "От осмотра талона № 61 отказались.",
            "Талон № 61 только запланирован к проверке.",
            "В печати наклейки для талона № 61 отказано.",
            "Печать талона № 61 не перенесена.",
        ):
            self.check_rows(source, good, other, opposed=False, initial_manual=True)

    def test_deverbal_nouns_share_the_full_operation_stem(self):
        source = "Упаковать сменный картридж № 13 без плёнки."
        good = "Сменный картридж № 13 упакован без плёнки."
        for update in (
            "От упаковки картриджа № 13 отказались.",
            "В упаковке картриджа № 13 отказано.",
            "Картридж № 13 только запланирован к упаковке.",
        ):
            self.check_rows(source, good, update, initial_manual=True)
            self.check_rows(
                source,
                good,
                update.replace("упаковк", "укладк"),
                initial_manual=True,
                opposed=False,
            )
        for update in (
            "От согласования макета № 56 отказались.",
            "В согласовании макета № 56 отказано.",
            "Макет № 56 только запланирован к согласованию.",
        ):
            self.check_rows(
                "Согласовать годовой макет № 56.",
                "Годовой макет № 56 согласован.",
                update,
                initial_manual=True,
            )

    def test_split_negation_and_refusal_retain_the_whole_event(self):
        source = "Отремонтировать редуктор № 92."
        good = "Редуктор № 92 отремонтирован."
        for left, right in (
            ("Редуктор № 92 не", "отремонтирован."),
            ("Мастер отказался", "ремонтировать редуктор № 92."),
            ("Мастер отказался", "от ремонта редуктора № 92."),
            ("Ремонт редуктора № 92", "перенесён на завтра."),
        ):
            self.check_rows(source, good, left, right, initial_manual=True)
            self.check_rows(
                source,
                good,
                left.replace("92", "29"),
                right.replace("92", "29"),
                opposed=False,
                initial_manual=True,
            )
        for left, right in (
            ("Редуктор № 92 не", "проверен."),
            ("Мастер отказался", "осматривать редуктор № 92."),
            ("Мастер отказался", "ремонтировать привод № 92."),
            ("Осмотр редуктора № 92", "перенесён на завтра."),
        ):
            self.check_rows(
                source, good, left, right, opposed=False, initial_manual=True
            )

    def test_broken_complement_or_predicate_keeps_the_numbered_subject(self):
        source = "Напечатать пропускной талон № 61 без рамки."
        good = "Пропускной талон № 61 напечатан без рамки."
        for pair in (
            ("Талон № 61 только запланирован", "к печати."),
            ("От печати талона № 61", "отказались из-за нехватки бумаги."),
            ("Мастер отказался", "печатать талон № 61."),
        ):
            self.check_rows(source, good, *pair, initial_manual=True)
            other = [part.replace("61", "16") for part in pair]
            self.check_rows(source, good, *other, opposed=False, initial_manual=True)
        for pair in (
            ("Талон № 61 только запланирован", "к осмотру."),
            ("От осмотра талона № 61", "отказались из-за нехватки времени."),
            ("Мастер отказался", "печатать купон № 61."),
        ):
            self.check_rows(source, good, *pair, opposed=False, initial_manual=True)

    def test_detached_revocation_and_denial_require_both_quotes(self):
        source = "Предоставить редактору права доступа."
        good = "Редактору предоставлены права доступа."
        for pair in (
            ("Права доступа редактора", "отменены."),
            ("Права доступа редактора", "не предоставлены."),
            ("Права доступа редактора не", "предоставлены."),
        ):
            self.check_rows(source, good, *pair, initial_manual=True)
