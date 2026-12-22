"""Synthetic positive votes cannot assign a result to the wrong item."""

import unittest

from tests.test_qwen_checklist import answer, audit, proof_reply, reply, semantic


def decision(source, report, *questions):
    result, _ = audit(
        source,
        [report],
        ids=(1,),
        proof=proof_reply("supported", 1, actual=report),
        plan=reply({"questions": list(questions)}),
        checks=reply(
            {f"q{i}": answer("r1", fact=report) for i in range(1, len(questions) + 1)}
        ),
    )
    (row,) = semantic(result)
    return row


class EarlyDecisionTests(unittest.TestCase):
    def check_selection(self, source, good, detail, adverse):
        for rows in ([good, *detail], [*detail, good]):
            index = rows.index(good) + 1
            with self.subTest(rows=rows):
                result, requests = audit(
                    source,
                    rows,
                    ids=(index,),
                    proof=proof_reply("supported", index, actual=good),
                )
                (row,) = semantic(result)
                self.assertEqual(len(requests), 3)
                self.assertEqual(row["verdict"], "manual" if adverse else "covered")
                self.assertCountEqual(
                    row["evidence_quotes"], rows if adverse else [good]
                )
                event = result["execution"]["trace"][-2]
                self.assertEqual(event["proof_evidence"], [f"report:{index}"])
                self.assertCountEqual(
                    event["evidence"],
                    [
                        f"report:{i}"
                        for i in range(1, len(rows) + 1)
                        if adverse or i == index
                    ],
                )

    def test_postponement_must_name_the_same_action_and_number(self):
        for detail, adverse in [
            ("Печать приглашения № 14 перенесена на июнь.", True),
            ("Печать приглашения № 15 перенесена на июнь.", False),
            ("Проверка приглашения № 14 перенесена на июнь.", False),
            ("Срок печати приглашения № 14 перенесён на июнь.", False),
            ("Приглашение № 14 перенесено в хранилище.", False),
        ]:
            self.check_selection(
                "Напечатать приглашение № 14.",
                "Приглашение № 14 напечатано.",
                [detail],
                adverse,
            )

    def test_both_halves_of_a_denial_survive_the_fast_path(self):
        for detail, adverse in [
            (["Мастер отказался", "ремонтировать редуктор."], True),
            (["Ремонт редуктора не", "выполнен."], True),
            (["Мастер отказался", "ремонтировать корпус."], False),
            (["Ремонт корпуса не", "выполнен."], False),
        ]:
            self.check_selection(
                "Отремонтировать редуктор.", "Редуктор отремонтирован.", detail, adverse
            )


class SharedPatientTests(unittest.TestCase):
    def test_past_predicates_share_only_the_single_local_patient(self):
        questions = ("Рубашка выстирана?", "Рубашка поглажена?")
        for report, expected in [
            ("Рубашку выстирали и погладили.", "covered"),
            ("Рубашку погладили и выстирали.", "covered"),
            ("Выстирали и погладили рубашку.", "covered"),
            ("Рубашку выстирали и погладили юбку.", "manual"),
            ("Рубашку выстирали и сложили.", "manual"),
            ("Рубашку не выстирали и погладили.", "manual"),
            ("Рубашку выстирали и не погладили.", "manual"),
            ("Рубашку выстирали. Погладили.", "manual"),
        ]:
            for order in (questions, questions[::-1]):
                with self.subTest(report=report, order=order):
                    row = decision("Выстирать и погладить рубашку.", report, *order)
                    self.assertEqual(row["verdict"], expected)

    def test_two_predicates_must_keep_the_same_owner(self):
        for report, expected in [
            ("Створку ворот отшлифовали и покрасили.", "covered"),
            ("Створку ворот покрасили и отшлифовали.", "covered"),
            ("Покрасили и отшлифовали створку ворот.", "covered"),
            ("Створку ворот покрасили и отшлифовали створку шкафа.", "manual"),
            ("Створку шкафа покрасили и отшлифовали створку ворот.", "manual"),
            ("Створку шкафа отшлифовали и покрасили.", "manual"),
        ]:
            with self.subTest(report=report):
                row = decision(
                    "Отшлифовать и покрасить створку ворот.",
                    report,
                    "Створка ворот покрашена?",
                    "Створка ворот отшлифована?",
                )
                self.assertEqual(row["verdict"], expected)

    def test_object_number_cannot_migrate_between_works(self):
        for report, expected in [
            ("Пропуск № 24 напечатали и ламинировали.", "covered"),
            ("Пропуск № 24 ламинировали и напечатали.", "covered"),
            ("Ламинировали и напечатали пропуск № 24.", "covered"),
            ("Пропуск № 24 напечатали и ламинировали пропуск № 24.", "covered"),
            ("Пропуск № 24 напечатали и ламинировали жетон № 24.", "manual"),
            ("Пропуск № 24 напечатали и ламинировали пропуск № 25.", "manual"),
            ("Пропуск № 25 ламинировали и напечатали.", "manual"),
            ("Пропуск напечатали и ламинировали.", "manual"),
        ]:
            with self.subTest(report=report):
                row = decision(
                    "Напечатать и ламинировать пропуск № 24.",
                    report,
                    "Пропуск № 24 напечатан?",
                    "Пропуск № 24 ламинирован?",
                )
                self.assertEqual(row["verdict"], expected)


