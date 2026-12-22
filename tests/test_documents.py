import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import Mock, patch

from auditor.documents import DocumentError, command, load_document
from auditor.page_ocr import OCRSession, local_address
from auditor.web import DEMO_ROOT, EXAMPLE_NAMES, EXAMPLES

LONG_FOOTER = (
    "Текстовый колонтитул с реквизитами синтетического отчёта.\nДата фото: 11.06.2026"
)


def stream(data, attrs=b""):
    return (
        b"<< /Length %d " % len(data) + attrs + b" >>\nstream\n" + data + b"\nendstream"
    )


def mixed_pdf(
    variant="sample", page_two=b"Native text on page two.", page_one=b"Page 1"
):
    with TemporaryDirectory() as workdir:
        prefix = str(Path(workdir) / "image")
        report = EXAMPLES / variant / EXAMPLE_NAMES["report"]
        command("pdfimages", "-j", str(report), prefix)
        jpeg = Path(prefix + "-000.jpg").read_bytes()

    pages = b"/Type /Page /Parent 2 0 R /MediaBox [0 0 744 576]"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 7 0 R] /Count 2 >>",
        b"<< " + pages + b" /Resources << /Font << /F1 6 0 R >> "
        b"/XObject << /Scan 5 0 R >> >> /Contents 4 0 R >>",
        stream(
            b"q 744 0 0 526 0 50 cm /Scan Do Q\nBT /F1 16 Tf 30 25 Td ("
            + page_one
            + b") Tj ET"
        ),
        stream(
            jpeg,
            b"/Type /XObject /Subtype /Image /Width 1488 /Height 1052 "
            b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode",
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< " + pages + b" /Resources << /Font << /F1 6 0 R >> >> /Contents 8 0 R >>",
        stream(b"BT /F1 16 Tf 30 100 Td (" + page_two + b") Tj ET"),
    ]
    return pdf_bytes(objects)


def demo_with_long_footer():
    with TemporaryDirectory() as workdir:
        prefix = str(Path(workdir) / "image")
        command(
            "pdftoppm",
            "-jpeg",
            "-singlefile",
            "-scale-to-x",
            "1190",
            "-scale-to-y",
            "1684",
            str(DEMO_ROOT / "05" / "report.pdf"),
            prefix,
        )
        jpeg = Path(prefix + ".jpg").read_bytes()

    def marked_text(visible, actual):
        utf16 = (b"\xfe\xff" + actual.encode("utf-16-be")).hex().encode()
        return b"/Span << /ActualText <%s> >> BDC (%s) Tj EMC\n" % (utf16, visible)

    header, date = LONG_FOOTER.splitlines()
    return pdf_bytes(
        [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            (
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                b"/Resources << /Font << /F1 6 0 R >> /XObject << /Scan 5 0 R >> >> /Contents 4 0 R >>"
            ),
            stream(
                b"q 595 0 0 842 0 0 cm /Scan Do Q\nBT /F1 11 Tf 50 54 Td "
                + marked_text(b"Long native footer with synthetic metadata", header)
                + b"0 -15 Td "
                + marked_text(b"Photo date: 11.06.2026", date)
                + b"ET"
            ),
            stream(
                jpeg,
                b"/Type /XObject /Subtype /Image /Width 1190 /Height 1684 "
                b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode",
            ),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        ]
    )


def pdf_bytes(objects):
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


