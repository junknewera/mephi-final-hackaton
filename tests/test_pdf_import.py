import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from auditor import documents, grid_recovery, ocr_preprocess
from auditor.grid_recovery import read_semantic_grid
from auditor.ocr_grid import _read_cells, read_grid
from auditor.ocr_layout import RasterCheck
from auditor.rules import Result, check_budget
from auditor.rules_budget import row_cells
from tests.test_ocr_grid import ROWS
from tests.test_ocr_layout import tsv
from tests.test_ocr_recovery import table


class BudgetImport(unittest.TestCase):
    def setUp(self):
        self.settings = {}
        self.enterContext(
            patch(
                "os.getenv",
                side_effect=lambda k, default=None: self.settings.get(k, default),
            )
        )
        self.enterContext(patch.object(documents, "command", side_effect=self.run_pdf))
        self.ocr = self.enterContext(
            patch.object(
                documents,
                "_tesseract",
                return_value=("Смета", tsv((((20, "Смета"),),))),
            )
        )
        self.cells = self.enterContext(
            patch("auditor.ocr_grid.grid_cells", return_value={})
        )
        self.strict = self.enterContext(
            patch("auditor.ocr_grid.read_grid", return_value=[])
        )
        self.semantic = self.enterContext(
            patch.object(grid_recovery, "read_semantic_grid", return_value=table())
        )
        self.cells_box = {(2, 2): ((0, 60, 90, 90), b"cell")}
        self.crops = {(k, (2, 2)): b"cell" for k in (0, 1)}
        self.enterContext(
            patch.object(
                grid_recovery, "_crops", return_value=(self.cells_box, self.crops)
            )
        )
        self.records = self.enterContext(
            patch.object(grid_recovery, "_read_cells", return_value={})
        )
        self.enterContext(patch("auditor.ocr_columns.read_columns", return_value=[]))
        self.enterContext(patch("auditor.ocr_grid.read_embedded", return_value=[]))
        self.enterContext(
            patch("auditor.ocr_structure.read_structure", return_value=[])
        )

    @staticmethod
    def run_pdf(program, *args, timeout):
        if program == "pdftoppm":
            gray = "-gray" in args
            Path(args[-1]).with_suffix(".pgm" if gray else ".png").write_bytes(
                b"gray" if gray else b"scan"
            )
            return ""
        return {
            "pdfinfo": "Pages: 1",
            "pdftotext": "\f",
            "pdfimages": "1 0 image 1200 1600",
        }[program]

    def read(self, **kwargs):
        return documents.pdf(b"", "budget", "scan.pdf", **kwargs)

    def test_default_and_opt_out(self):
        doc = self.read()
        self.semantic.assert_called_once()
        self.assertEqual(doc.unverified_raster_pages, {1})
        self.assertEqual(
            [r for r in doc.fragments if r.cells], self.semantic.return_value
        )
        self.settings["AUDIT_GRID_SEMANTICS"] = "0"
        adapter = Mock()
        self.read(advise_grid=adapter)
        adapter.assert_not_called()
        self.semantic.assert_called_once()

    def test_explicit_adapter_receives_current_page_and_shared_render(self):
        context = {"native": {}, "votes": [], "enlarged": "second"}

        def collect(path, gray, records, render, run):
            self.assertTrue(path.is_file())
            self.assertEqual((gray, records), (b"gray", self.ocr.return_value[1]))
            self.assertEqual(render(), b"gray")
            return context

        self.read(advise_grid=collect)
        self.assertEqual(self.semantic.call_args.kwargs, context)
        self.assertEqual(self.semantic.call_args.args[-1](), b"gray")
        self.assertEqual(self.ocr.call_count, 1)

    def test_plain_grid_stays_strict_after_ocr_fallback(self):
        self.settings["AUDIT_TABLES_DIR"] = "missing"
        self.cells.return_value = {(1, 1): object()}
        self.strict.return_value = table()[:2]
        alternative = Mock()
        alternative.recognize.return_value = ""
        doc = self.read(page_ocr=alternative)
        self.assertEqual(doc.ocr_sources, {1: "tesseract_fallback"})
        self.semantic.assert_not_called()
        self.strict.assert_called_once()
        self.assertFalse(self.strict.call_args.kwargs["partial"])
        self.assertEqual(self.strict.call_args.kwargs["cells"], self.cells.return_value)

    def test_empty_page_ocr_keeps_verified_neighbor_but_not_partial_total(self):
        self.settings["AUDIT_TABLES_DIR"] = "missing"
        self.ocr.return_value = ("", None)
        self.cells.return_value = {(1, 1): object()}
        self.strict.side_effect = lambda *args, **kw: table(partial=kw["partial"])
        doc = self.read()
        result = Result({"budget": doc})
        check_budget(result, doc)
        self.assertEqual(doc.unverified_raster_pages, {1})
        self.assertEqual(result.checks["budget_total"], {"manual": 1})
        self.assertEqual(result.checks["budget_product"]["failed"], 1)
        (operation,) = result.calculations
        self.assertEqual(operation["claimed"], "1600.00")
        self.assertEqual(operation["computed"], "1550.00")

    def test_partial_page_ocr_checks_only_independently_read_rows(self):
        self.settings["AUDIT_TABLES_DIR"] = "missing"
        self.strict.side_effect = read_grid
        cells, second = {}, {}
        for i, row in enumerate(table(), 1):
            fields = row_cells(row)
            for j, column in enumerate("ABCD", 1):
                x, y = j * 100, i * 32
                box = x, y, x + 98, y + 28
                image = fields[column].text.encode() if column in fields else b""
                cells[i, j] = box, image
                second[i, j] = tuple(2 * n for n in box), image
        self.cells.return_value = cells
        with (
            patch("auditor.ocr_grid._grid", return_value=second),
            patch("auditor.ocr_grid._single_line", return_value=True),
            patch("auditor.ocr_grid._read_cells", return_value={}),
            patch(
                "auditor.ocr_grid._read_field",
                side_effect=lambda image, *a, **kw: image.decode(),
            ),
        ):
            for value in ("", "310", "-310", "311"):
                with (
                    self.subTest(value=value),
                    patch.object(
                        documents,
                        "_gray_page",
                        side_effect=[b"P5\n600 300\n", b"P5\n1200 600\n"],
                    ),
                ):
                    layer = ("Работа\n" + value).strip()
                    words = tsv((((100, "Работа"),), ((200, value),)))
                    self.ocr.return_value = layer, words
                    doc = self.read()
                    result = Result({"budget": doc})
                    check_budget(result, doc)
                    self.assertEqual(doc.unverified_raster_pages, {1})
                    self.assertEqual(result.checks["budget_total"], {"manual": 1})
                    self.assertEqual(
                        [(op["computed"], op["claimed"]) for op in result.calculations],
                        [("1550.00", "1600.00")] if value in ("", "310") else [],
                    )

    def test_page_number_does_not_hide_conflicting_sign_in_enlargement(self):
        for observed in ("-310", "−310", "311", "310"):
            with (
                self.subTest(observed=observed),
                patch.object(ocr_preprocess, "grid_cells", return_value=self.cells_box),
            ):
                rows = table()
                enlarged = tsv(((), ((20, observed),), ((20, "1"),)))
                ocr_preprocess.check_alternatives(rows, Mock(), enlarged=enlarged)
                self.assertEqual(rows[1].cells[1].disputed, observed != "310")
                if observed != "310":
                    self.assertTrue(all(c.number is None for c in rows[1].cells))

    def test_unassigned_numeric_mark_prevents_confirmation(self):
        with patch.object(ocr_preprocess, "grid_cells", return_value=self.cells_box):
            for mark in ("-", "−", "52"):
                with self.subTest(mark=mark):
                    rows = table()
                    enlarged = tsv(((), ((20, "310"), (89, mark))))
                    ocr_preprocess.check_alternatives(rows, Mock(), enlarged=enlarged)
                    self.assertTrue(all(c.disputed for c in rows[1].cells))

    def test_adapter_cannot_overrule_either_alternate_reading(self):
        readings = (grid_recovery.Reading("310", 90), grid_recovery.Reading("311", 99))
        native = {(2, 2): (b"cell", *readings)}
        enlarged = tsv(((), ((20, "-310"),)))
        for context in (
            {"votes": [], "native": native, "enlarged": None},
            {"enlarged": enlarged},
            {"native": native, "enlarged": enlarged},
        ):
            with (
                self.subTest(keys=context.keys()),
                patch.object(ocr_preprocess, "grid_cells", return_value=self.cells_box),
            ):
                self.semantic.return_value = table()
                self.read(advise_grid=Mock(return_value=context))
                self.assertTrue(
                    all(c.disputed for c in self.semantic.return_value[1].cells)
                )

    def test_adapter_without_supplemental_readings(self):
        for context in ({}, {"votes": []}, {"native": None, "enlarged": ""}):
            with self.subTest(keys=context.keys()):
                self.read(advise_grid=Mock(return_value=context))
                self.assertFalse(self.semantic.return_value[1].cells[1].disputed)

    def _plain_page(self, label):
        from auditor.table_formats import _row

        words, rows, cells = [], [], {}
        source = ((label, *ROWS[0][1:]), *ROWS[1:])
        for i, row in enumerate(source, 1):
            values = [(j, text, 1) for j, text in enumerate(row, 1) if text]
            rows.append(_row("budget:p1", "сетка", i, values, page=1, ocr=True))
            words.extend([[(j * 160, text) for j, text, _ in values], []])
            for j, text in enumerate(row, 1):
                x, y = j * 160, (2 * i - 1) * 32
                cells[i, j] = ((x, y, x + 150, y + 60), text.encode())
        self.cells.return_value = cells
        self.semantic.return_value = rows
        for c, role in zip(rows[0].cells, ("name", "quantity", "price", "amount")):
            c.grid_method = "units"
            c.grid_role = role
        rows[-1].cells[0].grid_role = "grand_total"
        images = {
            (k, key): image
            for key, (_, image) in cells.items()
            if image
            for k in (0, 1)
        }
        self.records.return_value = {
            key: tsv((((0, img.decode()),),)) for key, img in images.items()
        }
        self.enterContext(
            patch.object(grid_recovery, "_crops", return_value=(cells, images))
        )
        self.enterContext(patch("auditor.ocr_grid._read_cells", self.records))
        self.enterContext(
            patch(
                "auditor.ocr_grid._single_line",
                side_effect=lambda image: b" " not in image,
            )
        )
        self.enterContext(patch("auditor.ocr_grid._digits", return_value=True))
        self.enterContext(
            patch("auditor.table_formats.pdf_table_rows", return_value=[])
        )
        return words

    def _read_page(self, words):
        layer = "\n".join(" ".join(t for _, t in line) for line in words)
        self.ocr.return_value = layer, tsv(words)
        return self.read()

    def _read_words(self, words):
        return any(r.cells for r in self._read_page(words).fragments)

    def test_exact_plain_grid_precedes_partial_and_preserves_total(self):
        self.settings["AUDIT_TABLES_DIR"] = "missing"
        words = self._plain_page("Ресурс")
        self.strict.side_effect = lambda *args, **kw: table(partial=kw["partial"])
        doc = self._read_page(words)
        result = Result({"budget": doc})
        check_budget(result, doc)
        self.assertEqual(result.checks["budget_total"], {"passed": 1})
        self.assertEqual(result.checks["budget_product"], {"passed": 2})
        self.assertFalse(doc.unverified_raster_pages)
        self.strict.assert_called_once()
        self.assertFalse(self.strict.call_args.kwargs["partial"])
        self.semantic.assert_called_once()

    def test_plain_grid_reserve_requires_complete_matching_page(self):
        words = self._plain_page("Ресурс")
        for replacement in ("243", "", "248", "-243", "2,43"):
            with self.subTest(value=replacement):
                words[2][2] = (480, replacement)
                self.assertEqual(self._read_words(words), replacement == "243")

    def test_multiline_grid_compares_words_in_each_cell_and_covers_the_page(self):
        words = self._plain_page("Вид работ")
        # OCR читает часть шапки после соседних столбцов.
        words[0] = [*words[0][1:], (160, "Вид")]
        words[1] = [(160, "работ")]
        self.assertTrue(self._read_words(words))
        words[1].append((5, "Доставка"))
        self.assertFalse(self._read_words(words))
        words[1] = [(160, "Вид")]
        words[0][-1] = (160, "работ")
        self.assertFalse(self._read_words(words))

    def test_no_semantic_grid_from_alternative_or_missing_page_ocr(self):
        alternative = Mock()
        alternative.recognize.return_value = "Смета"
        self.read(page_ocr=alternative)
        self.ocr.assert_not_called()
        self.ocr.side_effect = documents.DocumentError("Tesseract недоступен")
        doc = self.read()
        self.assertEqual(doc.unverified_raster_pages, {1})
        self.semantic.assert_not_called()

    def test_layout_retry_cannot_replace_different_ocr_tokens(self):
        first = table()
        for row in self.semantic.return_value:
            for cell in row.cells:
                cell.disputed = False
        self.semantic.return_value[1].cells[1].text = "311"
        with (
            patch("auditor.table_formats.pdf_table_rows", return_value=first),
            patch.object(documents, "inspect_raster", return_value=RasterCheck()),
        ):
            doc = self.read()
        self.semantic.assert_called_once()
        self.assertEqual([r for r in doc.fragments if r.cells], first)
        self.assertTrue(all(c.disputed for r in first for c in r.cells))

    def test_conflict_collects_alternate_page_and_native_readings_locally(self):
        key = (2, 2)
        tokens = tsv((((20, "3,10"),),))
        self.records.return_value = dict.fromkeys(self.crops, tokens)
        first = tsv((((20, "Смета"),), ((20, "310"),)))
        self.ocr.side_effect = [("Смета\n310", first), ("3,10", tokens)]
        reading = grid_recovery.Reading("3,10", 90)
        original = {key: (b"cell", reading, reading)}
        with patch.object(
            ocr_preprocess, "_native_read", return_value=original
        ) as native:
            self.read()
        native.assert_called_once()
        self.assertEqual(
            self.semantic.call_args.kwargs, {"native": original, "enlarged": tokens}
        )

    def test_conflicting_native_digit_blocks_confirmation_from_second_page_read(self):
        key = (2, 2)
        tokens = tsv((((20, "3,10"),),))
        self.records.return_value = dict.fromkeys(self.crops, tokens)
        first = tsv((((20, "Смета"),), ((20, "310"),)))
        self.ocr.side_effect = [("Смета\n310", first), ("3,10", tokens)]
        original = {
            key: (
                b"cell",
                grid_recovery.Reading("3,10", 96),
                grid_recovery.Reading("3,19", 88),
            )
        }
        row = self.semantic.return_value[1]
        row.cells[1].text = "3,10"
        row.cells[1].number = "3.10"
        with patch.object(ocr_preprocess, "_native_read", return_value=original):
            doc = self.read()
        self.assertEqual(doc.unverified_raster_pages, {1})
        self.assertTrue(all(c.disputed and c.number is None for c in row.cells))

    def test_recheck_keeps_first_reading_through_decimal_recovery(self):
        self.settings["AUDIT_NUMERIC_OCR"] = "stub"
        self.semantic.side_effect = read_semantic_grid
        self.records.side_effect = _read_cells
        cells, images = {}, {}
        for i, row in enumerate(
            (
                ("Наименование", "Количество", "Цена", "Сумма"),
                ("Печать", "2", "11,11", "22,22"),
                ("Переплёт", "1", "10", "10"),
                ("Итого", "", "", "32,22"),
            ),
            1,
        ):
            for j, text in enumerate(row, 1):
                x, y = 100 * j, 32 * (i + 1)
                cells[i, j] = ((x, y, x + 98, y + 28), text.encode())
                if text:
                    for scale in (0, 1):
                        images[scale, (i, j)] = text.encode()
        self.ocr.return_value = (
            "Смета\n1111",
            tsv((((20, "Смета"),), (), ((300, "1111"),))),
        )
        enlarged = tsv(((), (), ((300, "11,11"),)))

        def command(program, *args, timeout):
            if program != "tesseract":
                return self.run_pdf(program, *args, timeout=timeout)
            calls.append(args[3])
            files = Path(args[0]).read_text().splitlines()
            words = [Path(file).read_text() for file in files]
            if args[3] == "rus+eng":
                if first is None:
                    raise documents.DocumentError("Чтение недоступно")
                if calls.count("rus+eng") == 1:
                    words[0] = first
                elif fail:
                    raise documents.DocumentError("Повторное чтение недоступно")
            return "\n".join(
                f"5\t{n}\t1\t1\t1\t1\t1\t1\t20\t20\t95\t{word}"
                for n, word in enumerate(words, 1)
            )

        with (
            patch.object(documents, "command", side_effect=command),
            patch.object(grid_recovery, "_crops", return_value=(cells, images)),
            patch.object(grid_recovery, "grid_cells", return_value=cells),
            patch.object(ocr_preprocess, "grid_cells", return_value=cells),
            patch.object(
                ocr_preprocess, "_extra_readings", return_value={"enlarged": enlarged}
            ),
            patch.object(grid_recovery, "_marks_match", return_value=True),
            patch.object(grid_recovery, "confirm_decimal", return_value="11,11"),
        ):
            for first, fail in (
                ("-11,11", True),
                ("111,1", False),
                (None, False),
                ("11,11", False),
            ):
                with self.subTest(first=first):
                    calls = []
                    doc = self.read()
                    result = Result({"budget": doc})
                    check_budget(result, doc)
                    allowed = first == "11,11"
                    self.assertEqual(
                        result.checks["budget_total"],
                        {"passed" if allowed else "manual": 1},
                    )
                    self.assertEqual(
                        result.checks["budget_product"]["passed"], 2 if allowed else 1
                    )
                    self.assertEqual(calls, ["rus", "rus+eng"])

    def test_stray_ink_is_not_a_caption(self):
        self.ocr.return_value = ("310", tsv(((), ((20, "310"),))))
        self.read()
        self.semantic.assert_not_called()
        self.records.assert_not_called()

    def test_native_image_is_bounded_before_extraction(self):
        for listing in ("1 0 image 2400 2401", "1 0 image 80 90\n1 1 image 80 90"):
            run = Mock(return_value="page\n---\n" + listing)
            with self.subTest(listing=listing), TemporaryDirectory() as work:
                path = Path(work) / "document.pdf"
                self.assertFalse(ocr_preprocess._native_read(path, b"", {}, run))
                run.assert_called_once_with("pdfimages", "-list", str(path))
