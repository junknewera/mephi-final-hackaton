import shutil
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from auditor.archive import Line, lines
from auditor.archive_images import check_images
from auditor.documents import (
    Document,
    DocumentError,
    Fragment,
    _ArchiveImageBudget,
    _archive_financial_top_ocr,
    _archive_report_images,
    _image_dimensions,
    _parse_pdfimages_list,
    command,
    load_document,
)
from auditor.rules import Result
from auditor.rules_core import Field


def _pdf_stream(data: bytes, attrs: bytes = b"") -> bytes:
    return (
        b"<< /Length %d " % len(data) + attrs + b" >>\nstream\n" + data + b"\nendstream"
    )


def _pdf_bytes(objects: list[bytes]) -> bytes:
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, content in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(b"%d 0 obj\n" % index + content + b"\nendobj\n")
    xref = len(data)
    data.extend(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for offset in offsets:
        data.extend(b"%010d 00000 n \n" % offset)
    data.extend(
        b"trailer << /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
        % (len(objects) + 1, xref)
    )
    return bytes(data)


def _render_text_jpeg(text_lines: list[bytes]) -> tuple[bytes, int, int]:
    """Создаёт синтетический JPEG с читаемым текстом через pdftoppm без PIL."""
    ops = [b"BT /F1 28 Tf 40 240 Td"]
    for idx, line in enumerate(text_lines):
        if idx:
            ops.append(b"0 -42 Td")
        ops.append(b"(" + line + b") Tj")
    ops.append(b"ET")
    source_pdf = _pdf_bytes(
        [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 320] "
            b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
            _pdf_stream(b"\n".join(ops)),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        ]
    )
    with TemporaryDirectory() as workdir:
        src = Path(workdir) / "src.pdf"
        src.write_bytes(source_pdf)
        out = Path(workdir) / "img"
        command("pdftoppm", "-jpeg", "-r", "150", "-singlefile", str(src), str(out))
        raw = out.with_suffix(".jpg").read_bytes()
    dims = _image_dimensions(raw)
    assert dims is not None
    return raw, dims[0], dims[1]


def _mixed_report_pdf(native_text: bytes, jpeg: bytes, width: int, height: int) -> bytes:
    return _pdf_bytes(
        [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            (
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                b"/Resources << /Font << /F1 6 0 R >> /XObject << /Img 5 0 R >> >> "
                b"/Contents 4 0 R >>"
            ),
            _pdf_stream(
                b"q 400 0 0 220 80 420 cm /Img Do Q\n"
                b"BT /F1 14 Tf 50 760 Td (" + native_text + b") Tj ET"
            ),
            _pdf_stream(
                jpeg,
                b"/Type /XObject /Subtype /Image /Width %d /Height %d "
                b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode"
                % (width, height),
            ),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        ]
    )


def _run_check(ocr_fragments, *, period=(date(2026, 3, 1), date(2026, 3, 31)), rows=None, periods=None):
    native = Fragment("report:1:1", "стр. 1, абзац 1", "Отчётный период: с 01.03.2026 по 31.03.2026", page=1)
    report = Document("report", "report.pdf", [native, *ocr_fragments], pages=2)
    docs = {"report": report}
    result = Result(docs)
    if periods is None:
        periods = {"report": Field(period, ("report:1:1",))} if period else {}
    if rows is None:
        rows = {"report": list(lines(report))}
    check_images(result, docs, rows, periods)
    return result


