import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from auditor.documents import Document, Fragment, pdf_fragments
from auditor.rules import Result, check_budget
from auditor.rules_budget import read_budget
from auditor.table_formats import pdf_table_rows

# Один и тот же распознанный текст. Длина пробелов не передаёт координат скана.
LAYER = (
    "Ведомость\n\nТариф    |   Вид    работ   —   Сумма, руб.    Часы\n"
    "1 375,25 Сушка волокна 2 750,50 2\n"
    "86,40    Обдув  345,60    4\n"
    "Итого 3 096,10 6"
)
WORDS = (
    ((30, "Ведомость"),),
    (
        (30, "Тариф"),
        (169, "|"),
        (210, "Вид"),
        (248, "работ"),
        (370, "—"),
        (405, "Сумма,"),
        (473, "руб."),
        (635, "Часы"),
    ),
    (
        (30, "1"),
        (45, "375,25"),
        (210, "Сушка"),
        (267, "волокна"),
        (405, "2"),
        (420, "750,50"),
        (635, "2"),
    ),
    ((30, "86,40"), (210, "Обдув"), (405, "345,60"), (635, "4")),
    ((210, "Итого"), (405, "3"), (420, "096,10"), (635, "6")),
)


def tsv(lines=WORDS):
    return "\n".join(
        f"5\t1\t1\t1\t{i}\t{j}\t{x}\t{i * 32}\t{10 * len(word)}\t18\t91\t{word}"
        for i, words in enumerate(lines, 1)
        for j, (x, word) in enumerate(words, 1)
    )


def scan(
    layer, boxes, native="", *, lost_ink=False, marks=(), blank_word=None, paper=255
):
    if boxes is None:
        boxes = tsv(
            [(m.start() * 10, m[0]) for m in re.finditer(r"\S+", line)]
            for line in layer.splitlines()
        )
    calls = []

    def run(*args):
        if args[0] == "pdftoppm":
            if "-gray" in args:
                # Тёмные штрихи в пределах распознанных слов и линии сетки.
                data = bytearray([paper]) * (1000 * 400)
                for record in boxes.splitlines():
                    word = record.split("\t", 11)[-1].strip()
                    if not word or word == blank_word:
                        continue
                    x, y = map(int, record.split("\t")[6:8])
                    data[y * 1000 + x] = 0
                data[88000:88900] = bytes(900)
                data[730::1000] = bytes(400)
                for x, y, width, height, gray in marks:
                    for j in range(y, y + height):
                        data[j * 1000 + x : j * 1000 + x + width] = (
                            bytes([gray]) * width
                        )
                if lost_ink:
                    for y in range(237, 253):
                        data[y * 1000 + 51 : y * 1000 + 63] = bytes([176]) * 12
                Path(args[-1]).with_suffix(".pgm").write_bytes(
                    b"P5\n1000 400\n255\n" + data
                )
                return ""
            Path(args[-1]).with_suffix(".png").write_bytes(b"scan")
            return ""
        if args[0] != "tesseract":
            raise AssertionError(args)
        calls.append(args)
        if "tsv" in args:
            if args[2] == "stdout":
                return boxes
            Path(args[2]).with_suffix(".txt").write_text(layer)
            Path(args[2]).with_suffix(".tsv").write_text(boxes)
            return ""
        return layer

    doc = Document("budget", "Ведомость", [], raster_pages={1})
    with TemporaryDirectory() as work:
        path = Path(work) / "sheet.pdf"
        doc.fragments = list(pdf_fragments(doc, [native], path, run, None, False))
    if len(calls) != 1:
        raise AssertionError("Ожидался один запуск Tesseract")
    return doc


