import json
from unittest import TestCase
from unittest.mock import patch

from auditor.documents import Document, DocumentError
from auditor.grid_recovery import (
    Reading,
    _label,
    _lexeme,
    _number,
    _recheck,
    _references,
    read_semantic_grid,
)
from auditor.rules import Result, budget_operands, check_budget, run_rules
from auditor.rules_budget import read_budget
from tests.test_grid_decimal import _crop
from tests.test_rules import budget_row, text_document


def _records(text):
    return "5\t1\t1\t1\t1\t1\t1\t1\t20\t20\t94\t" + text


def _page(values):
    records = [_records("Смета")]
    for (i, j), text in values.items():
        records.append(
            f"5\t1\t1\t1\t{i}\t1\t{j * 40 + 1}\t{i * 40 + 1}\t20\t20\t95\t{text}"
        )
    return "\n".join(records)


class TestCellAgreement(TestCase):
    def test_numeric_spelling(self):
        self.assertEqual(_lexeme("1 235,50"), _lexeme("1235.50"))
        for bad in ("12 35", "1.200", "0,001", "−10", "-10", "+10", "15 %", "1 000 ₽"):
            self.assertIsNone(_lexeme(bad), bad)

    def test_separator_and_sign_cannot_disappear(self):
        a = Reading("128", 97)
        self.assertFalse(_number([a, Reading("1,28", 96)], [], ""))
        self.assertFalse(_number([a, a], [], "-128"))
        self.assertFalse(_number([a, a], [], "127"))
        self.assertFalse(_label([Reading("Итого", 98), Reading("Подытог", 98)]))

    def test_unrelated_numbers_do_not_resolve_uncertain_heads(self):
        self.assertFalse(
            read_semantic_grid(None, "Единица - тыс. руб.", "tsv", 1, None, None, None)
        )

    def table(
        self,
        rows,
        conflict=None,
        votes=(),
        *,
        page=None,
        enlarged=None,
        native=None,
        alternate=None,
        retry=None,
        boundary=None,
        page_number=1,
    ):
        cells, images, records = {}, {}, {}
        for i, row in enumerate(rows, 1):
            for j, text in enumerate(row, 1):
                key = (i, j)
                cells[key] = ((j * 40, i * 40, j * 40 + 35, i * 40 + 35), bool(text))
                if text:
                    for k in (0, 1):
                        images[k, key] = b"sample"
                        records[k, key] = _records(
                            "901" if k and key == conflict else text
                        )
        for key, text in (alternate or {}).items():
            records[1, key] = _records(text)
        extra = (
            retry
            if isinstance(retry, Exception)
            else {key: _records(text) for key, text in (retry or {}).items()}
        )
        tsv, larger = _page(page or {}), _page(enlarged) if enlarged else None
        if boundary:
            if enlarged:
                larger += "\n" + boundary
            else:
                tsv += "\n" + boundary
        with (
            patch("auditor.grid_recovery._crops", return_value=(cells, images)),
            patch("auditor.grid_recovery.grid_cells", return_value=cells),
            patch("auditor.grid_recovery._read_cells", side_effect=[records, extra]),
            patch.dict(
                "os.environ",
                {
                    "AUDIT_NUMERIC_OCR": "test" if retry is not None else "",
                    "AUDIT_GRID_RECHECK": "1",
                },
            ),
            patch("auditor.grid_recovery._single_line", return_value=True),
            patch("auditor.grid_recovery._digits", return_value=True),
        ):
            return read_semantic_grid(
                None,
                "текст",
                tsv,
                page_number,
                None,
                None,
                lambda: b"",
                votes=votes,
                native=native,
                enlarged=larger,
            )

    def scan(self, caption, last="137,06", **options):
        rows = self.table(
            [
                ["Цена", "Сумма", "Наименование", "Количество"],
                ["12,01", "36,03", "Печать", "3"],
                ["25,25", "101", "Переплёт", "4"],
                ["", last, caption, ""],
            ],
            **options,
        )
        return Document("budget", "scan.pdf", rows, pages=1, raster_pages={1})

    def test_work_caption_does_not_cover_materials_even_if_numbers_match(self):
        for caption in (
            "Стоимость работ",
            "Общая стоимость работ",
            "Итого за все работы",
            "Стоимость оказанных услуг",
            "Итоговая сумма всех услуг",
        ):
            for name in ("Наименование", "Наименование работ"):
                with self.subTest(caption=caption, name=name):
                    rows = [
                        [name, "Количество", "Цена", "Сумма"],
                        ["Материалы", "2", "30", "60"],
                        ["Монтаж", "1", "70", "70"],
                        [caption, "", "", "130"],
                    ]
                    scan = self.table(rows)
                    self.assertTrue(scan)
                    self.assertNotEqual(scan[-1].cells[0].grid_role, "grand_total")
                    sheet = [
                        budget_row(i, {k: v for k, v in zip("ABCD", row) if v})
                        for i, row in enumerate(rows, 1)
                    ]
                    for parts in (scan, sheet):
                        data = run_rules(
                            {
                                "budget": Document("budget", "Смета", parts),
                                "application": text_document(
                                    "application", "Сумма договора: 90 руб."
                                ),
                                "report": text_document("report", "Итого: 90 руб."),
                            }
                        )
                        self.assertEqual(
                            data["coverage"]["by_code"]["budget_total"], {"manual": 1}
                        )
                        self.assertEqual(data["coverage"]["confirmed"], 0)
                        self.assertFalse(
                            any(
                                c["code"] in {"contract_total", "budget_report_total"}
                                for c in data["calculations"]
                            )
                        )
                        (observation,) = data["sum_observations"]
                        self.assertEqual(observation["delta"], "0.00")

    def test_mixed_heading_vetoes_work_total_without_a_materials_keyword_in_items(self):
        for heading in (
            "Наименование работ и материалов",
            "Наименование работ и поставок",
        ):
            rows = [
                [heading, "Количество", "Цена", "Сумма"],
                ["Монтаж", "1", "100", "100"],
                ["Кабель ВВГ", "1", "50", "50"],
                ["Стоимость работ", "", "", "100"],
            ]
            sheet = [
                budget_row(i, {k: v for k, v in zip("ABCD", row) if v})
                for i, row in enumerate(rows, 1)
            ]
            scan = self.table(rows)
            rows[0][0] = "Наименование работ"
            shortened = self.table(rows, page={(1, 1): heading})
            for kind, parts in (("sheet", sheet), ("scan", scan), ("short", shortened)):
                with self.subTest(heading=heading, kind=kind):
                    if kind != "sheet":
                        self.assertEqual(parts[-1].cells[0].grid_role, "footer")
                    doc = Document("budget", "Смета", parts)
                    result = run_rules(
                        {
                            "budget": doc,
                            "application": text_document(
                                "application", "Сумма договора: 100 руб."
                            ),
                            "report": text_document("report", "Итого: 100 руб."),
                        }
                    )
                    self.assertFalse(budget_operands(read_budget(doc)))
                    self.assertEqual(
                        result["coverage"]["by_code"]["budget_total"], {"manual": 1}
                    )
                    self.assertFalse(
                        any(
                            c["code"] in {"contract_total", "budget_report_total"}
                            for c in result["calculations"]
                        )
                    )
                    (comparison,) = result["sum_observations"]
                    self.assertEqual(comparison["delta"], "-50.00")

    def test_item_context_from_any_reading_can_veto_scope(self):
        rows = [
            ["Наименование работ", "Количество", "Цена", "Сумма"],
            ["Монтаж", "1", "100", "100"],
            ["Кабель ВВГ", "1", "50", "50"],
            ["Стоимость работ", "", "", "100"],
        ]
        for i in (2, 3):
            key = i, 1
            name = rows[i - 1][0]
            full = "Материалы " + name
            for context in (
                {"page": {key: full}},
                {"enlarged": {key: full}},
                {"native": {key: (b"", Reading(name, 95), Reading(full, 90))}},
            ):
                with self.subTest(context=context):
                    parts = self.table(rows, **context)
                    self.assertEqual(parts[-1].cells[0].grid_role, "footer")
                    doc = Document("budget", "Смета", parts)
                    self.assertFalse(read_budget(doc).total)
                    checks = run_rules({"budget": doc})["coverage"]["by_code"]
                    self.assertEqual(checks["budget_total"], {"manual": 1})
                    self.assertEqual(checks["budget_product"], {"passed": 2})
        parts = self.table(rows, page={(3, 1): "Кабель (ВВГ)."})
        self.assertEqual(parts[-1].cells[0].grid_role, "grand_total")

    def test_header_units_cannot_contradict_the_rate(self):
        rows = [
            ["Наименование", "Количество", "Цена за час", "Сумма"],
            ["Монтаж", "1", "100", "100"],
            ["Печать", "1", "50", "50"],
            ["Итого", "", "", "150"],
        ]
        for context in (
            {"page": {(1, 2): "Количество, мин."}},
            {"page": {(1, 3): "руб./шт."}},
            {"enlarged": {(1, 2): "Килограммы, кг"}},
            {"native": {(1, 3): (b"", Reading("Цена за день", 90), Reading("", 0))}},
        ):
            with self.subTest(context=context):
                self.assertFalse(self.table(rows, **context))
        for page in ({}, {(1, 2): "Количество (ч.)"}, {(1, 3): "Цена, руб."}):
            with self.subTest(page=page):
                parts = self.table(rows, page=page)
                self.assertTrue(read_budget(Document("budget", "Смета", parts)).total)

    def test_consistent_work_column_or_whole_document_keeps_strict_total(self):
        for label in ("Стоимость работ", "Итого по всей смете"):
            rows = [
                ["Наименование работ", "Количество", "Цена", "Сумма"],
                ["Покраска", "2", "30", "60"],
                ["Монтаж", "1", "70", "70"],
                [label, "", "", "129"],
            ]
            doc = Document("budget", "Смета", self.table(rows))
            result = Result({"budget": doc})
            check_budget(result, doc)
            self.assertEqual(result.checks["budget_total"], {"failed": 1})
            self.assertFalse(result.sum_observations)

    def test_page_caption_can_veto_the_scope_of_a_crop(self):
        for context in (
            {"page": {(4, 3): "Итого по разделу"}},
            {"enlarged": {(4, 3): "Итого по этапу"}},
            {"page": {(4, 3): "Итого", (4, 4): "по разделу"}},
            {"page": {(4, 3): "Число изделий"}},
            {
                "native": {
                    (4, 3): (b"", Reading("Итого по разделу", 93), Reading("Итого", 98))
                }
            },
        ):
            with self.subTest(context=context):
                doc = self.scan("Итого", **context)
                self.assertNotEqual(
                    doc.fragments[-1].cells[-1].grid_role, "grand_total"
                )
                self.assertEqual(doc.fragments[-1].cells[0].number, "137.06")
                result = Result({"budget": doc})
                self.assertFalse(check_budget(result, doc).total)
                self.assertEqual(result.checks["budget_product"], {"passed": 2})
                self.assertEqual(result.checks["budget_total"], {"manual": 1})
                self.assertFalse(result.sum_observations)
        doc = self.scan("Итого:", page={(4, 3): "ИТОГО"})
        self.assertTrue(read_budget(doc).total)

    def test_decimal_fallback_cannot_override_a_conflicting_original(self):
        key = (4, 2)
        for original, allowed in (
            (("11,19", "11,19"), False),
            (("11,11", "11,19"), False),
            (("-11,11", "11,11"), False),
            (("1111", "1111"), False),
            (("11,11", "11,11"), True),
            (("", ""), True),
        ):
            with (
                self.subTest(original=original),
                patch("auditor.grid_recovery.native_decimal", return_value=None),
                patch(
                    "auditor.grid_recovery.confirm_decimal", return_value="11,11"
                ) as fallback,
            ):
                doc = self.scan(
                    "Итого",
                    "11,11",
                    page={key: "1111"},
                    enlarged={key: "11,11"},
                    native={key: (b"", *(Reading(value, 95) for value in original))},
                )
                self.assertEqual(fallback.called, allowed)
                self.assertEqual(bool(read_budget(doc).total), allowed)
                self.assertEqual(doc.fragments[-1].cells[0].disputed, not allowed)

    def test_word_or_sign_crossing_a_border_cannot_disappear(self):
        cells = {(4, 3): ((120, 160, 155, 195), True)}
        self.assertEqual(_references(cells, _page({})), {})
        for token in ("работ", "-", "−", ","):
            boundary = f"5\t1\t1\t1\t4\t2\t150\t162\t15\t12\t94\t{token}"
            with self.subTest(token=token):
                self.assertIsNone(_references(cells, boundary))
            for enlarged in (False, True):
                with self.subTest(token=token, enlarged=enlarged):
                    footer = {(4, 3): "Итого"}
                    doc = self.scan(
                        "Итого",
                        page=footer,
                        enlarged=footer if enlarged else None,
                        boundary=boundary,
                    )
                    self.assertFalse(read_budget(doc).total)

    def test_isolated_current_page_number_only_outside_grid(self):
        cells = {(4, 3): ((120, 160, 155, 195), True)}
        line = "5\t1\t1\t1\t6\t1\t125\t208\t10\t12\t94\t"
        self.assertEqual(_references(cells, line + "1"), {})
        self.assertEqual(_references(cells, line + "7", page=7), {})
        for tsv in (
            line + "8",
            line + "-7",
            line + "7\n" + line + "стр.",
            line.replace("208", "190") + "7",
        ):
            with self.subTest(tsv=tsv):
                self.assertIsNone(_references(cells, tsv, page=7))
        self.assertEqual(
            _references(cells, line.replace("208", "167") + "7", page=7),
            {(4, 3): [("7", 1)]},
        )
        for enlarged in (None, {(4, 3): "Итого"}):
            with self.subTest(enlarged=enlarged):
                doc = self.scan(
                    "Итого", enlarged=enlarged, boundary=line + "7", page_number=7
                )
                self.assertEqual(len(doc.fragments), 4)
                self.assertTrue(read_budget(doc).total)

    def test_failed_retry_blocks_pending_cells_before_decimal_recovery(self):
        key = (4, 2)
        for retry in (OSError(), DocumentError("OCR"), {}):
            with (
                self.subTest(retry=retry),
                patch(
                    "auditor.grid_recovery.native_decimal", return_value="11,11"
                ) as native,
                patch(
                    "auditor.grid_recovery.confirm_decimal", return_value="11,11"
                ) as fallback,
            ):
                doc = self.scan(
                    "Итого",
                    "11,11",
                    retry=retry,
                    page={key: "1111"},
                    enlarged={key: "11,11"},
                    native={
                        key: (_crop(1), Reading("11,11", 95), Reading("11,11", 95))
                    },
                )
                native.assert_not_called()
                fallback.assert_not_called()
                self.assertTrue(doc.fragments[-1].cells[0].disputed)
                checks = run_rules({"budget": doc})["coverage"]["by_code"]
                self.assertEqual(checks["budget_total"], {"manual": 1})
                self.assertEqual(checks["budget_product"], {"passed": 2})

    def test_alternate_ocr_can_veto_both_decimal_recoveries(self):
        key = (4, 2)
        for value in ("-11,11", "111,1", "11,19", "1111", "11.11", ""):
            for index in (0, 1):
                for original in (False, True):
                    allowed = value in ("11.11", "")
                    with (
                        self.subTest(value=value, index=index, original=original),
                        patch(
                            "auditor.grid_recovery.native_decimal", return_value="11,11"
                        ) as native,
                        patch(
                            "auditor.grid_recovery.confirm_decimal",
                            return_value="11,11",
                        ) as decimal,
                    ):
                        doc = self.scan(
                            "Итого",
                            "11,11",
                            page={key: "1111"},
                            enlarged={key: "11,11"},
                            native={
                                key: (
                                    _crop(1),
                                    Reading("11,11", 95),
                                    Reading("11,11", 95),
                                )
                            }
                            if original
                            else None,
                            retry={(index, key): value, (1 - index, key): "11,11"},
                        )
                        self.assertEqual(native.called, allowed and original)
                        self.assertEqual(decimal.called, allowed and not original)
                        self.assertEqual(bool(read_budget(doc).total), allowed)
                        self.assertEqual(
                            doc.fragments[-1].cells[0].disputed, not allowed
                        )
                        if not allowed:
                            result = run_rules({"budget": doc})
                            self.assertFalse(result["sum_observations"])
                            self.assertEqual(
                                result["coverage"]["by_code"]["budget_product"],
                                {"passed": 2},
                            )

    def test_both_images_must_support_all_numeric_marks(self):
        decimal = [Reading("11,11", 94)] * 2
        self.assertTrue(_number(decimal, [_crop(1), _crop(2)], "11,11"))
        pair = [Reading("1111", 94)] * 2
        self.assertTrue(_number(pair, [_crop(1, "1111"), _crop(2, "1111")], "1111"))
        for mark in ("-1111", "11,11", "11.11"):
            for index in (0, 1):
                with self.subTest(mark=mark, index=index):
                    images = [_crop(1, "1111"), _crop(2, "1111")]
                    images[index] = _crop(index + 1, mark)
                    self.assertFalse(_number(pair, images, "1111"))

    @patch.dict("os.environ", {"AUDIT_NUMERIC_OCR": "test", "AUDIT_GRID_RECHECK": "1"})
    def test_retry_resolves_low_confidence_but_not_a_visible_extra_mark(self):
        key = (2, 2)
        readings = {key: (Reading("1111", 50), Reading("1111", 98))}
        refs = {key: [("1111", 1)]}
        extra = {(i, key): _records("1111") for i in (0, 1)}
        for glyphs in ("1111", "-1111", "11,11"):
            for index in (0, 1):
                crops = {
                    (i, key): _crop(i + 1, glyphs if i == index else "1111")
                    for i in (0, 1)
                }
                conflicts = set()
                with (
                    self.subTest(glyphs=glyphs, index=index),
                    patch(
                        "auditor.grid_recovery._read_cells", return_value=extra
                    ) as retry,
                    patch(
                        "auditor.grid_consensus._confirm",
                        return_value=[("1111", 0.99)] * 2,
                    ) as pp,
                ):
                    result = _recheck(
                        readings, crops, refs, 1, None, None, conflicts=conflicts
                    )
                    self.assertEqual(result, {key: "1111"} if glyphs == "1111" else {})
                    self.assertEqual(key in conflicts, glyphs != "1111")
                    self.assertEqual(retry.called, glyphs == "1111")
                    self.assertEqual(pp.called, glyphs == "1111")

    def test_rejection_by_native_symbols_cannot_be_overruled_by_another_reader(self):
        key = (4, 2)
        with (
            patch("auditor.grid_recovery.native_decimal", return_value=None),
            patch(
                "auditor.grid_recovery.confirm_decimal", return_value="11,11"
            ) as fallback,
        ):
            doc = self.scan(
                "Итого",
                "11,11",
                page={key: "1111"},
                enlarged={key: "11,11"},
                native={key: (_crop(1), Reading("11,11", 95), Reading("11,11", 95))},
                retry={(i, key): "11,11" for i in (0, 1)},
            )
            fallback.assert_not_called()
            self.assertFalse(read_budget(doc).total)

    def test_header_recovery_requires_consistent_local_readings_without_votes(self):
        key = (1, 1)
        native = {key: (b"", Reading("Цена", 95), Reading("Цена", 93))}
        pages = {"page": {key: "Цена"}, "enlarged": {key: "Цена"}}
        for context in ({"native": native}, pages):
            with self.subTest(context=context):
                doc = self.scan("Итого", alternate={key: ""}, **context)
                self.assertTrue(read_budget(doc).total)
                for other in ("Количество", "Сумма", "Цена за час"):
                    self.assertFalse(
                        self.scan("Итого", alternate={key: other}, **context).fragments
                    )
        self.assertFalse(
            self.scan("Итого", alternate={key: ""}, page={key: "Цена"}).fragments
        )
        self.assertFalse(
            self.scan(
                "Итого",
                alternate={key: ""},
                native=native,
                enlarged={key: "Ставка за час"},
            ).fragments
        )
        weak = {key: (b"", Reading("Цена", 70), Reading("Цена", 72))}
        self.assertFalse(self.scan("Итого", alternate={key: ""}, native=weak).fragments)
        vote = {"roles": ["price", "amount", "name", "quantity"], "footer": "total"}
        self.assertFalse(
            self.scan(
                "Итого", alternate={key: "Часы"}, native=native, votes=[vote, vote]
            ).fragments
        )

    @patch.dict("os.environ", {"AUDIT_GRID_ENCODER": ""})
    def test_local_roles_do_not_claim_encoder_confirmation(self):
        rows = self.table(
            [
                ["Описание работ", "Число вызовов", "Цена за вызов", "Сумма"],
                ["Печать", "3", "15", "45"],
                ["Переплёт", "1", "70", "70"],
                ["Итого", "", "", "115"],
            ]
        )
        self.assertTrue(rows)
        self.assertEqual({cell.grid_method for cell in rows[0].cells}, {"local"})

    def test_numeric_comparison_is_manual_even_when_equal_and_both_votes_say_total(
        self,
    ):
        vote = {"roles": ["price", "amount", "name", "quantity"], "footer": "total"}
        caption = "Итого за подготовку выставки"
        for last, delta in (
            ("137,03", "0.00"),
            ("137,06", "0.03"),
            ("132,03", "-5.00"),
        ):
            with self.subTest(last=last):
                doc = self.scan(caption, last, votes=[vote, vote])
                budget = read_budget(doc)
                self.assertFalse(budget.total)
                self.assertFalse(budget.total.absent)
                self.assertFalse(budget_operands(budget))
                self.assertEqual(len(budget.entries), 2)
                self.assertFalse(
                    any(c.disputed for r in doc.fragments for c in r.cells)
                )
                result = Result({"budget": doc})
                check_budget(result, doc)
                data = json.loads(json.dumps(result.finish()))
                (record,) = data["sum_observations"]
                sources = [f"budget:p1:r{i}:B{i}" for i in (2, 3, 4)]
                self.assertEqual(record["scope"], "unverified")
                self.assertEqual(record["caption"], caption)
                self.assertEqual(record["caption_source"], "budget:p1:r4:C4")
                self.assertEqual(record["operands"], ["36.03", "101.00"])
                self.assertEqual(record["sources"], sources)
                self.assertEqual(record["computed"], "137.03")
                self.assertEqual(record["last_amount"], last.replace(",", "."))
                self.assertEqual(record["delta"], delta)
                self.assertEqual(data["coverage"]["confirmed"], 0)
                self.assertEqual(
                    data["coverage"]["by_code"]["budget_total"], {"manual": 1}
                )
                self.assertEqual(data["coverage"]["calculations"], 2)
                self.assertIn("budget:p1:r4", data["coverage"]["unreviewed"])
                (manual,) = data["findings"]
                self.assertEqual(manual["type"], "manual")
                self.assertNotIn("calculation", manual)
                self.assertTrue(manual["explanation"].startswith("Сумма позиций"))
                self.assertIn(f"В строке «{caption}» указано", manual["explanation"])
                self.assertNotIn("по пункту", manual["explanation"])
                self.assertCountEqual(
                    manual["sources"], [*sources, record["caption_source"]]
                )
                for text in (
                    caption,
                    "137,03",
                    last,
                    delta.replace(".", ","),
                    "все позиции",
                ):
                    self.assertIn(text, manual["explanation"])

    def test_no_contract_or_report_comparison_uses_unverified_scope(self):
        doc = self.scan("Общая стоимость работ по организации конференции")
        for report in (
            "Итого: 200 руб.",
            "Итоговая стоимость работ по договору составила 200 руб.",
        ):
            for with_contract in (False, True):
                with self.subTest(report=report, with_contract=with_contract):
                    docs = {"budget": doc, "report": text_document("report", report)}
                    if with_contract:
                        docs["application"] = text_document(
                            "application", "Сумма договора: 200 руб."
                        )
                    data = run_rules(docs)
                    self.assertEqual(len(data["sum_observations"]), 1)
                    self.assertFalse(
                        any(
                            ref.startswith("budget:p1:r4")
                            for item in [*data["calculations"], *data["findings"]]
                            if item["code"] != "budget_total"
                            for ref in item["sources"]
                        )
                    )
                    for code in ("contract_total", "budget_report_total"):
                        self.assertFalse(
                            {"passed", "failed"}
                            & data["coverage"]["by_code"].get(code, {}).keys()
                        )
                    if with_contract and report.startswith("Итого:"):
                        self.assertEqual(
                            data["coverage"]["by_code"]["report_total"], {"passed": 1}
                        )

    def test_closed_grid_with_a_free_caption_keeps_the_numbers_for_review(self):
        for caption in (
            "Подлежит возмещению заказчиком",
            "Расходы на выпуск каталога",
            "Начислено",
            "По расчёту исполнителю причитается к выплате",
            "За изготовление каталога, руб.",
        ):
            with self.subTest(caption=caption):
                doc = self.scan(caption)
                data = run_rules({"budget": doc})
                (record,) = data["sum_observations"]
                self.assertEqual(record["caption"], caption)
                self.assertEqual(record["delta"], "0.03")
                self.assertEqual(
                    data["coverage"]["by_code"]["budget_total"], {"manual": 1}
                )

    def test_footer_cannot_be_a_quantity_an_adjustment_or_an_incomplete_item(self):
        for caption in (
            "Количество экземпляров",
            "Затрачено человеко-часов",
            "Всего, шт.",
            "Масса груза, кг",
            "Вес груза",
            "Масса нетто, т",
            "Общая длина",
            "Площадь покрытия, м²",
            "Объём поставки, м³",
            "Продолжительность работ",
            "Общее время",
            "Всего дней",
            "Всего экземпляров",
            "Всего смен",
            "Всего мест",
            "Мощность, кВт",
            "Итого по мощности",
            "Всего кресел",
            "Вместимость зала",
            "Численность команды",
            "Число изделий",
            "Итого по объёму",
            "Всего услуг",
            "Размер удержания",
            "Позиция № 3",
            "Печать",
            "3. Переплёт",
        ):
            with self.subTest(caption=caption):
                result = run_rules({"budget": self.scan(caption)})
                self.assertFalse(result["sum_observations"])
                self.assertFalse(
                    any(
                        "руб." in item["explanation"] or "₽" in item["explanation"]
                        for item in result["findings"]
                        if item["code"] == "budget_total"
                    )
                )
                self.assertEqual(
                    result["coverage"]["by_code"]["budget_total"], {"manual": 1}
                )
                self.assertFalse(
                    any(
                        "последней суммы" in item["explanation"]
                        for item in result["findings"]
                        if item["code"] == "budget_total"
                    )
                )
        rows = [
            ["Наименование", "Количество", "Цена", "Сумма"],
            ["Печать", "3", "15", "45"],
            ["Переплёт", "1", "70", "70"],
            ["Упаковка", "2", "", "115"],
        ]
        self.assertFalse(self.table(rows))
        rows[-1] = ["Начислено", "", "", "115"]
        rows[1][2] = ""
        self.assertFalse(self.table(rows))

    def test_fragment_of_a_position_cannot_replace_the_final_row(self):
        doc = self.scan("Начислено")
        doc.fragments.pop()
        doc.fragments[-1].cells = doc.fragments[-1].cells[1:3]
        result = Result({"budget": doc})
        self.assertFalse(check_budget(result, doc).total)
        self.assertEqual(result.checks["budget_total"], {"manual": 1})
        self.assertFalse(result.finish()["sum_observations"])

    def test_unreadable_footer_does_not_create_an_extra_position(self):
        doc = self.scan("Начислено", conflict=(4, 2))
        result = Result({"budget": doc})
        budget = check_budget(result, doc)
        self.assertEqual(len(budget.entries), 2)
        self.assertEqual(result.checks["budget_product"], {"passed": 2})
        self.assertEqual(result.checks["budget_total"], {"manual": 1})
        self.assertFalse(result.finish()["sum_observations"])

    def test_no_total_or_observation_with_uncertain_amount_header(self):
        for caption in ("Итого по всем позициям", "Начислено"):
            with self.subTest(caption=caption):
                doc = self.scan(caption)
                doc.fragments[0].cells[1].disputed = True
                result = Result({"budget": doc})
                self.assertFalse(check_budget(result, doc).total)
                self.assertEqual(result.checks["budget_total"], {"manual": 1})
                self.assertFalse(result.finish()["sum_observations"])

    def test_votes_cannot_relabel_a_quantity_column_as_money(self):
        vote = {"roles": ["name", "quantity", "price", "amount"], "footer": "total"}
        rows = [
            ["Наименование", "Количество", "Цена", "Всего часов"],
            ["Печать", "3", "15", "45"],
            ["Переплёт", "1", "70", "70"],
            ["Итого", "", "", "115"],
        ]
        self.assertFalse(self.table(rows, votes=[vote, vote]))

    def test_last_amount_requires_complete_verified_rows_and_unique_addresses(self):
        for caption in ("Итого", "Сумма к оплате за организацию выставки"):
            for fault in ("amount", "last", "missing", "duplicate", "page"):
                with self.subTest(caption=caption, fault=fault):
                    conflict = {"amount": (3, 2), "last": (4, 2)}.get(fault)
                    doc = self.scan(caption, conflict=conflict)
                    if fault == "missing":
                        del doc.fragments[2]
                    elif fault == "duplicate":
                        doc.fragments[2].cells[1].id = doc.fragments[1].cells[1].id
                    elif fault == "page":
                        doc.unverified_raster_pages.add(1)
                    result = Result({"budget": doc})
                    budget = check_budget(result, doc)
                    self.assertFalse(budget.total)
                    self.assertEqual(result.checks["budget_total"], {"manual": 1})
                    self.assertFalse(result.finish()["sum_observations"])

    def test_adjustment_and_subtotal_do_not_produce_a_comparison(self):
        for caption in (
            "Подытог",
            "Итого по разделу",
            "Итого со скидкой",
            "Итого за вычетом аванса",
        ):
            with self.subTest(caption=caption):
                doc = self.scan(caption)
                result = Result({"budget": doc})
                self.assertFalse(check_budget(result, doc).total)
                self.assertEqual(result.checks["budget_total"], {"manual": 1})
                self.assertFalse(result.finish()["sum_observations"])

    def test_native_table_uses_the_same_manual_contract(self):
        doc = Document(
            "budget",
            "Смета.xlsx",
            [
                budget_row(
                    1, {"A": "Работа", "B": "Цена", "C": "Количество", "D": "Сумма"}
                ),
                budget_row(2, {"A": "Перевод", "B": 4, "C": 3, "D": 12}),
                budget_row(3, {"A": "Сборка", "B": 5, "C": 2, "D": 11}),
                budget_row(4, {"A": "Всего за выпуск каталога", "D": 22}),
            ],
        )
        result = Result({"budget": doc})
        check_budget(result, doc)
        (observation,) = result.finish()["sum_observations"]
        self.assertEqual(observation["computed"], "23.00")
        self.assertEqual(observation["delta"], "-1.00")
        self.assertEqual(result.checks["budget_total"], {"manual": 1})
        self.assertEqual(result.checks["budget_product"], {"passed": 1, "failed": 1})
        self.assertEqual(result.finish()["coverage"]["confirmed"], 1)

    def test_keeps_bad_arithmetic_and_real_addresses(self):
        rows = [
            ["Цена", "Сумма", "Наименование", "Количество"],
            ["230", "920", "Расчистка", "4"],
            ["300", "950", "Уборка", "3"],
            ["", "1 900", "Итого", ""],
        ]
        data = self.table(rows)
        self.assertEqual([c.text for c in data[0].cells], rows[0])
        doc = Document("budget", "scan.pdf", data, pages=1, raster_pages={1})
        r = Result({"budget": doc})
        check_budget(r, doc)
        self.assertEqual([x["matches"] for x in r.calculations], [True, False, False])
        self.assertEqual(
            [s.split(":")[-1] for s in r.calculations[1]["sources"]], ["D3", "A3", "B3"]
        )
        self.assertEqual(r.calculations[-1]["computed"], "1870.00")
        self.assertTrue(all("пикс." in c.location for row in data for c in row.cells))
        doc.fragments = self.table(rows, conflict=(3, 2))
        r = Result({"budget": doc})
        check_budget(r, doc)
        self.assertEqual(len(r.calculations), 1)
        self.assertTrue(r.calculations[0]["matches"])
        self.assertTrue(r.checks["budget_total"]["manual"])

    def test_scope_and_detail_are_separate(self):
        rows = [
            ["Наименование", "Количество", "Цена", "Сумма"],
            ["Стоимость работ по монтажу", "4", "230", "920"],
            ["Доставка", "3", "300", "900"],
            ["", "", "", "920"],
        ]
        for label in (
            "Итого за исключением доставки",
            "Стоимость работ по монтажу",
            "Итого по доставке",
            "Итого по всем позициям",
        ):
            with self.subTest(label=label):
                rows[-1][0] = label
                doc = Document(
                    "budget", "scan.pdf", self.table(rows), pages=1, raster_pages={1}
                )
                res = Result({"budget": doc})
                check_budget(res, doc)
                total = label == "Итого по всем позициям"
                self.assertEqual(
                    [x["matches"] for x in res.calculations],
                    [True, True] + ([False] if total else []),
                )
                if not total:
                    self.assertTrue(res.checks["budget_total"]["manual"])