class ArchiveImageRulesTests(unittest.TestCase):
    def test_detects_photo_timestamp_before_reporting_period(self):
        frag = Fragment(
            "report:2:img1:1",
            "стр. 2, иллюстрация 1, фрагмент 1",
            "Фото площадки\n14.02.2026 15:30",
            page=2,
            ocr=True,
        )
        result = _run_check([frag])
        self.assertEqual(len(result.findings), 1)
        finding = result.findings[0]
        self.assertEqual(finding["code"], "image_date")
        self.assertEqual(finding["type"], "manual")
        self.assertEqual(finding["confidence"], "medium")
        self.assertEqual(finding["sources"], ["report:1:1", "report:2:img1:1"])
        self.assertIn("14.02.2026", finding["explanation"])
        self.assertIn("01.03.2026–31.03.2026", finding["explanation"])
        self.assertEqual(result.comparisons[0]["source"], "report:1:1")
        self.assertEqual(result.comparisons[0]["evidence"], ["report:2:img1:1"])

    def test_detects_explicit_photo_date_after_reporting_period(self):
        frag = Fragment(
            "report:3:img1:1",
            "стр. 3, иллюстрация 1, фрагмент 1",
            "Дата фото: 05.04.2026",
            page=3,
            ocr=True,
        )
        result = _run_check([frag])
        self.assertEqual(len(result.findings), 1)
        self.assertIn("05.04.2026", result.findings[0]["explanation"])
        self.assertEqual(result.findings[0]["sources"], ["report:1:1", "report:3:img1:1"])

    def test_detects_out_of_period_range_and_month_period_on_screenshots(self):
        cases = [
            ("Период: 01.02.2026 - 28.02.2026", "01.02.2026–28.02.2026"),
            ("Статистика за февраль 2026", "01.02.2026–28.02.2026"),
            ("Analytics Feb 1, 2026 - Feb 28, 2026", "01.02.2026–28.02.2026"),
            ("Период: 15.02.2026 по 15.03.2026", "15.02.2026–15.03.2026"),
            ("с 1 по 20 февраля 2026", "01.02.2026–20.02.2026"),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                frag = Fragment(
                    "report:4:img1:1",
                    "стр. 4, иллюстрация 1, фрагмент 1",
                    text,
                    page=4,
                    ocr=True,
                )
                result = _run_check([frag])
                self.assertEqual(len(result.findings), 1)
                self.assertEqual(result.findings[0]["type"], "manual")
                self.assertIn(expected, result.findings[0]["explanation"])
                self.assertEqual(
                    result.findings[0]["sources"], ["report:1:1", "report:4:img1:1"]
                )

    def test_falls_back_to_financial_period_when_report_period_absent(self):
        frag = Fragment(
            "report:2:img1:1",
            "стр. 2, иллюстрация 1, фрагмент 1",
            "Снимок от 10.01.2026",
            page=2,
            ocr=True,
        )
        periods = {
            "report": Field(absent=True),
            "financial": Field((date(2026, 3, 1), date(2026, 3, 31)), ("financial:1:2",)),
        }
        result = _run_check([frag], periods=periods)
        self.assertEqual(len(result.findings), 1)
        self.assertEqual(
            result.findings[0]["sources"], ["financial:1:2", "report:2:img1:1"]
        )

    def test_in_period_dates_and_ranges_produce_no_findings(self):
        frags = [
            Fragment(
                "report:2:img1:1",
                "стр. 2, иллюстрация 1, фрагмент 1",
                "Период: 01.03.2026 - 31.03.2026\nОхваты: 12 400",
                page=2,
                ocr=True,
            ),
            Fragment(
                "report:3:img1:1",
                "стр. 3, иллюстрация 1, фрагмент 1",
                "Дата фото: 15.03.2026\n15 марта 2026",
                page=3,
                ocr=True,
            ),
            Fragment(
                "report:4:img1:1",
                "стр. 4, иллюстрация 1, фрагмент 1",
                "Статистика за март 2026",
                page=4,
                ocr=True,
            ),
        ]
        result = _run_check(frags)
        self.assertEqual(result.findings, [])

    def test_in_period_dashboard_ignores_post_period_capture_timestamp(self):
        frags = [
            Fragment(
                "report:2:img1:1",
                "стр. 2, иллюстрация 1, фрагмент 1",
                "05.04.2026 14:22\nhttps://analytics.example.com/report",
                page=2,
                ocr=True,
            ),
            Fragment(
                "report:2:img1:2",
                "стр. 2, иллюстрация 1, фрагмент 2",
                "Период: 01.03.2026 - 31.03.2026\nПоказы: 50 000\n05.04.2026",
                page=2,
                ocr=True,
            ),
        ]
        result = _run_check(frags)
        self.assertEqual(result.findings, [])

    def test_excludes_service_headers_logos_and_arbitrary_numbers(self):
        noise_lines = [
            "© 2020-2025 Company Name. Все права защищены",
            "Copyright 15.01.2025 Brand™",
            "Основана 12.02.2015",
            "Отчет сформирован 08.04.2026",
            "Выгружено 10.04.2026 11:05",
            "Printed 12.04.2026 Page 1 of 4",
            "https://example.com/posts/2025/01/15/news 10.04.2026",
            "Договор № 12 от 10.01.2026",
            "Утверждено 15.01.2026, действует до 31.12.2026",
            "Свидетельство выдано 05.05.2020",
            "Версия 12.01.2025 v1.02.2025 build 2025-01-10",
            "IP 10.02.2025.1 и код № 14.02.2026 и ID 2025-02-01",
            "Файл report_2025-01-10.pdf",
            "Невалидная дата 31.02.2026 и просто число 14.02 и год 2025",
            "Ambiguous slash 02/03/2026",
        ]
        frag = Fragment(
            "report:2:img1:1",
            "стр. 2, иллюстрация 1, фрагмент 1",
            "\n".join(noise_lines),
            page=2,
            ocr=True,
        )
        rows = {
            "contract": [Line("договор № 12 от 10.01.2026", "contract:1:1", 1)],
            "report": [Line("отчетный период: с 01.03.2026 по 31.03.2026", "report:1:1", 1)],
        }
        result = _run_check([frag], rows=rows)
        self.assertEqual(result.findings, [])

    def test_excludes_known_contract_date_in_top_header_of_illustration(self):
        frag = Fragment(
            "report:2:img1:1",
            "стр. 2, иллюстрация 1, фрагмент 1",
            "10.01.2026\nСводная диаграмма",
            page=2,
            ocr=True,
        )
        rows = {
            "contract": [Line("договор № 12 от 10.01.2026", "contract:1:1", 1)],
            "report": [Line("отчетный период: с 01.03.2026 по 31.03.2026", "report:1:1", 1)],
        }
        result = _run_check([frag], rows=rows)
        self.assertEqual(result.findings, [])

    def test_ignores_native_fragments_and_handles_missing_or_conflicting_periods(self):
        native_only = Fragment(
            "report:2:1", "стр. 2, абзац 1", "Дата фото: 10.01.2026", page=2, ocr=False
        )
        self.assertEqual(_run_check([native_only]).findings, [])

        ocr_frag = Fragment(
            "report:2:img1:1",
            "стр. 2, иллюстрация 1, фрагмент 1",
            "Дата фото: 10.01.2026",
            page=2,
            ocr=True,
        )
        conflicting = {
            "report": Field(absent=True),
            "financial": Field((date(2026, 3, 1), date(2026, 3, 31)), ("financial:1:1",)),
            "act": Field((date(2026, 2, 1), date(2026, 2, 28)), ("act:1:1",)),
        }
        self.assertEqual(_run_check([ocr_frag], periods=conflicting).findings, [])
        self.assertEqual(_run_check([ocr_frag], periods={}).findings, [])


class ArchiveEmbeddedImageOCRTests(unittest.TestCase):
    def test_skips_heavy_tiny_and_repeated_logo_images_before_extraction(self):
        listing = "\n".join(
            [
                "page   num  type   width height color comp bpc  enc interp  object ID x-ppi y-ppi size ratio",
                "--------------------------------------------------------------------------------------------",
                "   1     0 image   20000 20000  rgb     3   8  jpeg   no        10  0   144   144 10.0M 1.0%",
                "   2     1 image      64    64  rgb     3   8  png    no        11  0   144   144  2.0K 1.0%",
                "   2     2 image    1200    40  rgb     3   8  png    no        12  0   144   144  3.0K 1.0%",
                "   3     3 image     300   120  rgb     3   8  png    no        99  0   144   144  5.0K 1.0%",
                "   4     4 image     300   120  rgb     3   8  png    no        99  0   144   144  5.0K 1.0%",
                "   5     5 image     300   120  rgb     3   8  png    no        99  0   144   144  5.0K 1.0%",
            ]
        )
        by_page, obj_pages = _parse_pdfimages_list(listing)
        budget = _ArchiveImageBudget(deadline=10**9, max_fragments=50, max_text=10_000)
        with (
            TemporaryDirectory() as workdir,
            patch("auditor.documents.command") as run_cmd,
        ):
            pdf_path = Path(workdir) / "doc.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n%%EOF\n")
            for page in (1, 2, 3, 4, 5):
                self.assertEqual(
                    _archive_report_images(page, "Native text", pdf_path, by_page, obj_pages, budget),
                    [],
                )
            run_cmd.assert_not_called()

    def test_stops_gracefully_when_budget_exhausted(self):
        listing = (
            "   1     0 image    1000   600  rgb     3   8  jpeg   no        10  0   144   144 50.0K 1.0%\n"
        )
        by_page, obj_pages = _parse_pdfimages_list(listing)
        budget = _ArchiveImageBudget(deadline=0.0, max_fragments=50, max_text=10_000)
        with (
            TemporaryDirectory() as workdir,
            patch("auditor.documents.command") as run_cmd,
        ):
            pdf_path = Path(workdir) / "doc.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n%%EOF\n")
            self.assertEqual(
                _archive_report_images(1, "Native text", pdf_path, by_page, obj_pages, budget),
                [],
            )
            run_cmd.assert_not_called()

    @unittest.skipUnless(
        shutil.which("pdfimages") and shutil.which("pdftoppm") and shutil.which("tesseract"),
        "Requires poppler-utils and tesseract",
    )
    def test_mixed_report_pdf_ocr_end_to_end_and_unavailable_ocr_fallback(self):
        jpeg, w, h = _render_text_jpeg([b"Photo date: 14.02.2026", b"Period: 01.02.2026 - 28.02.2026"])
        pdf_data = _mixed_report_pdf(b"Report summary page", jpeg, w, h)

        doc = load_document("report", "report.pdf", pdf_data, archive=True)
        self.assertEqual(doc.scans, {})
        self.assertEqual(doc.ocr_sources, {})
        self.assertEqual(doc.unverified_raster_pages, {1})
        self.assertEqual(doc.fragments[0].text, "Report summary page")
        self.assertFalse(doc.fragments[0].ocr)

        ocr_parts = [part for part in doc.fragments if part.ocr]
        self.assertTrue(ocr_parts)
        self.assertEqual(ocr_parts[0].page, 1)
        self.assertRegex(ocr_parts[0].id, r"^report:1:img1:\d+$")
        self.assertIn("иллюстрация 1", ocr_parts[0].location)
        combined = " ".join(part.text for part in ocr_parts)
        self.assertIn("14.02.2026", combined)
        # lines() в archive.py игнорирует OCR-фрагменты и сохраняет текстовый слой.
        self.assertEqual([row.text for row in lines(doc)], ["report summary page"])

        # Сквозная проверка через check_images.
        docs = {"report": doc}
        result = Result(docs)
        periods = {"report": Field((date(2026, 3, 1), date(2026, 3, 31)), ("report:1:1",))}
        check_images(result, docs, {"report": list(lines(doc))}, periods)
        self.assertEqual(len(result.findings), 1)
        self.assertEqual(result.findings[0]["code"], "image_date")
        self.assertEqual(result.findings[0]["type"], "manual")
        self.assertEqual(result.findings[0]["sources"][0], "report:1:1")
        self.assertTrue(
            any(ref.startswith("report:1:img1:") for ref in result.findings[0]["sources"][1:])
        )

        # Недоступный Tesseract не ломает загрузку документа в архивном режиме.
        real_command = command

        def missing_tesseract(*args, **kwargs):
            if args and args[0] == "tesseract":
                raise DocumentError("Не удалось обработать PDF (tesseract).") from FileNotFoundError(
                    "tesseract"
                )
            return real_command(*args, **kwargs)

        with patch("auditor.documents.command", side_effect=missing_tesseract):
            fallback_doc = load_document("report", "report.pdf", pdf_data, archive=True)
        self.assertEqual([part.text for part in fallback_doc.fragments], ["Report summary page"])
        self.assertEqual(fallback_doc.unverified_raster_pages, {1})

    def test_financial_top_ocr_allows_edo_stamp_and_high_dpi_but_skips_dense_or_huge(self):
        listing = "\n".join(
            [
                "page   num  type   width height color comp bpc  enc interp  object ID x-ppi y-ppi size ratio",
                "--------------------------------------------------------------------------------------------",
                "   1     0 image    5500  7000  rgb     3   8  jpeg   no        10  0   600   600 1.2M 1.0%",
                "   2     1 image   12000  5000  rgb     3   8  jpeg   no        11  0   600   600 4.0M 1.0%",
            ]
        )
        by_page, obj_pages = _parse_pdfimages_list(listing)
        edo_stamp = "\n".join(
            [
                "Документ подписан усиленной квалифицированной электронной подписью",
                "Идентификатор документа: 12345678-1234-5678-1234-567812345678",
                "Сертификат: 01AB23CD45EF67890123456789ABCDEF",
                "Владелец: Иванов Иван Иванович, ООО «Синтетика»",
                "Действителен с 01.01.2026 по 01.01.2027",
            ]
        )
        dense_with_edo = edo_stamp + "\nИтого к оплате за период: 150 000,00 руб. без НДС"
        budget = _ArchiveImageBudget(deadline=10**9, max_fragments=50, max_text=10_000)

        def fake_cmd(*args, **kwargs):
            if args[0] == "pdftoppm":
                Path(args[-1] + ".png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
                return ""
            if args[0] == "tesseract":
                return "ТАБЕЛЬ УЧЕТА РАБОЧЕГО ВРЕМЕНИ"
            return ""

        with (
            TemporaryDirectory() as workdir,
            patch("auditor.documents.command", side_effect=fake_cmd) as run_cmd,
        ):
            pdf_path = Path(workdir) / "fin.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n%%EOF\n")
            # 1. Плотная страница с ЭДО-штампом пропускается.
            self.assertEqual(
                _archive_financial_top_ocr(1, dense_with_edo, pdf_path, by_page, budget), []
            )
            # 2. Слишком тяжёлый скан (>50 Мп / >10000 сторона) пропускается.
            self.assertEqual(
                _archive_financial_top_ocr(2, edo_stamp, pdf_path, by_page, budget), []
            )
            # 3. Для report (pdfimages) прежний жёсткий лимит 25 Мп сохраняется.
            self.assertEqual(
                _archive_report_images(1, "Native text", pdf_path, by_page, obj_pages, budget),
                [],
            )
            run_cmd.assert_not_called()

            # 4. Только ЭДО-штамп + скан 38.5 Мп (<=50 Мп, <=10000) запускает top OCR.
            frags = _archive_financial_top_ocr(1, edo_stamp, pdf_path, by_page, budget)
            self.assertEqual(len(frags), 1)
            self.assertTrue(frags[0].ocr)
            self.assertEqual(frags[0].id, "financial:1:top:1")
            self.assertIn("ТАБЕЛЬ", frags[0].text)
            self.assertEqual(run_cmd.call_count, 2)

    def test_financial_top_ocr_skips_dense_layer_small_raster_and_heavy_image(self):
        listing = "\n".join(
            [
                "page   num  type   width height color comp bpc  enc interp  object ID x-ppi y-ppi size ratio",
                "--------------------------------------------------------------------------------------------",
                "   1     0 image    1200  1600  rgb     3   8  jpeg   no        10  0   144   144 80.0K 1.0%",
                "   2     1 image     300   200  rgb     3   8  png    no        11  0   144   144  5.0K 1.0%",
                "   3     2 image   20000 20000  rgb     3   8  jpeg   no        12  0   144   144 10.0M 1.0%",
            ]
        )
        by_page, _ = _parse_pdfimages_list(listing)
        budget = _ArchiveImageBudget(deadline=10**9, max_fragments=50, max_text=10_000)
        dense_layer = "Строка 1\nСтрока 2\nСтрока 3\nСтрока 4 с подробной таблицей расходов"
        with (
            TemporaryDirectory() as workdir,
            patch("auditor.documents.command") as run_cmd,
        ):
            pdf_path = Path(workdir) / "fin.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n%%EOF\n")
            self.assertEqual(
                _archive_financial_top_ocr(1, dense_layer, pdf_path, by_page, budget), []
            )
            self.assertEqual(
                _archive_financial_top_ocr(2, "Стр. 2", pdf_path, by_page, budget), []
            )
            self.assertEqual(
                _archive_financial_top_ocr(3, "Стр. 3", pdf_path, by_page, budget), []
            )
            run_cmd.assert_not_called()

    @unittest.skipUnless(
        shutil.which("pdfimages") and shutil.which("pdftoppm") and shutil.which("tesseract"),
        "Requires poppler-utils and tesseract",
    )
    def test_financial_sparse_layer_large_raster_runs_top_ocr(self):
        # Создаём высокий растр (>600x600) с текстом в верхней трети страницы.
        ops = b"BT /F1 32 Tf 40 760 Td (TIMESHEET HEADER) Tj ET"
        src_pdf = _pdf_bytes(
            [
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
                _pdf_stream(ops),
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            ]
        )
        with TemporaryDirectory() as workdir:
            src = Path(workdir) / "src.pdf"
            src.write_bytes(src_pdf)
            out = Path(workdir) / "scan"
            command("pdftoppm", "-jpeg", "-r", "150", "-singlefile", str(src), str(out))
            jpeg = out.with_suffix(".jpg").read_bytes()
        dims = _image_dimensions(jpeg)
        assert dims is not None
        width, height = dims
        pdf_data = _pdf_bytes(
            [
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                (
                    b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                    b"/Resources << /Font << /F1 6 0 R >> /XObject << /Img 5 0 R >> >> "
                    b"/Contents 4 0 R >>"
                ),
                _pdf_stream(
                    b"q 595 0 0 842 0 0 cm /Img Do Q\n"
                    b"BT /F1 10 Tf 40 20 Td (Electronic footer p. 1) Tj ET"
                ),
                _pdf_stream(
                    jpeg,
                    b"/Type /XObject /Subtype /Image /Width %d /Height %d "
                    b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode"
                    % (width, height),
                ),
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            ]
        )
        doc = load_document("financial", "fin.pdf", pdf_data, archive=True)
        self.assertEqual(doc.scans, {})
        self.assertEqual(doc.ocr_sources, {})
        self.assertEqual(doc.unverified_raster_pages, {1})
        self.assertEqual(doc.fragments[0].text, "Electronic footer p. 1")
        self.assertFalse(doc.fragments[0].ocr)
        ocr_parts = [part for part in doc.fragments if part.ocr]
        self.assertTrue(ocr_parts)
        self.assertEqual(ocr_parts[0].page, 1)
        self.assertRegex(ocr_parts[0].id, r"^financial:1:top:\d+$")
        self.assertIn("верх скана", ocr_parts[0].location)
        self.assertIn("TIMESHEET", " ".join(part.text for part in ocr_parts).upper())