class OcrLayoutTests(unittest.TestCase):
    def test_shifted_antialiasing_at_both_sides_of_heading(self):
        paper = 235
        left, label = WORDS[1][0]
        right = left + 10 * len(label)
        for x, direction, y, step in ((left - 3, 1, 63, 1), (right + 2, -1, 79, -1)):
            # На конце вертикальной кромки ядро штриха находится
            # на соседней строке растра, включая край рамки слова.
            marks = [
                (x + direction * offset, y + step * row, 1, 1, paper - contrast)
                for row, ramp in enumerate(((2, 2, 4, 8), (2, 7, 24, 58)))
                for offset, contrast in enumerate(ramp)
            ]
            for missing in (False, True):
                with self.subTest(direction=direction, missing=missing):
                    doc = scan(LAYER, tsv(), marks=marks, lost_ink=missing, paper=paper)
                    result = Result({"budget": doc})
                    check_budget(result, doc)
                    self.assertEqual(result.checks["budget_product"], {"passed": 2})
                    state = "manual" if missing else "passed"
                    self.assertEqual(result.checks["budget_total"], {state: 1})

    def test_single_pixel_on_digit_curve_and_horizontal_stroke(self):
        left = WORDS[3][2][0]
        for step in (1, -1):
            curve = [
                (left - 1, 135, 1, 1, 182),
                (left, 135, 1, 1, 196),
                (left - 1, 135 + step, 1, 1, 132),
                (left, 135 + step, 1, 1, 45),
            ]
            for sign in (
                [],
                [(left - 3, 135, 2, 1, 182)],
                [(left - 9, 135, 8, 1, 254)],
            ):
                with self.subTest(step=step, sign=sign):
                    doc = scan(LAYER, tsv(), marks=curve + sign)
                    result = Result({"budget": doc})
                    check_budget(result, doc)
                    products = {"passed": 1, "manual": 1} if sign else {"passed": 2}
                    self.assertEqual(result.checks["budget_product"], products)
                    state = "manual" if sign else "passed"
                    self.assertEqual(result.checks["budget_total"], {state: 1})

    def test_detached_vertical_fringe_by_header_and_price(self):
        page = (
            "Часы      Наименование       Цена       Сумма\n"
            "6         Брошюровка         172        1032\n"
            "3         Перфорация         217        651\n"
            "9         Итого                         1683"
        )
        left = page.index("Цена") * 10
        right = left + len("Цена") * 10
        for paper, delta in ((255, 1), (219, 2), (152, 1)):
            marks = [
                (left, 33, 2, 15, 23),
                (left - 3, 35, 1, 10, paper - delta),
                (right - 2, 34, 2, 12, 41),
                (right + 2, 37, 1, 7, paper - delta),
                (left + 1, 65, 2, 16, 19),
                (left - 2, 69, 1, 8, paper - delta),
                # У изгиба цифры контраст нарастает сверху вниз.
                (left - 2, 65, 3, 1, paper - 1),
                (left - 2, 66, 1, 1, paper - 3),
                (left - 1, 66, 1, 1, paper - 9),
                (left, 66, 1, 1, 27),
            ]
            for missing in (False, True):
                with self.subTest(paper=paper, missing=missing):
                    doc = scan(page, None, marks=marks, paper=paper, lost_ink=missing)
                    result = Result({"budget": doc})
                    budget = check_budget(result, doc)
                    self.assertEqual(result.checks["budget_product"], {"passed": 2})
                    state = "manual" if missing else "passed"
                    self.assertEqual(result.checks["budget_total"], {state: 1})
                    self.assertEqual(budget.total_hours is None, missing)

    def test_faint_strokes_beside_numeric_word_still_dispute_the_row(self):
        left = WORDS[3][2][0]
        for paper, delta in ((255, -1), (191, -1), (191, 1)):
            faint = paper + delta
            edge = (left + 1, 129, 2, 16, 16)
            vertical = (left - 3, 131, 1, 11, faint)
            for strokes in (
                [(left - 3, 136, 2, 1, faint)],
                [(left, 129, 1, 16, 16), (left - 3, 136, 2, 1, faint)],
                [(left, 129, 1, 16, 16), (left - 2, 136, 2, 1, faint)],
                [vertical, (left - 6, 136, 6, 1, faint)],
                [vertical, (left - 5, 141, 4, 1, faint)],
                # У пропавшей цифры даже ближайший к слову штрих
                # той же яркости, что и у каймы.
                [
                    vertical,
                    (left - 8, 131, 6, 1, faint),
                    (left - 8, 131, 1, 11, faint),
                    (left - 8, 141, 6, 1, faint),
                ],
                [(left - 3, 131, 2, 11, faint)],
                [(left - 10, 131, 1, 11, faint)],
                [(left - 3, 131, 1, 11, paper // 2)],
            ):
                with self.subTest(paper=paper, strokes=strokes):
                    doc = scan(LAYER, tsv(), marks=[edge, *strokes], paper=paper)
                    result = Result({"budget": doc})
                    budget = check_budget(result, doc)
                    self.assertEqual(
                        result.checks["budget_product"], {"passed": 1, "manual": 1}
                    )
                    self.assertFalse(budget.entries[1].amount)
                    self.assertEqual(result.checks["budget_total"], {"manual": 1})

    def test_tinted_paper_is_not_a_grid(self):
        for background in (252, 243):
            for missing in (True, False):
                with self.subTest(background=background, missing=missing):
                    doc = scan(LAYER, tsv(), lost_ink=missing, paper=background)
                    result = Result({"budget": doc})
                    check_budget(result, doc)
                    self.assertEqual(result.checks["budget_product"], {"passed": 2})
                    state = "manual" if missing else "passed"
                    self.assertEqual(result.checks["budget_total"], {state: 1})
        # На более тёмной подложке только части страницы тоже есть строка.
        stripe = [(0, 199, 1000, 80, 251)]
        doc = scan(LAYER, tsv(), lost_ink=True, marks=stripe)
        self.assertTrue(read_budget(doc).total.issue)

    def test_changed_heading_precedes_any_local_row_exclusions(self):
        native = (
            "Работа        Тариф     Часы     Сумма\n"
            "Фальцовка     270       3        810\n"
            "Склейка       218       5        1090\n"
            "Итого                            1900"
        )
        altered = native.replace("Тариф     Часы", "Сумма     Часы").replace(
            "Часы     Сумма", "Часы     Тариф"
        )
        for value in ("1090", "1080"):
            doc = scan(altered.replace("1090", value), None, native)
            self.assertFalse(read_budget(doc).entries)
            self.assertTrue(read_budget(doc).total.issue)

    def test_numeric_preamble_blocks_aggregate_only(self):
        body = (
            "Работа       Часы     Тариф     Сумма\n"
            "Резка        2        150       300\n"
            "Сборка       4        120       480"
        )
        for prefix, total in (
            ("Добавить к итогу 250 руб. за доставку", "1030"),
            ("Добавить к итогу 250 руб. за доставку", "780"),
            ("Вывоз тары 63", "780"),
            ("1 236,45", "2016,45"),
            ("93,50 за упаковку", ""),
            ("К заказу № 65 дополнительно 83", "863"),
            ("№ 38 руб.", "780"),
            ("№ 54 EUR", "780"),
            ("№ 54 EUR от 04.03.2025", "780"),
            ("Возмещение 452,50", "780"),
        ):
            with self.subTest(prefix=prefix, total=total):
                page = f"{prefix}\n{body}"
                if total:
                    page += f"\nИтого                           {total}"
                doc = scan(page, None)
                result = Result({"budget": doc})
                budget = check_budget(result, doc)
                self.assertEqual(result.checks["budget_product"], {"passed": 2})
                self.assertEqual(result.checks["budget_total"], {"manual": 1})
                self.assertIsNone(budget.total_hours)
                self.assertIn("budget:p1:r1", budget.total.refs)
                warning = next(
                    f for f in result.findings if f["code"] == "budget_total"
                )
                self.assertIn("budget:p1:r1", warning["sources"])
                self.assertEqual(doc.unverified_raster_pages, {1})
                self.assertEqual(
                    [calc["sources"] for calc in result.calculations],
                    [[f"budget:p1:r{i}:{col}{i}" for col in "BCD"] for i in (3, 4)],
                )
                rows = pdf_table_rows(page, "budget", 1, ocr=True)
                direct = read_budget(Document("budget", "Лист", rows))
                self.assertTrue(direct.total.issue)

    def test_date_and_explicit_reference_are_not_operands(self):
        for prefix in (
            "Калькуляция № 48",
            "Дата: 17.11.2025",
            "Заказ № 312 от 09.08.2026",
            "№ 39\n2026-03-19",
        ):
            with self.subTest(prefix=prefix):
                page = (
                    f"{prefix}\n"
                    "Наименование   Часы     Цена     Сумма\n"
                    "Крепеж         8        124      992\n"
                    "Зажим          5        143      715\n"
                    "Всего          13                1707"
                )
                doc = scan(page, None)
                result = Result({"budget": doc})
                budget = check_budget(result, doc)
                self.assertEqual(result.checks["budget_product"], {"passed": 2})
                self.assertEqual(result.checks["budget_total"], {"passed": 1})
                self.assertTrue(budget.total_hours)
                self.assertFalse(doc.unverified_raster_pages)

    def test_unassigned_numeric_prefix_before_header_never_confirms_a_subset(self):
        table = (
            "Наименование   Часы     Цена    Сумма\n"
            "Обмер          9        131     1179\n"
            "Итого                           1179"
        )
        for separator in ("|", "¦", "\t", "   "):
            earlier = separator.join(("Шлифовка", "3", "168", "504"))
            doc = scan(earlier + "\n" + table, None)
            self.assertTrue(read_budget(doc).total.issue)

    def test_unreadable_final_field_keeps_independent_calculations(self):
        for tail in ("1 041 7", "1041 Р", "1041 +"):
            with self.subTest(tail=tail):
                table = (
                    "Работа           Часы     Тариф     Сумма\n"
                    "Запрессовка      8        132       1041\n"
                    f"Итого                               {tail}"
                )
                doc = scan(table, None)
                result = Result({"budget": doc})
                budget = check_budget(result, doc)
                self.assertEqual(result.checks["budget_product"], {"failed": 1})
                self.assertEqual(result.checks["budget_total"], {"manual": 1})
                self.assertIn("budget:p1:r3", budget.total.refs)

    def test_low_confidence_digit_group_is_not_used_even_when_consistent(self):
        boxes = tsv().replace("\t91\t345,60", "\t29.5\t345,60")
        doc = scan(LAYER, boxes)
        result = Result({"budget": doc})
        budget = check_budget(result, doc)
        self.assertEqual(result.checks["budget_product"], {"passed": 1, "manual": 1})
        self.assertEqual(result.checks["budget_total"], {"manual": 1})
        self.assertIsNone(budget.entries[1].amount.value)

    def test_detached_trailing_glyph_is_not_a_confirmed_digit(self):
        table = (
            "Работа          Часы    Цена    Сумма\n"
            "Закалка         4       828     3312\n"
            "Ковка           7       141     987\n"
            "Итого                           4299"
        )
        for starts, disputed in (((0, 10, 20, 30), False), ((0, 8, 16, 34), True)):
            marks = [(320 + x, 64, 6, 18, 30) for x in starts]
            doc = scan(table, None, marks=marks)
            result = Result({"budget": doc})
            budget = check_budget(result, doc)
            self.assertEqual(bool(budget.entries[0].amount), not disputed)
            self.assertTrue(budget.entries[1].amount)
            self.assertEqual(bool(budget.total), not disputed)

    def test_explicit_signed_field_keeps_its_neighbours_without_coercion(self):
        for value in ("+370", "−370", "-370", "370 Р"):
            table = (
                "Работа       Часы       Цена       Сумма\n"
                f"Гибка        2          185        {value}\n"
                "Мойка        9          125        1125\n"
                "Итого                              1495"
            )
            doc = scan(table, None)
            result = Result({"budget": doc})
            budget = check_budget(result, doc)
            self.assertEqual(
                result.checks["budget_product"], {"manual": 1, "passed": 1}
            )
            self.assertFalse(budget.entries[0].amount)
            cell = budget.entries[0].amount_cell
            if cell is None:
                self.fail("Потеряна исходная ячейка суммы")
            self.assertEqual(cell.text, value)
            self.assertFalse(budget.total)

    def test_note_marker_without_colon_is_not_an_expense(self):
        for punctuation in ("", " —", ".", ":", ",", " –"):
            with self.subTest(punctuation=punctuation):
                page = (
                    "|Сумма|Вид работ|Часы|Тариф|\n"
                    "|924|Крой|4|231|\n"
                    f"|352|Примечание{punctuation} данные подрядчика|2|176|\n"
                    "|924|Итого|4||"
                )
                doc = scan(page, None)
                result = Result({"budget": doc})
                budget = check_budget(result, doc)
                self.assertEqual([e.name for e in budget.entries], ["Крой"])
                self.assertEqual(result.checks["budget_total"], {"manual": 1})
                self.assertIsNone(budget.total_hours)
                refs = next(
                    f["sources"] for f in result.findings if f["code"] == "budget_total"
                )
                self.assertTrue({"budget:p1:r3", "budget:p1:r3:A3"} <= set(refs))
        page = page.replace("Примечание – данные подрядчика", "Печать примечаний")
        self.assertEqual(len(read_budget(scan(page, None)).entries), 2)

    def test_unread_sign_disputes_one_row_even_if_product_matches(self):
        for mark in (
            [(388, 138, 12, 1, 254)],
            [(403, 138, 2, 1, 252)],
            [(612, 137, 13, 2, 198), (618, 132, 2, 12, 198)],
            [(15, 137, 13, 2, 167)],
        ):
            with self.subTest(mark=mark):
                doc = scan(LAYER, tsv(), marks=mark)
                result = Result({"budget": doc})
                budget = check_budget(result, doc)
                self.assertEqual(
                    result.checks["budget_product"], {"manual": 1, "passed": 1}
                )
                self.assertEqual(result.checks["budget_total"], {"manual": 1})
                self.assertIsNone(budget.total_hours)
                self.assertFalse(budget.entries[1].amount)
                self.assertEqual(budget.entries[1].row.text, LAYER.splitlines()[4])
                refs = next(
                    f["sources"]
                    for f in result.findings
                    if f["code"] == "budget_product"
                )
                self.assertTrue(
                    {
                        "budget:p1:r5",
                        "budget:p1:r5:A5",
                        "budget:p1:r5:C5",
                        "budget:p1:r5:D5",
                    }
                    <= set(refs)
                )
                self.assertEqual(
                    len(
                        [
                            c
                            for c in result.calculations
                            if c["code"] == "budget_product"
                        ]
                    ),
                    1,
                )

    def test_light_prefix_inside_a_number_box_is_not_a_digit(self):
        boxes = tsv().replace("\t405\t128\t60\t", "\t386\t128\t79\t")
        # Смещённая рамка охватывает и бледную черту, и основные штрихи.
        doc = scan(
            LAYER,
            boxes,
            marks=[
                (386, 128, 1, 1, 255),
                (387, 138, 12, 1, 233),
                (405, 130, 55, 14, 33),
            ],
        )
        budget = read_budget(doc)
        self.assertTrue(budget.entries[0].amount)
        self.assertFalse(budget.entries[1].amount)
        self.assertTrue(budget.total.issue)

    def test_price_box_rejects_horizontal_prefix_of_either_contrast(self):
        boxes = tsv().replace("\t30\t128\t50\t", "\t10\t128\t70\t")
        for paper in (163, 232):
            for delta in (-1, 0, 1):
                with self.subTest(paper=paper, delta=delta):
                    doc = scan(
                        LAYER,
                        boxes,
                        marks=[
                            (10, 128, 1, 1, paper),
                            (13, 135, 9, 1, paper + delta),
                            (30, 129, 48, 16, 28),
                        ],
                        paper=paper,
                    )
                    result = Result({"budget": doc})
                    budget = check_budget(result, doc)
                    self.assertTrue(budget.entries[0].price)
                    self.assertEqual(bool(budget.entries[1].price), delta == 0)
                    products = {"passed": 1, "manual": 1} if delta else {"passed": 2}
                    self.assertEqual(result.checks["budget_product"], products)
                    state = "manual" if delta else "passed"
                    self.assertEqual(result.checks["budget_total"], {state: 1})

    def test_decorative_dash_and_isolated_light_specks_do_not_erase_evidence(self):
        # Вертикальная светлая кайма рядом с правым краем слова «Обдув».
        halo = [
            (259 + i, 130, 1, 11, shade) for i, shade in enumerate((48, 155, 248, 253))
        ]
        for blank_word, marks in (
            ("—", []),
            (None, [(395, 135, 1, 1, 254)]),
            (None, halo),
        ):
            with self.subTest(blank_word=blank_word, marks=marks):
                doc = scan(LAYER, tsv(), blank_word=blank_word, marks=marks)
                result = Result({"budget": doc})
                check_budget(result, doc)
                self.assertEqual(result.checks["budget_product"], {"passed": 2})
                self.assertEqual(result.checks["budget_total"], {"passed": 1})
        doc = scan(LAYER, tsv(), blank_word="345,60")
        result = Result({"budget": doc})
        check_budget(result, doc)
        self.assertEqual(result.checks["budget_product"], {"manual": 1, "passed": 1})
        self.assertEqual(result.checks["budget_total"], {"manual": 1})

    def test_unrecognized_ink_invalidates_agreeing_and_disagreeing_totals(self):
        for value in ("3 096,10", "4 015,60"):
            page = LAYER.replace("3 096,10", value)
            boxes = (
                tsv().replace("\t3\n", "\t4\n").replace("096,10", "015,60")
                if value.startswith("4")
                else tsv()
            )
            doc = scan(page, boxes, lost_ink=True)
            result = Result({"budget": doc})
            budget = check_budget(result, doc)
            self.assertEqual(result.checks["budget_product"], {"passed": 2})
            self.assertEqual(result.checks["budget_total"], {"manual": 1})
            self.assertIn("полнот", budget.total.issue)
            self.assertIsNone(budget.total_hours)

    def test_incomplete_page_blocks_only_aggregate_claims(self):
        body = (
            "Работа            Часы     Цена     Сумма\n"
            "Наладка           5        320      1600"
        )
        for caption in (
            "",
            "\nИтого             5                 1600",
            "\nИтого             9                 2880",
        ):
            for page in (2, 3):
                with self.subTest(page=page, caption=caption):
                    rows = pdf_table_rows(body + caption, "budget", 2, ocr=True)
                    extra = Fragment("budget:3:1", "стр. 3", "Продолжение", page=3)
                    doc = Document(
                        "budget", "Лист", [*rows, extra], unverified_raster_pages={page}
                    )
                    result = Result({"budget": doc})
                    budget = check_budget(result, doc)
                    self.assertEqual(result.checks["budget_product"], {"passed": 1})
                    self.assertEqual(result.checks["budget_total"], {"manual": 1})
                    self.assertIsNone(budget.total_hours)
                    self.assertIn("полнот", budget.total.issue)
                    self.assertIn(
                        rows[0].id if page == 2 else extra.id, budget.total.refs
                    )

    def test_tsv_whitespace_does_not_change_rows_or_source_addresses(self):
        baseline = scan(LAYER, tsv()).fragments
        self.assertTrue(any(f.cells for f in baseline))
        rule = "5\t1\t7\t1\t1\t1\t12\t87\t721\t3\t90\t"
        word = "5\t1\t1\t1\t3\t8\t176\t96\t11\t17\t90\t"
        for blank in ("", " ", "\t", "\u00a0\u2009"):
            with self.subTest(blank=blank):
                boxes = tsv().replace(
                    "\n5\t1\t1\t1\t3\t1\t",
                    f"\n{rule}{blank}\n{word}{blank}\n5\t1\t1\t1\t3\t1\t",
                )
                self.assertEqual(scan(LAYER, boxes).fragments, baseline)

    def test_tsv_signs_and_missing_words_cannot_be_treated_as_space(self):
        rule = "\n5\t1\t8\t1\t2\t1\t7\t91\t735\t6\t92\t"
        for token in ("−", "-", "|", "₽", "0", "в", "  + ", "\u200b"):
            with self.subTest(token=token):
                doc = scan(LAYER, tsv() + rule + token)
                self.assertFalse(read_budget(doc).entries)
        for lost in ("Обдув", "375,25", "—"):
            with self.subTest(lost=lost):
                doc = scan(LAYER, tsv().replace(lost, " ") + rule + " ")
                self.assertTrue(read_budget(doc).total.issue)

    def test_only_text_column_with_three_explicit_numeric_roles(self):
        layer = (
            "Ведомость материалов для переплётной мастерской\n\n"
            "Сумма, руб.      Материал основы       Тариф      Количество\n"
            "1 596,00         Полотно льняное       228,00     7\n"
            "1 815,00         Картон плотный        302,50     6\n"
            "3 411,00         Итого"
        )
        doc = scan(layer, None)
        result = Result({"budget": doc})
        budget = check_budget(result, doc)
        self.assertEqual(
            [e.name for e in budget.entries], ["Полотно льняное", "Картон плотный"]
        )
        if budget.title is None:
            self.fail("Потеряна строка заголовков")
        self.assertEqual(budget.title.cells[1].text, "Материал основы")
        self.assertEqual(budget.total.refs, ("budget:p1:r6:A6",))
        self.assertEqual(result.checks["budget_product"], {"passed": 2})
        self.assertEqual(result.checks["budget_total"], {"passed": 1})
        for old, new in (
            ("Материал основы", "Материал  Группа"),
            ("Материал основы", "Цена"),
            ("Материал основы", "Комментарий"),
            ("Материал основы", "Ед. измерения"),
            ("Материал основы", "Валюта"),
            ("Материал основы", "Стоимость USD"),
            ("Тариф", "Доля"),
            ("Количество", "Часы Цена"),
            ("Количество", "шт."),
            ("302,50", "      "),
            ("Полотно льняное", "123"),
            ("Итого", "Подытог"),
        ):
            with self.subTest(old=old, new=new):
                bad = read_budget(scan(layer.replace(old, new), None))
                self.assertTrue(bad.total.issue or bad.issues)

    def test_explanation_requires_a_finished_table_and_has_no_financial_data(self):
        table = (
            "Работа            Часы     Цена     Сумма\n"
            "Формовка          3        245      735\n"
            "Итого                               735"
        )
        note = "Для передачи изделий мастерская заполняет сопроводительный журнал."
        doc = scan(table + "\n\n" + note, None)
        self.assertIn(note, [row.text for row in doc.fragments if not row.cells])
        self.assertEqual(read_budget(doc).total.refs, ("budget:p1:r3:D3",))
        for tail in (
            "Дополнительное покрытие",
            "Суммы приведены в тысячах российских рублей.",
            "Валюта расчёта теперь определяется соглашением сторон.",
            "Все значения в ведомости выражены в швейцарских франках.",
            "Единицы измерения изменены после согласования заявки.",
            "В том числе НДС",
            "Льготные скидки применяются ко всем позициям ведомости.",
            "Условия учитывают также НДС и сопутствующие расходы.",
            "Мастерская отдельно оплачивает налоги по месту работы.",
            "При передаче начисляется скидка по условиям договора.",
            "Подытог по подготовительной части проекта.",
            "Применяется поправочный коэффициент, равный 3.",
            "Обработка         8        200      1600",
            note + "\nУпаковка          2        364      728",
        ):
            with self.subTest(tail=tail):
                budget = read_budget(scan(table + "\n" + tail, None))
                self.assertTrue(budget.total.issue)
                self.assertFalse(budget.entries)
        middle = table.replace("Итого", note + "\nИтого")
        self.assertTrue(read_budget(scan(middle, None)).total.issue)

    def test_positions_recover_reordered_fields_and_preserve_sources(self):
        for amount in ("345,60", "348,90"):
            with self.subTest(amount=amount):
                layer = LAYER.replace("345,60", amount)
                doc = scan(layer, tsv().replace("345,60", amount))
                result = Result({"budget": doc})
                budget = check_budget(result, doc)
                self.assertEqual(len(budget.entries), 2)
                self.assertFalse(budget.issues)
                first, second = budget.entries
                self.assertEqual(first.row.text, layer.splitlines()[3])
                self.assertEqual(first.row.cells[0].text, "1 375,25")
                self.assertTrue(first.row.cells[0].ocr)
                self.assertEqual(first.price.refs, ("budget:p1:r4:A4",))
                self.assertEqual(first.quantity.refs, ("budget:p1:r4:D4",))
                self.assertEqual(second.amount.refs, ("budget:p1:r5:C5",))
                self.assertEqual(str(second.amount.value), amount.replace(",", "."))
                self.assertEqual(str(budget.total.value), "3096.10")
                self.assertEqual(budget.total.refs, ("budget:p1:r6:C6",))
                if budget.total_hours is None:
                    self.fail("Не прочитан итог часов")
                self.assertEqual(str(budget.total_hours.value), "6")
                if amount == "345,60":
                    self.assertEqual(result.checks["budget_product"], {"passed": 2})
                    self.assertEqual(result.checks["budget_total"], {"passed": 1})
                else:
                    findings = {f["code"]: f["sources"] for f in result.findings}
                    self.assertEqual(
                        findings["budget_total"],
                        ["budget:p1:r4:C4", "budget:p1:r5:C5", "budget:p1:r6:C6"],
                    )
                    self.assertEqual(
                        findings["budget_product"],
                        ["budget:p1:r5:D5", "budget:p1:r5:A5", "budget:p1:r5:C5"],
                    )

    def test_native_duplicate_is_filtered_only_from_paragraphs(self):
        middle = "Гравировка    2       377      754"
        layer = (
            "Работа        Часы    Цена     Сумма\n"
            "Разметка      4       560      2 240\n"
            f"{middle}\nИтого                          2 994"
        )
        doc = scan(layer, None, middle)
        paragraphs = "\n".join(f.text for f in doc.fragments if not f.cells)
        self.assertEqual(paragraphs.count("Гравировка"), 1)
        result = Result({"budget": doc})
        budget = check_budget(result, doc)
        self.assertEqual(len(budget.entries), 2)
        self.assertEqual(result.checks["budget_total"], {"passed": 1})

    def test_signed_native_values_cannot_be_substituted_by_unsigned_ocr(self):
        table = (
            "Работа          Часы    Цена    Сумма\n"
            "Упаковка        8       155     1240\n"
            "Полировка       2       460     920\n"
            "Итого                           2160"
        )
        for original in ("Полировка 2 −460 −920", "Полировка 2 460 92,0"):
            with self.subTest(original=original):
                doc = scan(table, None, original)
                self.assertIn(original, [part.text for part in doc.fragments])
                self.assertIn(
                    "Полировка",
                    " ".join(part.text for part in doc.fragments if part.ocr),
                )
                budget = read_budget(doc)
                self.assertTrue(budget.total.issue)
                self.assertEqual([e.name for e in budget.entries], ["Упаковка"])
        incomplete = table.replace("Полировка       2       460     920\n", "")
        detected = read_budget(scan(table, None, incomplete))
        self.assertTrue(detected.total.issue)
        self.assertEqual(len(detected.entries), 2)
        self.assertEqual(detected.entries[1].amount.refs, ("budget:p1:r3:D3",))
        same = read_budget(scan(table, None, table))
        self.assertEqual(str(same.total.value), "2160.00")
        reverse = read_budget(
            scan(table.replace("460     920", "−460    −920"), None, table)
        )
        self.assertTrue(reverse.total.issue)
        self.assertNotIn("Полировка", [e.name for e in reverse.entries])
        changed_roles = table.replace("Часы    Цена", "Цена    Часы")
        self.assertFalse(read_budget(scan(changed_roles, None, table)).entries)

    def test_conflicting_names_are_never_resolved_by_matching_numbers(self):
        table = (
            "Работа          Часы    Цена    Сумма\n"
            "Патинирование   6       125     750\n"
            "Патинирование   4       225     900\n"
            "Пайка           5       150     750\n"
            "Итого                           2400"
        )
        doc = scan(table, None, "Патинирование 6 −125 −750")
        budget = read_budget(doc)
        self.assertEqual([e.name for e in budget.entries], ["Пайка"])
        self.assertIn("budget:1:1", budget.total.refs)
        self.assertIn("budget:1:2", budget.total.refs)
        self.assertTrue(budget.total.issue)
        self.assertFalse(read_budget(scan(table, None, "6 −125 −750")).entries)

    def test_service_text_never_enters_costs_but_a_dimension_is_part_of_a_name(self):
        base = (
            "|Часы|Тариф|Работа|Сумма|\n"
            "|3|742 руб.|Окантовка 28 см|2224|\n"
            "|||Итого|2224|"
        )
        doc = scan(base, None)
        result = Result({"budget": doc})
        check_budget(result, doc)
        self.assertEqual(result.checks["budget_product"], {"failed": 1})
        self.assertEqual(
            result.findings[0]["sources"],
            ["budget:p1:r2:A2", "budget:p1:r2:B2", "budget:p1:r2:D2"],
        )
        for label in ("Справочно: резерв", "Примечание: смежная смета"):
            with self.subTest(label=label):
                page = base.replace("|||Итого", f"|6|212|{label}|1272|\n|||Итого")
                budget = read_budget(scan(page, None))
                self.assertTrue(budget.total.issue)
                self.assertEqual([e.name for e in budget.entries], ["Окантовка 28 см"])
        for price in ("−742 руб.", "742 тыс. руб.", "742 EUR", "742 23 руб."):
            with self.subTest(price=price):
                self.assertTrue(
                    read_budget(scan(base.replace("742 руб.", price), None)).total.issue
                )

    def test_delimited_layout_and_scaled_amounts(self):
        layer = (
            "|№|Наименование|Тариф|Ед. изм.|Количество|Сумма|\n"
            "|7|Усадка|135|м|4|540|\n"
            "||Итого||||540|"
        )
        self.assertEqual(len(read_budget(scan(layer, None)).entries), 1)
        scaled = scan("Суммы указаны в тыс. руб.\n" + layer, None)
        self.assertTrue(read_budget(scaled).total.issue)

    def test_wrong_boxes_or_missing_second_read_never_confirm_a_subset(self):
        for boxes in (
            None,
            "",
            tsv().replace("345,60", "345,80"),
            tsv().replace("\t405\t128", "\t585\t128"),
            tsv().replace("\t420\t96", "\t451\t96"),
            tsv().replace("\t405\t160", "\t30\t160"),
            tsv(WORDS[:-2] + WORDS[-1:]),
        ):
            with self.subTest(boxes=boxes):
                doc = scan(LAYER, boxes)
                self.assertIn("Обдув", " ".join(f.text for f in doc.fragments))
                self.assertTrue(read_budget(doc).total.issue)
                self.assertFalse(read_budget(doc).entries)

    def test_separate_blocks_need_common_baselines_and_original_references(self):
        layer = (
            "Наименование   Часы Тариф\nРезка 7 147\nПолировка 3 318\nИтого"
            "\n\nСумма\n1 029\n954\n1 983"
        )
        left = (
            ((15, "Наименование"), (225, "Часы"), (355, "Тариф")),
            ((15, "Резка"), (225, "7"), (355, "147")),
            ((15, "Полировка"), (225, "3"), (355, "318")),
            ((15, "Итого"),),
        )
        right = (
            ((520, "Сумма"),),
            ((520, "1"), (543, "029")),
            ((520, "954"),),
            ((520, "1"), (543, "983")),
        )
        boxes = tsv(left) + "\n" + tsv(right).replace("5\t1\t1\t1\t", "5\t1\t2\t1\t")
        budget = read_budget(scan(layer, boxes))
        self.assertEqual(len(budget.entries), 2)
        amount = budget.entries[0].amount_cell
        if amount is None:
            self.fail("Потеряна исходная ячейка суммы")
        self.assertEqual((amount.id, amount.text), ("budget:p1:r2:D2", "1 029"))
        self.assertIn("строка OCR 7", amount.location)
        self.assertEqual(str(budget.total.value), "1983.00")
        displaced = boxes.replace("\t520\t96\t", "\t520\t80\t")
        self.assertTrue(read_budget(scan(layer, displaced)).total.issue)

    def test_spurious_heading_separators_and_spacing(self):
        layer = (
            "Вид   работ      ¦  Часы      |  Тариф       _    Сумма\n"
            "Настил              3            84,20            252,60\n"
            "Итого                                             252,60"
        )
        rows = pdf_table_rows(layer, "budget", 9, ocr=True)
        budget = read_budget(Document("budget", "Расходы", rows))
        self.assertEqual(len(budget.entries), 1)
        self.assertEqual(budget.total.refs, ("budget:p9:r3:D3",))
        self.assertEqual(rows[0].text, layer.splitlines()[0])
        self.assertEqual(rows[1].cells[2].location, "стр. 9, строка 2, столбец 3")

    def test_incomplete_or_extra_data_and_ambiguous_numbers_stay_manual(self):
        for line in (
            "Литьё         2                     742",
            "Литьё         2        371",
            "Литьё         2        −371         742",
            "Литьё         2        371          -742",
            "Литьё         2  4     371          742",
            "Литьё         2        371  3       742",
            "Литьё         2        371,000      742",
            "Литьё         2        1  371       742",
            "Литьё         2        371          742      2",
            "Литьё         2        371          742 742  3",
            "Литьё         2        371          742,0 742",
            "Литьё         2        371 742",
            "Литьё 2 371 742",
            "Литьё -       2        371          742",
        ):
            with self.subTest(line=line):
                text = (
                    "Задача        Часы     Цена         Сумма\n"
                    "Обжиг         3        125          375\n"
                    f"{line}\nИтого                               375"
                )
                budget = read_budget(
                    Document(
                        "budget", "Смета", pdf_table_rows(text, "budget", 1, ocr=True)
                    )
                )
                self.assertTrue(budget.total.issue)
                self.assertFalse(budget.entries)

    def test_repeated_and_unknown_headers_cannot_move_values(self):
        for title in (
            "Работа | Часы | Тариф | Тариф | Сумма",
            "Работа | Часы | Тариф | Доля | Сумма",
            "Работа | Часы | Тариф | Сумма | Сумма",
        ):
            with self.subTest(title=title):
                layer = f"{title}\nРетушь | 6 | 83 | 84 | 498\nИтого | | | | 498"
                self.assertFalse(pdf_table_rows(layer, "budget", 3, ocr=True))