class SharedOwnerTests(unittest.TestCase):
    def test_mobile_vowel_does_not_detach_the_owner(self):
        for report, expected in [
            ("Выполнена шлифовка фланца и втулки насоса.", "covered"),
            ("Завершена шлифовка втулки и фланца насоса.", "covered"),
            ("Механик отшлифовал втулку и фланец насоса.", "covered"),
            ("Выполнена шлифовка фланца мотора и втулки насоса.", "manual"),
            ("Выполнена шлифовка втулки насоса и фланца мотора.", "manual"),
        ]:
            with self.subTest(report=report):
                row = decision(
                    "Отшлифовать фланец и втулку насоса.",
                    report,
                    "Фланец насоса отшлифован?",
                    "Втулка насоса отшлифована?",
                )
                self.assertEqual(row["verdict"], expected)

    def test_owner_binding_survives_an_independent_sentence(self):
        for pair, expected in [
            ("Проверены капот кабины и крыша машины.", "manual"),
            ("Проверены крыша и капот машины.", "covered"),
        ]:
            for report in (f"{pair} Фильтр заменён.", f"Фильтр заменён. {pair}"):
                with self.subTest(report=report):
                    row = decision(
                        "Проверить капот и крышу машины. Заменить фильтр.",
                        report,
                        "Капот машины проверен?",
                        "Крыша машины проверена?",
                        "Фильтр заменён?",
                    )
                    self.assertEqual(row["verdict"], expected)

    def test_owner_number_moves_with_the_owner_only(self):
        for source in (
            "Осмотреть клапан и заслонку печи № 5.",
            "Осмотр клапана и заслонки печи № 5.",
        ):
            for report, expected in [
                ("Проведён осмотр клапана и заслонки печи № 5.", "covered"),
                ("Проведён осмотр заслонки и клапана печи № 5.", "covered"),
                ("Проведён осмотр клапана котла № 5 и заслонки печи № 5.", "manual"),
                ("Проведён осмотр клапана печи № 4 и заслонки печи № 5.", "manual"),
                ("Проведён осмотр клапана № 3 и заслонки печи № 5.", "manual"),
                ("Проведён осмотр заслонки и клапана печи № 4.", "manual"),
            ]:
                with self.subTest(source=source, report=report):
                    row = decision(
                        source,
                        report,
                        "Клапан печи № 5 осмотрен?",
                        "Заслонка печи № 5 осмотрена?",
                    )
                    self.assertEqual(row["verdict"], expected)

    def test_numbered_paragraph_keeps_its_common_owner(self):
        for report, expected in [
            ("Проверены крыша и капот машины.", "covered"),
            ("Проверены капот кабины и крыша машины.", "manual"),
        ]:
            with self.subTest(report=report):
                row = decision(
                    "1. Проверить капот и крышу машины.",
                    report,
                    "Капот машины проверен?",
                    "Крыша машины проверена?",
                )
                self.assertEqual(row["verdict"], expected)

    def test_part_modifier_is_separate_from_the_shared_owner(self):
        for report, expected in [
            ("Проверены передний щиток катера и кабина трактора.", "manual"),
            ("Проверены кабина и передний щиток трактора.", "covered"),
            ("Проверены кабина и задний щиток трактора.", "manual"),
            ("Проведена проверка кабины трактора и переднего щитка катера.", "manual"),
            ("Выполнена проверка кабины и переднего щитка трактора.", "covered"),
        ]:
            with self.subTest(report=report):
                row = decision(
                    "Проверить передний щиток и кабину трактора.",
                    report,
                    "Передний щиток трактора проверен?",
                    "Кабина трактора проверена?",
                )
                self.assertEqual(row["verdict"], expected)

    def test_nominal_predicate_and_owner_must_both_match(self):
        for source in (
            "Отшлифовать ручку и крышку чайника.",
            "Шлифовка ручки и крышки чайника.",
        ):
            for report, expected in [
                ("Выполнена шлифовка крышки и ручки чайника.", "covered"),
                ("Мастер отшлифовал крышку и ручку чайника.", "covered"),
                ("Завершена покраска крышки и ручки чайника.", "manual"),
                ("Проведена шлифовка ручки кастрюли и крышки чайника.", "manual"),
                ("Отшлифованы крышка чайника и ручка кастрюли.", "manual"),
            ]:
                with self.subTest(source=source, report=report):
                    row = decision(
                        source,
                        report,
                        "Ручка чайника отшлифована?",
                        "Крышка чайника отшлифована?",
                    )
                    self.assertEqual(row["verdict"], expected)

    def test_owner_belongs_to_each_part_in_either_order(self):
        questions = ("Каркас планера осмотрен?", "Обшивка планера осмотрена?")
        for source in (
            "Осмотреть каркас и обшивку планера.",
            "Осмотр каркаса и обшивки планера.",
        ):
            for report, expected in [
                ("Проведён осмотр обшивки планера и каркаса катера.", "manual"),
                ("Каркас катера и обшивка планера осмотрены.", "manual"),
                ("Осмотрены каркас и обшивка катера.", "manual"),
                ("Проведён осмотр обшивки планера и каркаса.", "manual"),
                ("Обшивка и каркас осмотрены.", "manual"),
                ("Проведён осмотр каркаса и обшивки планера.", "covered"),
                ("Проведён осмотр обшивки и каркаса планера.", "covered"),
                ("Обшивка и каркас планера осмотрены.", "covered"),
                ("Механик осмотрел обшивку и каркас планера.", "covered"),
                ("Обшивку и каркас планера осмотрели.", "covered"),
                ("Осмотрены каркас планера и обшивка планера.", "covered"),
            ]:
                for order in (questions, questions[::-1]):
                    with self.subTest(source=source, report=report, first=order[0]):
                        row = decision(source, report, *order)
                        self.assertEqual(row["verdict"], expected)
                        self.assertEqual(row["evidence_quotes"], [report])

    def test_two_explicit_owners_must_not_exchange_parts(self):
        for report, expected in [
            ("Проверены струны арфы и клавиши рояля.", "covered"),
            ("Проверены струны рояля и клавиши арфы.", "manual"),
            ("Проверены струны и клавиши рояля.", "manual"),
        ]:
            with self.subTest(report=report):
                row = decision(
                    "Проверить клавиши рояля и струны арфы.",
                    report,
                    "Клавиши рояля проверены?",
                    "Струны арфы проверены?",
                )
                self.assertEqual(row["verdict"], expected)


