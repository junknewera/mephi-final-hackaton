import io
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

from auditor import documents
from auditor.documents import DocumentError, command, load_document
from auditor.rules_fields import amount, contract_reference
from auditor.table_formats import pdf_table_rows
from tests.test_documents import mixed_pdf, pdf_bytes, stream

SAMPLE = Path(__file__).resolve().parents[1] / "examples" / "sample"
WORD = documents.WORD[1:-1]
SHEET = documents.SHEET[1:-1]


def office(suffix, **changes):
    data = io.BytesIO()
    with ZipFile(next(SAMPLE.glob("*" + suffix))) as source, ZipFile(data, "w") as dest:
        for path in source.namelist():
            content = changes.pop(path, source.read(path))
            if content is not None:
                dest.writestr(path, content)
        for path, content in changes.items():
            dest.writestr(path, content)
    return data.getvalue()


def word_table():
    def paragraph(text):
        return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"

    def row(*values):
        cells = "".join(f"<w:tc>{paragraph(value)}</w:tc>" for value in values)
        return f"<w:tr>{cells}</w:tr>"

    xml = (
        f'<w:document xmlns:w="{WORD}"><w:body>'
        f"{paragraph('Начало')}<w:tbl>{row('Номер договора', '00123')}</w:tbl>"
        f"<w:tbl>{row('', '')}{row('Итого:', '123.45')}</w:tbl>"
        f"{paragraph('Конец')}</w:body></w:document>"
    )
    return office(".docx", **{"word/document.xml": xml})


def workbook():
    xml = (
        f'<worksheet xmlns="{SHEET}"><sheetData>'
        '<row r="2"><c r="A2" t="inlineStr"><is><t>Номер договора</t></is></c>'
        '<c r="B2" t="inlineStr"><is><t>00123</t></is></c></row>'
        '<row r="6"><c r="A6" t="inlineStr"><is><t>Итого:</t></is></c>'
        '<c r="D6"><v>123.45</v></c></row>'
        "</sheetData></worksheet>"
    )
    return office(".xlsx", **{"xl/worksheets/sheet1.xml": xml})


def text_pdf(pages=1):
    kids = b" ".join(b"%d 0 R" % n for n in range(5, 5 + pages))
    page = (
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 550 700] "
        b"/Resources << /Font << /F1 3 0 R >> >> /Contents 4 0 R >>"
    )
    return pdf_bytes(
        [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [" + kids + b"] /Count %d >>" % pages,
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            stream(b"BT /F1 16 Tf 30 100 Td (Native text.) Tj ET"),
            *([page] * pages),
        ]
    )