class DocumentTests(unittest.TestCase):
    def test_only_archive_skips_ocr_for_pages_with_text_and_marks_rasters(self):
        data = demo_with_long_footer()
        engine = Mock()
        engine.recognize.return_value = "Содержимое скана"
        doc = load_document("report", "mixed.pdf", data, page_ocr=engine, archive=True)
        engine.recognize.assert_not_called()
        self.assertIn("11.06.2026", doc.fragments[0].text)
        self.assertEqual(doc.scans, {})
        self.assertEqual(doc.ocr_sources, {})
        self.assertEqual(doc.raster_pages, {1})
        self.assertEqual(doc.public()["unverified_raster_pages"], [1])

        ordinary = load_document("report", "mixed.pdf", data, page_ocr=engine)
        engine.recognize.assert_called_once()
        self.assertEqual(ordinary.unverified_raster_pages, set())
        self.assertEqual(ordinary.ocr_sources, {1: "local_http"})

    def test_archive_reads_scan_even_with_only_page_number(self):
        engine = Mock()
        engine.recognize.return_value = "1\n\nТекст скана"
        doc = load_document(
            "financial",
            "scan.pdf",
            mixed_pdf(page_one=b"1"),
            page_ocr=engine,
            archive=True,
        )
        self.assertEqual(doc.ocr_sources, {1: "local_http"})
        self.assertEqual(
            [(part.text, part.ocr) for part in doc.fragments if part.page == 1],
            [("1", False), ("Текст скана", True)],
        )

    def test_archive_flag_cannot_skip_ocr_for_ordinary_roles(self):
        data = mixed_pdf(page_one=b"Native layer")
        engine = Mock()
        engine.recognize.return_value = "Содержимое скана"
        doc = load_document("budget", "mixed.pdf", data, page_ocr=engine, archive=True)
        engine.recognize.assert_called_once()
        self.assertEqual(doc.ocr_sources, {1: "local_http"})

    def test_scan_bytes_are_bounded_before_ocr(self):
        engine = Mock()
        with (
            patch("auditor.documents.MAX_SCAN_BYTES", 1),
            self.assertRaisesRegex(DocumentError, "изображений"),
        ):
            load_document("report", "mixed.pdf", mixed_pdf(), page_ocr=engine)
        engine.recognize.assert_not_called()

    def test_pdf_processing_has_a_shared_deadline(self):
        data = mixed_pdf()
        with (
            patch("auditor.documents.monotonic", side_effect=[0, 0, 1000]),
            self.assertRaisesRegex(DocumentError, "врем"),
        ):
            load_document("report", "slow.pdf", data, archive=True)

    def test_scanned_body_with_native_footer_runs_ocr(self):
        data = mixed_pdf()
        with TemporaryDirectory() as workdir:
            path = Path(workdir) / "mixed.pdf"
            path.write_bytes(data)
            page_one = command("pdftotext", "-f", "1", "-l", "1", str(path), "-")
            self.assertEqual(page_one.strip(), "Page 1")
        report = load_document("report", "mixed.pdf", data)
        self.assertEqual(report.pages, 2)
        self.assertEqual(sorted(report.scans), [1])
        body = next(
            part for part in report.fragments if "панель наблюдения" in part.text
        )
        self.assertEqual(body.page, 1)
        self.assertTrue(body.ocr)
        self.assertRegex(body.id, r"^report:1:\d+$")
        footer = report.fragments[0]
        self.assertEqual((footer.page, footer.text, footer.ocr), (1, "Page 1", False))
        native = report.fragments[-1]
        self.assertEqual(
            (native.page, native.text, native.ocr),
            (2, "Native text on page two.", False),
        )
        self.assertEqual(report.ocr_sources, {1: "tesseract"})

    @contextmanager
    def local_ocr(self, status, response):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append(
                    (
                        self.path,
                        self.headers["Content-Type"],
                        self.rfile.read(int(self.headers["Content-Length"])),
                    )
                )
                self.send_response(status)
                self.send_header("Content-Type", "text/markdown; charset=utf-8")
                if status == 302:
                    self.send_header("Location", "/unexpected")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

            def do_GET(self):
                requests.append((self.path, None, b""))
                self.send_error(404)

            def log_message(self, format, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                yield OCRSession(server.server_address), requests
            finally:
                server.shutdown()
                worker.join()

    def test_local_ocr_preserves_footer_scan_and_page(self):
        markdown = "# Page 1\n\n**Дата фото:** 09.06.2026\n".encode()
        with self.local_ocr(200, markdown) as (engine, requests):
            report = load_document("report", "mixed.pdf", mixed_pdf(), page_ocr=engine)
        path, content_type, body = requests[0]
        self.assertEqual(len(requests), 1)
        self.assertEqual(path, "/ocr")
        self.assertTrue(content_type.startswith("multipart/form-data; boundary="))
        self.assertIn(b'name="file"; filename="page.png"', body)
        self.assertIn(report.scans[1], body)
        self.assertEqual(report.ocr_sources, {1: "local_http"})
        self.assertEqual(
            [part.text for part in report.fragments],
            [
                "Page 1",
                "Дата фото: 09.06.2026",
                "Native text on page two.",
            ],
        )
        self.assertEqual(report.fragments[1].id, "report:1:2")

    def test_redirect_is_never_followed_and_falls_back_to_real_tesseract(self):
        with self.local_ocr(302, b"") as (engine, requests):
            report = load_document("report", "mixed.pdf", mixed_pdf(), page_ocr=engine)
            self.assertEqual(engine.recognize(report.scans[1]), "")
        self.assertEqual(len(requests), 1)
        self.assertEqual(report.ocr_sources, {1: "tesseract_fallback"})
        self.assertTrue(
            any("панель наблюдения" in part.text for part in report.fragments)
        )

    def test_only_literal_loopback_http_ocr_endpoint_is_allowed(self):
        self.assertEqual(
            local_address("http://127.0.0.1:8000/ocr"), ("127.0.0.1", 8000)
        )
        self.assertEqual(local_address("http://[::1]:8000/ocr"), ("::1", 8000))
        for url in (
            "http://localhost:8000/ocr",
            "http://192.168.1.1:8000/ocr",
            "http://127.0.0.1:65536/ocr",
            "http://127.0.0.1:8000/ocr?q=1",
            "http://127.0.0.1:8000/other",
            "http://127.0.0.1:8000@other/ocr",
        ):
            self.assertIsNone(local_address(url))