class SharedOperationTests(unittest.TestCase):
    def test_source_qualifies_both_patients_in_each_voice(self):
        for source in (
            "Перевести заметку и очерк с датского языка.",
            "Перевод заметки и очерка с датского языка.",
        ):
            for report, expected in [
                ("Очерк и заметка переведены с датского языка.", "covered"),
                ("С датского языка переведены заметка и очерк.", "covered"),
                ("Переведены с датского языка заметка и очерк.", "covered"),
                ("Заметка и очерк с датского языка переведены.", "covered"),
                ("Заметку и очерк с датского языка перевели.", "covered"),
                ("Перевод заметки и очерка с датского языка завершён.", "covered"),
                ("Переведены с чешского языка заметка и очерк.", "manual"),
                ("Очерк и заметка с чешского языка переведены.", "manual"),
                ("Заметку и очерк перевели с датского языка.", "covered"),
                ("Выполнен перевод очерка и заметки с датского языка.", "covered"),
                ("Очерк и заметка переведены с чешского языка.", "manual"),
                ("Очерк и заметка переведены на датский язык.", "manual"),
                (
                    "Переведены очерк с чешского языка и заметка с датского языка.",
                    "manual",
                ),
                ("Заметка и очерк не переведены с датского языка.", "manual"),
                ("Очерк и заметка отредактированы с датского языка.", "manual"),
                ("С датского языка переведены очерк и роман.", "manual"),
                ("Запланирован перевод очерка и заметки с датского языка.", "manual"),
            ]:
                with self.subTest(source=source, report=report):
                    row = decision(
                        source,
                        report,
                        "Очерк переведён с датского языка?",
                        "Заметка переведена с датского языка?",
                    )
                    self.assertEqual(row["verdict"], expected)

    def test_destination_requires_the_same_predicate_and_both_patients(self):
        for report, expected in [
            ("На вокзал отвезены чемодан и сумка.", "covered"),
            ("Сумка и чемодан отвезены на вокзал.", "covered"),
            ("Сумка и чемодан отвезены на аэродром.", "manual"),
            ("На вокзал отвезены чемодан и пакет.", "manual"),
            ("Сумка и чемодан отправлены на вокзал.", "manual"),
        ]:
            with self.subTest(report=report):
                row = decision(
                    "Отвезти чемодан и сумку на вокзал.",
                    report,
                    "Сумка отвезена на вокзал?",
                    "Чемодан отвезён на вокзал?",
                )
                self.assertEqual(row["verdict"], expected)

    def test_shared_ending_cannot_hide_a_changed_operation(self):
        for source in ("Кодировать звук и видео.", "Кодирование звука и видео."):
            for report, expected in [
                ("Выполнено кодирование видео и звука.", "covered"),
                ("Оператор закодировал видео и звук.", "covered"),
                ("Звук и видео кодированы.", "covered"),
                ("Выполнено декодирование видео и звука.", "manual"),
                ("Видео и звук декодированы.", "manual"),
                ("Оператор декодировал звук и видео.", "manual"),
            ]:
                with self.subTest(source=source, report=report):
                    row = decision(
                        source, report, "Звук кодирован?", "Видео кодировано?"
                    )
                    self.assertEqual(row["verdict"], expected)

    def test_location_modifier_must_stay_with_its_noun(self):
        for report, expected in [
            ("Выполнена полировка муфты и втулки на токарном участке.", "covered"),
            ("На токарном участке выполнена полировка муфты и втулки.", "covered"),
            ("На сварочном участке выполнена полировка муфты и втулки.", "manual"),
        ]:
            with self.subTest(report=report):
                row = decision(
                    "Отполировать втулку и муфту на токарном участке.",
                    report,
                    "Втулка отполирована на токарном участке?",
                    "Муфта отполирована на токарном участке?",
                )
                self.assertEqual(row["verdict"], expected)

    def test_completion_and_active_forms_keep_both_patients(self):
        for source in ("Пропитать холст и бархат.", "Пропитка холста и бархата."):
            for report, expected in [
                ("Завершена пропитка холста и бархата.", "covered"),
                ("Выполнена пропитка бархата и холста.", "covered"),
                ("Бархат и холст пропитаны.", "covered"),
                ("Бархат и холст пропитали.", "covered"),
                ("Мастер пропитал бархат и холст.", "covered"),
                ("Мастер выполнил пропитку бархата и холста.", "covered"),
                ("Мастера завершили пропитку холста и бархата.", "covered"),
                ("Мастер выполнил обрезку бархата и холста.", "manual"),
                ("Мастер выполнял пропитку бархата и холста.", "manual"),
                ("Пропитка холста и бархата завершена.", "covered"),
                ("Выполнена обрезка холста и бархата.", "manual"),
                ("Завершена сушка бархата и холста.", "manual"),
                ("Холст и бархат раскроили.", "manual"),
                ("Мастер пропитал холст и лён.", "manual"),
                ("Завершена пропитка холста и холста.", "manual"),
                ("Выполнена пропитка холста.", "manual"),
                ("Бархат и холст в наличии.", "manual"),
                ("Холст и бархат готовы.", "manual"),
                ("Пропитка холста и бархата.", "manual"),
                ("План пропитки холста и бархата утверждён.", "manual"),
                ("Выполнена подготовка к пропитке холста и бархата.", "manual"),
                ("Намечена пропитка холста и бархата.", "manual"),
                ("Пропитка холста и бархата не выполнена.", "manual"),
                ("Бархат пропитан, но холст не пропитан.", "manual"),
            ]:
                with self.subTest(source=source, report=report):
                    row = decision(
                        source, report, "Холст пропитан?", "Бархат пропитан?"
                    )
                    self.assertEqual(row["verdict"], expected)

    def test_productive_suffixes_preserve_the_root(self):
        for source, questions, matching, different in [
            (
                "Отполировать втулку и муфту.",
                ("Втулка отполирована?", "Муфта отполирована?"),
                "Выполнена полировка муфты и втулки.",
                "Выполнена гравировка муфты и втулки.",
            ),
            (
                "Подвесить прожектор и динамик.",
                ("Прожектор подвешен?", "Динамик подвешен?"),
                "Завершено подвешивание динамика и прожектора.",
                "Завершено окрашивание динамика и прожектора.",
            ),
            (
                "Обезжиривание втулки и муфты.",
                ("Втулка обезжирена?", "Муфта обезжирена?"),
                "Мастер обезжирил муфту и втулку.",
                "Мастер укоротил муфту и втулку.",
            ),
        ]:
            for report, expected in [(matching, "covered"), (different, "manual")]:
                with self.subTest(source=source, report=report):
                    row = decision(source, report, *questions)
                    self.assertEqual(row["verdict"], expected)

    def test_single_operation_still_needs_a_substantive_predicate(self):
        for source in ("Пропитать холст.", "Пропитка холста."):
            for report, expected in [
                ("Пропитка холста выполнена.", "covered"),
                ("Мастер выполнил пропитку холста.", "covered"),
                ("Холст пропитан.", "covered"),
                ("Выполнена обрезка холста.", "manual"),
                ("Холст готов.", "manual"),
                ("Утверждён план пропитки холста.", "manual"),
            ]:
                with self.subTest(source=source, report=report):
                    row = decision(source, report, "Холст пропитан?")
                    self.assertEqual(row["verdict"], expected)

    def test_fronted_location_belongs_to_the_whole_event(self):
        for source in (
            "Обезжирить втулку и муфту в цехе.",
            "Обезжиривание втулки и муфты в цехе.",
        ):
            for report, expected in [
                ("В цехе выполнено обезжиривание муфты и втулки.", "covered"),
                ("В цехе мастер обезжирил муфту и втулку.", "covered"),
                ("В цехе муфта и втулка обезжирены.", "covered"),
                ("В ангаре выполнено обезжиривание втулки и муфты.", "manual"),
                ("В цехе выполнено полирование втулки и муфты.", "manual"),
                ("В цехе запланировано обезжиривание муфты и втулки.", "manual"),
            ]:
                with self.subTest(source=source, report=report):
                    row = decision(
                        source,
                        report,
                        "Втулка обезжирена в цехе?",
                        "Муфта обезжирена в цехе?",
                    )
                    self.assertEqual(row["verdict"], expected)

    def test_a_shared_operation_cannot_erase_the_total(self):
        for source in (
            "Пропитать ленты и шнуры, всего 8 изделий.",
            "Пропитка лент и шнуров, всего 8 изделий.",
        ):
            for total, expected in [(8, "covered"), (7, "manual")]:
                with self.subTest(source=source, total=total):
                    row = decision(
                        source,
                        f"Завершена пропитка шнуров и лент, всего {total} изделий.",
                        "Ленты пропитаны?",
                        "Шнуры пропитаны?",
                        "Всего 8 изделий?",
                    )
                    self.assertEqual(row["verdict"], expected)

    def test_shared_tail_cannot_cross_a_sentence_or_another_action(self):
        for report, expected in [
            ("Осмотрены каркас и обшивка планера.", "covered"),
            ("Каркас осмотрен. Обшивка планера осмотрена.", "manual"),
            ("Каркас осмотрен и обшивка планера заменена.", "manual"),
            ("Обшивка планера осмотрена. Каркас катера осмотрен.", "manual"),
        ]:
            with self.subTest(report=report):
                row = decision(
                    "Осмотреть каркас и обшивку планера.",
                    report,
                    "Каркас осмотрен?",
                    "Обшивка осмотрена?",
                )
                self.assertEqual(row["verdict"], expected)