class FormatTests(unittest.TestCase):
    def test_role_contract_and_format_matrix(self):
        required = ("application", "specification", "budget", "report")
        self.assertEqual(documents.REQUIRED_ROLES, required)
        self.assertEqual(documents.ARCHIVE_ROLES, ("contract", "financial", "report"))
        self.assertEqual(documents.PRIMARY_ROLES, ("act", "invoice", "upd", "payment"))
        self.assertEqual(documents.ROLES["contract"], ("Договор", ".pdf"))
        self.assertEqual(documents.ROLES["financial"], ("Финансовый отчёт", ".pdf"))
        self.assertEqual(len(documents.ROLES), 10)
        files = {".pdf": text_pdf(), ".docx": office(".docx"), ".xlsx": workbook()}
        self.assertEqual(
            documents.ALLOWED_SUFFIXES, dict.fromkeys(documents.ROLES, tuple(files))
        )
        for role in documents.ROLES:
            for suffix, data in files.items():
                with self.subTest(role=role, suffix=suffix):
                    name = "input" + suffix.upper()
                    doc = load_document(role, name, data)
                    self.assertEqual((doc.role, doc.name), (role, name))
                    self.assertTrue(doc.fragments[0].id.startswith(role + ":"))
                    self.assertEqual(doc.pages, int(suffix == ".pdf"))

    def test_rejects_spoofed_signatures_and_structures(self):
        word, book, pdf = office(".docx"), workbook(), text_pdf()
        for name, data in (
            ("input.docx", book),
            ("input.xlsx", word),
            ("input.xlsx", pdf),
            ("input.pdf", word),
            ("input.docx", b"prefix" + word),
            ("input.docx", b"PK\x03\x04prefix" + word),
            ("input.pdf", b"prefix" + pdf),
            ("input.pdf", pdf + b"PK\x03\x04suffix"),
            ("input.pdf", b"%PDF-1.4\n%%EOF"),
            ("input.docx", office(".docx", **{"xl/workbook.xml": "<workbook/>"})),
            ("input.docx", office(".docx", **{"[Content_Types].xml": "<Types/>"})),
            ("input.docx", office(".docx", **{"_rels/.rels": "<Relationships/>"})),
            (
                "input.docx",
                office(
                    ".docx",
                    **{
                        "word/document.xml": f'<fake xmlns="{WORD}"><body><p><t>text</t></p></body></fake>'
                    },
                ),
            ),
            (
                "input.xlsx",
                office(
                    ".xlsx",
                    **{
                        "xl/worksheets/sheet1.xml": f'<fake xmlns="{SHEET}"><sheetData><row r="1"><c r="A1"><v>2</v></c></row></sheetData></fake>'
                    },
                ),
            ),
            ("input.pdf.zip", pdf),
            (".pdf", pdf),
            ("input.docx", b""),
        ):
            with (
                self.subTest(name=name, size=len(data)),
                self.assertRaises(DocumentError),
            ):
                load_document("report" if "pdf" in name else "application", name, data)
        with self.assertRaises(DocumentError):
            load_document("unknown", "input.docx", word)

    def test_docx_table_rows_do_not_duplicate_cell_paragraphs(self):
        doc = load_document("application", "data.docx", word_table())
        self.assertEqual(len(doc.fragments), 4)
        start, reference, total, end = doc.fragments
        self.assertEqual((start.id, end.id), ("application:1", "application:8"))
        self.assertEqual(reference.id, "application:t1:r1")
        self.assertEqual(total.location, "таблица 2, строка 2")
        self.assertFalse(reference.cells)
        self.assertEqual(contract_reference(doc).value, "00123")
        self.assertEqual(str(amount(doc).value), "123.45")

    def test_nonbudget_xlsx_keeps_numbers_and_real_cell_addresses(self):
        data = workbook()
        doc = load_document("contract", "data.xlsx", data, archive=True)
        self.assertEqual(contract_reference(doc).value, "00123")
        self.assertEqual(str(amount(doc).value), "123.45")
        self.assertEqual(doc.fragments[1].cells[1].id, "contract:2:D6")
        self.assertIn("D6", doc.fragments[1].cells[1].location)
        budget = load_document("budget", "data.xlsx", data)
        self.assertEqual(budget.fragments[1].text, "Итого:")
        self.assertEqual(budget.fragments[1].cells[1].id, "budget:2:D6")
        self.assertEqual(budget.fragments[1].cells[1].number, "123.45")

    def test_budget_word_keeps_paragraphs_and_table_coordinates(self):
        doc = load_document("budget", "data.docx", word_table())
        self.assertEqual(
            [part.id for part in doc.fragments],
            ["budget:1", "budget:t1:r1", "budget:t2:r2", "budget:8"],
        )
        cell = doc.fragments[2].cells[1]
        self.assertEqual(cell.id, "budget:t2:r2:B2")
        self.assertEqual(cell.location, "таблица 2, строка 2, столбец 2")
        self.assertEqual(cell.number, "123.45")

    def test_tesseract_preserves_column_spaces_only_for_budget(self):
        data = mixed_pdf()
        table = "  Работа     Часы   Цена    Сумма\n  Сборка     2      100     200"
        options = []

        def recognize(*args, **kwargs):
            if args[0] == "tesseract":
                options.append(args[2:])
                return table
            return command(*args, **kwargs)

        with (
            patch.object(documents, "command", side_effect=recognize),
            patch("auditor.table_formats.pdf_table_rows", wraps=pdf_table_rows) as rows,
        ):
            load_document("report", "scan.pdf", data)
            rows.assert_not_called()
            doc = load_document("budget", "scan.pdf", data)
        default = ("stdout", "-l", "rus+eng", "--psm", "3")
        self.assertEqual(
            options, [default, (*default, "-c", "preserve_interword_spaces=1")]
        )
        rows.assert_any_call(table, "budget", 1, ocr=True)
        cells = [cell for part in doc.fragments for cell in part.cells]
        self.assertEqual((cells[-1].id, cells[-1].number), ("budget:p1:r2:D2", "200"))

    def test_budget_pdf_preserves_layout_positions_and_deduplicates_ocr(self):
        table = "Работа     Часы   Цена    Сумма\nСборка     2      100     200"
        for native in (True, False):
            with self.subTest(native=native):
                layer = "Заголовок\n\n" + (table if native else "")
                engine = Mock()
                engine.recognize.return_value = (
                    "Заголовок\n\n" + table + "\n\nПримечание"
                )

                def with_layout(*args, layer=layer, **kwargs):
                    if args[0] == "pdftotext":
                        return layer + "\fPage two\f"
                    return command(*args, **kwargs)

                with patch.object(documents, "command", side_effect=with_layout):
                    doc = load_document(
                        "budget", "table.pdf", mixed_pdf(), page_ocr=engine
                    )
                rows = [part for part in doc.fragments if part.cells]
                self.assertEqual(
                    [row.id for row in rows[:2]], ["budget:p1:r3", "budget:p1:r4"]
                )
                self.assertEqual(len([row for row in rows if "Сборка" in row.text]), 1)
                cell = rows[1].cells[-1]
                self.assertEqual((cell.id, cell.number), ("budget:p1:r4:D4", "200"))
                self.assertEqual((cell.page, cell.ocr), (1, not native))
                text = [part.text for part in doc.fragments if not part.cells]
                self.assertEqual(text, ["Заголовок", table, "Примечание", "Page two"])
                self.assertEqual(doc.ocr_sources, {1: "local_http"})

    def test_limits_apply_to_content_including_cells(self):
        self.assertEqual(documents.MAX_FILE, 20 * 1024**2)
        self.assertEqual(documents.MAX_PDF_PAGES, 60)
        doc = load_document("report", "long.pdf", text_pdf(60), archive=True)
        self.assertEqual(doc.fragments[-1].id, "report:60:1")
        with self.assertRaises(DocumentError):
            load_document("report", "long.pdf", text_pdf(61), archive=True)
        with (
            patch.object(documents, "MAX_FRAGMENTS", 5),
            self.assertRaises(DocumentError),
        ):
            load_document("budget", "input.xlsx", workbook())
        with patch.object(documents, "MAX_FILE", 5), self.assertRaises(DocumentError):
            load_document("report", "input.pdf", text_pdf())

    def test_long_archive_text_is_bounded_across_pages(self):
        data = text_pdf(60)

        def with_layout(*args, **kwargs):
            if args[0] == "pdftotext":
                return ("\n\n".join(["a" * 400] * 5) + "\f") * 60
            return command(*args, **kwargs)

        with patch.object(documents, "command", side_effect=with_layout):
            doc = load_document("contract", "long.pdf", data, archive=True)
            self.assertEqual(len(doc.fragments), 300)
            self.assertEqual(doc.fragments[-1].id, "contract:60:5")
            with (
                patch.object(documents, "MAX_TEXT", 119_999),
                self.assertRaises(DocumentError),
            ):
                load_document("contract", "long.pdf", data, archive=True)