class EventCaptionDateTests(unittest.TestCase):
    def _run_event_check(self, contract_frags, report_frags):
        contract = Document("contract", "contract.pdf", contract_frags, pages=1)
        report = Document("report", "report.pdf", report_frags, pages=3)
        docs = {"contract": contract, "report": report}
        result = Result(docs)
        rows = {role: list(lines(doc)) for role, doc in docs.items()}
        # Проверяем специально при полном отсутствии periods!
        check_images(result, docs, rows, {})
        return result

    def test_detects_non_event_day_even_inside_minmax_and_without_period(self):
        contract_frags = [
            Fragment(
                "contract:1:1",
                "стр. 1, абзац 1",
                "Выставка: 10, 11 и 13 мая 2026",
                page=1,
            )
        ]
        report_frags = [
            Fragment(
                "report:2:1",
                "стр. 2, абзац 1",
                "10.05.2026 12.05.2026 14.05.2026\n10.30 11.45 15.00\nРис. 7. Стенд (во время работы выставки).",
                page=2,
            )
        ]
        result = self._run_event_check(contract_frags, report_frags)
        self.assertEqual(len(result.findings), 1)
        finding = result.findings[0]
        self.assertEqual(finding["code"], "image_event_date")
        self.assertEqual(finding["type"], "conflict")
        self.assertEqual(finding["confidence"], "high")
        self.assertEqual(finding["sources"], ["contract:1:1", "report:2:1"])
        self.assertIn("12.05.2026, 14.05.2026", finding["explanation"])
        self.assertIn("10.05.2026, 11.05.2026, 13.05.2026", finding["explanation"])
        self.assertNotIn("поддел", finding["explanation"].lower())

    def test_multiple_figures_on_same_page_binds_strictly_without_mixing(self):
        contract_frags = [
            Fragment(
                "contract:1:1",
                "стр. 1, абзац 1",
                "Выставка: 10-12 мая 2026",
                page=1,
            )
        ]
        report_frags = [
            Fragment("report:2:1", "стр. 2, абзац 1", "09.05.2026", page=2),
            Fragment("report:2:2", "стр. 2, абзац 2", "Рис. 1. Стенд (монтаж).", page=2),
            Fragment("report:2:3", "стр. 2, абзац 3", "10.05.2026 11.05.2026", page=2),
            Fragment(
                "report:2:4",
                "стр. 2, абзац 4",
                "Рис. 2. Стенд (во время работы выставки).",
                page=2,
            ),
            Fragment("report:2:5", "стр. 2, абзац 5", "15.05.2026", page=2),
            Fragment("report:2:6", "стр. 2, абзац 6", "12.15", page=2),
            Fragment(
                "report:2:7",
                "стр. 2, абзац 7",
                "Рис. 3. Стенд в дни проведения выставки.",
                page=2,
            ),
        ]
        result = self._run_event_check(contract_frags, report_frags)
        self.assertEqual(len(result.findings), 1)
        finding = result.findings[0]
        self.assertEqual(
            finding["sources"], ["contract:1:1", "report:2:5", "report:2:7"]
        )
        self.assertIn("15.05.2026", finding["explanation"])
        self.assertIn("рис. 3", finding["explanation"].lower())

    def test_excludes_cross_page_non_event_stages_and_schedule_conflict(self):
        contract_frags = [
            Fragment(
                "contract:1:1",
                "стр. 1, абзац 1",
                "Выставка: 10-12 мая 2026",
                page=1,
            )
        ]
        # 1. Разные страницы + этапы до/после/монтаж.
        report_frags = [
            Fragment("report:2:1", "стр. 2, абзац 1", "18.05.2026", page=2),
            Fragment(
                "report:3:1",
                "стр. 3, абзац 1",
                "Рис. 4. Стенд (во время работы выставки).",
                page=3,
            ),
            Fragment(
                "report:3:2",
                "стр. 3, абзац 2",
                "08.05.2026\nРис. 5. Стенд до открытия выставки.",
                page=3,
            ),
            Fragment(
                "report:3:3",
                "стр. 3, абзац 3",
                "14.05.2026\nРис. 6. Демонтаж после окончания выставки.",
                page=3,
            ),
        ]
        self.assertEqual(self._run_event_check(contract_frags, report_frags).findings, [])

        # 2. Конфликт расписания между договором и отчётом подавляет проверку.
        conflicting_report = [
            Fragment(
                "report:1:1",
                "стр. 1, абзац 1",
                "Выставка: 15-17 мая 2026",
                page=1,
            ),
            Fragment(
                "report:2:1",
                "стр. 2, абзац 1",
                "15.05.2026\nРис. 7. Стенд (во время работы выставки).",
                page=2,
            ),
        ]
        self.assertEqual(
            self._run_event_check(contract_frags, conflicting_report).findings, []
        )


if __name__ == "__main__":
    unittest.main()
