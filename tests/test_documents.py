import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from auditor.documents import command, load_document
from auditor.web import EXAMPLE_NAMES, EXAMPLES


def mixed_pdf(variant="sample", page_two=b"Native text on page two."):
    with TemporaryDirectory() as workdir:
        prefix = str(Path(workdir) / "image")
        report = EXAMPLES / variant / EXAMPLE_NAMES["report"]
        command("pdfimages", "-j", str(report), prefix)
        jpeg = Path(prefix + "-000.jpg").read_bytes()

    def stream(data, attrs=b""):
        return (
            b"<< /Length %d " % len(data)
            + attrs
            + b" >>\nstream\n"
            + data
            + b"\nendstream"
        )

    pages = b"/Type /Page /Parent 2 0 R /MediaBox [0 0 744 576]"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 7 0 R] /Count 2 >>",
        b"<< " + pages + b" /Resources << /Font << /F1 6 0 R >> "
        b"/XObject << /Scan 5 0 R >> >> /Contents 4 0 R >>",
        stream(
            b"q 744 0 0 526 0 50 cm /Scan Do Q\nBT /F1 16 Tf 30 25 Td (Page 1) Tj ET"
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
