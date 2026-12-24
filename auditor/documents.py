import hashlib
import io
import os
import posixpath
import re
import shutil
import struct
import subprocess
from dataclasses import dataclass, field
from decimal import Decimal
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from .ocr_layout import RasterCheck, inspect_raster, numeric_lines, uncontested

ROLES = {
    "application": ("Заявка", ".docx"),
    "specification": ("Техническое задание", ".docx"),
    "budget": ("Калькуляция", ".xlsx"),
    "report": ("Итоговый отчёт", ".pdf"),
}
REQUIRED_ROLES = tuple(ROLES)
ROLES.update(
    {
        "act": ("Акт", ".pdf"),
        "invoice": ("Счёт", ".pdf"),
        "upd": ("УПД", ".pdf"),
        "payment": ("Платёжное поручение", ".pdf"),
        "contract": ("Договор", ".pdf"),
        "financial": ("Финансовый отчёт", ".pdf"),
    }
)
ARCHIVE_ROLES = ("contract", "financial", "report")
PRIMARY_ROLES = ("act", "invoice", "upd", "payment")
ALLOWED_SUFFIXES = dict.fromkeys(ROLES, (".pdf", ".docx", ".xlsx"))
MAX_FILE = 20 * 1024**2
MAX_PDF_PAGES = 60
# На 60 страниц в среднем по 20 фрагментов, 4000 символов и 3 секунды.
# В общий объём входят строки таблиц и каждое значение ячейки.
MAX_FRAGMENTS = 1_200
MAX_TEXT = 240_000
MAX_PART_TEXT = 9_000
MAX_PDF_SECONDS = 180
MAX_SCAN_BYTES = 64 * 1024**2
ARCHIVE_IMAGE_OCR_SECONDS = 35.0
ARCHIVE_IMAGE_CALL_TIMEOUT = 8.0
MAX_ARCHIVE_IMAGES = 32
MAX_ARCHIVE_IMAGES_PER_PAGE = 4
MAX_ARCHIVE_IMAGE_PIXELS = 25_000_000
MAX_ARCHIVE_IMAGE_SIDE = 8_000
MAX_ARCHIVE_IMAGE_BYTES = 8 * 1024**2
MIN_ARCHIVE_IMAGE_WIDTH = 160
MIN_ARCHIVE_IMAGE_HEIGHT = 80
MIN_ARCHIVE_IMAGE_PIXELS = 25_000
MAX_ARCHIVE_IMAGE_ASPECT = 10.0
MAX_ARCHIVE_IMAGE_FRAGMENTS = 200
MAX_ARCHIVE_IMAGE_TEXT = 40_000
ARCHIVE_FINANCIAL_OCR_SECONDS = 25.0
MAX_ARCHIVE_FINANCIAL_PAGES = 20
MAX_FINANCIAL_SPARSE_LINES = 3
MAX_FINANCIAL_SPARSE_CHARS = 160
MAX_FINANCIAL_EDO_LINES = 15
MAX_FINANCIAL_EDO_CHARS = 1_200
MIN_FINANCIAL_RASTER_SIDE = 600
MIN_FINANCIAL_RASTER_PIXELS = 500_000
MAX_FINANCIAL_TOP_PIXELS = 50_000_000
MAX_FINANCIAL_TOP_SIDE = 10_000
_EDO_ID_RE = re.compile(
    r"(?:идентификатор|сертификат|отпечаток|владелец|\bguid\b|\buuid\b"
    r"|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
    re.IGNORECASE,
)
_EDO_SIGN_RE = re.compile(r"(?:подпис\w*|\bэцп\b|\bукэп\b|\bкэп\b|\bэп\b)", re.IGNORECASE)
_EDO_ELEC_RE = re.compile(
    r"(?:подписан\w*|электронн\w*|\bэдо\b|квалифицированн\w*)", re.IGNORECASE
)
_FINANCIAL_CONTENT_RE = re.compile(
    r"\b(?:итого|всего|калькуляц\w*|фактическ\w*|табел\w*|к\s+оплате|сумм\w*"
    r"|стоимост\w*|расход\w*|затрат\w*|руб(?:л\w*|\.)?|ндс|коп(?:е\w*|\.)?"
    r"|выполненн\w*\s+работ|оказанн\w*\s+услуг)\b",
    re.IGNORECASE,
)
_PDFIMAGES_ROW = re.compile(
    r"^\s*(\d+)\s+(\d+)\s+(\S+)\s+(\d{1,7})\s+(\d{1,7})"
    r"(?:\s+\S+\s+\d+\s+\d+\s+\S+\s+\S+\s+(\d+|-)\s+(?:\d+|-))?",
    re.MULTILINE,
)

WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
SHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RELATIONSHIPS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL = "{" + RELATIONSHIPS + "}"
PACKAGE_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
CONTENT_TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"
OFFICE_PARTS = {
    ".docx": ("word/document.xml", "wordprocessingml.document"),
    ".xlsx": ("xl/workbook.xml", "spreadsheetml.sheet"),
}
NUMBER = re.compile(
    r"[+−-]?(?:[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3})+|[0-9]+)(?:[,.][0-9]+)?"
)


class DocumentError(ValueError):
    pass


@dataclass
class Fragment:
    id: str
    location: str
    text: str
    page: int | None = None
    ocr: bool = False
    number: str | None = None
    formula: str | None = None
    cells: list["Fragment"] = field(default_factory=list)

    def public(self):
        value: dict[str, object] = {
            "id": self.id,
            "location": self.location,
            "text": self.text,
        }
        if self.page is not None:
            value.update(page=self.page, ocr=self.ocr)
        if self.number is not None:
            value["number"] = self.number
        if self.formula is not None:
            value["formula"] = self.formula
        if self.cells:
            value["cells"] = [cell.public() for cell in self.cells]
        return value


@dataclass
class Document:
    role: str
    name: str
    fragments: list[Fragment]
    pages: int = 0
    scans: dict[int, bytes] = field(default_factory=dict)
    ocr_sources: dict[int, str] = field(default_factory=dict)
    raster_pages: set[int] = field(default_factory=set)
    unverified_raster_pages: set[int] = field(default_factory=set)

    def meta(self):
        return {
            "id": self.role,
            "name": self.name,
            "role": ROLES[self.role][0],
            "fragments": len(self.fragments),
            "pages": self.pages,
            "ocr_pages": sorted(self.scans),
        }

    def public(self):
        return {
            **self.meta(),
            "content": [fragment.public() for fragment in self.fragments],
            "ocr_sources": self.ocr_sources,
            "raster_pages": sorted(self.raster_pages),
            "unverified_raster_pages": sorted(self.unverified_raster_pages),
        }


def parse_number(value):
    value = value.strip()
    if not NUMBER.fullmatch(value):
        raise ValueError("Ожидается десятичное число.")
    normalized = (
        re.sub(r"[ \u00a0\u202f]", "", value).replace("−", "-").replace(",", ".")
    )
    whole, _, fraction = normalized.lstrip("+-").partition(".")
    if len(whole) > 24 or len(fraction) > 12:
        raise ValueError("Число выходит за допустимую точность.")
    return Decimal(normalized)


def xml_part(archive, name):
    raw = archive.read(name)
    if b"<!DOCTYPE" in raw.replace(b"\0", b"").upper():
        raise DocumentError("DOCTYPE в офисном документе не поддерживается.")
    return ET.fromstring(raw)


def validate_office(archive, suffix):
    entries = archive.infolist()
    if len(entries) > 2000 or sum(entry.file_size for entry in entries) > 48 * 1024**2:
        raise DocumentError("Слишком большой объём данных внутри офисного файла.")
    names = {entry.filename.casefold() for entry in entries}
    path, kind = OFFICE_PARTS[suffix]
    if (
        len(names) != len(entries)
        or not any(entry.header_offset == 0 for entry in entries)
        or {part for part, _ in OFFICE_PARTS.values() if part in names} != {path}
        or any(entry.flag_bits & 1 for entry in entries)
    ):
        raise DocumentError("Структура офисного файла не соответствует расширению.")

    types = xml_part(archive, "[Content_Types].xml")
    rels = xml_part(archive, "_rels/.rels")
    declared = [
        item.get("ContentType")
        for item in types.findall(CONTENT_TYPES + "Override")
        if item.get("PartName") == "/" + path
    ]
    targets = [
        item.get("Target", "").removeprefix("/")
        for item in rels.findall(PACKAGE_REL + "Relationship")
        if item.get("Type") == RELATIONSHIPS + "/officeDocument"
        and item.get("TargetMode", "Internal") == "Internal"
    ]
    mime = f"application/vnd.openxmlformats-officedocument.{kind}.main+xml"
    if (
        types.tag != CONTENT_TYPES + "Types"
        or rels.tag != PACKAGE_REL + "Relationships"
        or declared != [mime]
        or targets != [path]
    ):
        raise DocumentError("Тип офисного документа не соответствует расширению.")


def word_paragraph(paragraph):
    return "".join(
        node.text or "" if node.tag == WORD + "t" else " "
        for node in paragraph.iter()
        if node.tag in {WORD + "t", WORD + "tab", WORD + "br"}
    ).strip()


def word_blocks(parent):
    for node in parent:
        if node.tag in {WORD + "p", WORD + "tbl"}:
            yield node
        else:
            yield from word_blocks(node)


def word_text_rows(table, role, table_index):
    for index, row in enumerate(table.findall(WORD + "tr"), 1):
        # Табуляция сохраняет границы колонок для правил и связывает метку со значением.
        text = "\t".join(
            " ".join(word_paragraph(p) for p in cell.iter(WORD + "p")).strip()
            for cell in row.findall(WORD + "tc")
        ).strip()
        if text:
            yield Fragment(
                f"{role}:t{table_index}:r{index}",
                f"таблица {table_index}, строка {index}",
                text,
            )


def docx(archive, role):
    root = xml_part(archive, "word/document.xml")
    body = root.find(WORD + "body")
    if root.tag != WORD + "document" or body is None:
        raise DocumentError("В DOCX нет основного текста.")
    index = table_index = 0
    for block in word_blocks(body):
        if block.tag == WORD + "tbl":
            table_index += 1
            if role == "budget":
                from .table_formats import docx_table_rows

                yield from docx_table_rows(block, role, table_index)
            else:
                yield from word_text_rows(block, role, table_index)
            # В нумерацию абзацев исходного DOCX входят и абзацы таблиц.
            index += sum(1 for _ in block.iter(WORD + "p"))
        else:
            index += 1
            if text := word_paragraph(block):
                yield Fragment(f"{role}:{index}", f"абзац {index}", text)


def date_styles(archive):
    if "xl/styles.xml" not in archive.namelist():
        return set()
    styles = xml_part(archive, "xl/styles.xml")
    date_formats = (
        set(range(14, 23))
        | set(range(27, 37))
        | set(range(45, 48))
        | set(range(50, 59))
    )
    for fmt in styles.findall(f"{SHEET}numFmts/{SHEET}numFmt"):
        cleaned = re.sub(r'"[^"]*"|\\.|\[[^]]*\]', "", fmt.get("formatCode", ""))
        if re.search(r"[ydhs]", cleaned, re.IGNORECASE):
            date_formats.add(int(fmt.get("numFmtId", "0")))
    return {
        index
        for index, style in enumerate(styles.findall(f"{SHEET}cellXfs/{SHEET}xf"))
        if int(style.get("numFmtId", "0")) in date_formats
    }


def sheet_text(node):
    return (
        "".join(run.text or "" for run in node.iter(SHEET + "t"))
        if node is not None
        else ""
    )


def workbook_cells(shared, dates, row_ref, sheet_name, row):
    cells = []
    addresses = set()
    for cell in row.findall(SHEET + "c"):
        address = cell.get("r", "")
        match = re.fullmatch(r"[A-Z]{1,3}([1-9][0-9]{0,6})", address)
        if address in addresses or not match:
            raise DocumentError("В книге найдена ячейка без корректного адреса.")
        addresses.add(address)
        if match[1] != row.get("r"):
            raise DocumentError("Адрес ячейки не соответствует строке.")
        raw = cell.findtext(SHEET + "v", default="")
        formula_node = cell.find(SHEET + "f")
        formula = "=" + (formula_node.text or "…") if formula_node is not None else None
        kind = cell.get("t", "n")
        value = raw
        number = None
        if kind == "s":
            shared_index = int(raw)
            if not 0 <= shared_index < len(shared):
                raise DocumentError("Некорректная ссылка на строку Excel.")
            value = shared[shared_index]
        elif kind == "inlineStr":
            value = sheet_text(cell.find(SHEET + "is"))
        elif kind == "b":
            value = "ИСТИНА" if raw == "1" else "ЛОЖЬ"
        elif kind == "n" and raw:
            if int(cell.get("s", "0")) in dates:
                value = f"{raw} (серийная дата Excel)"
            elif re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]*)?(?:[Ee][+-]?[0-9]{1,3})?", raw):
                exact = Decimal(raw)
                exponent = exact.as_tuple().exponent
                if (
                    -12 <= exact.adjusted() <= 23
                    and isinstance(exponent, int)
                    and abs(exponent) <= 25
                ):
                    try:
                        number = format(parse_number(format(exact, "f")), "f")
                    except ValueError:
                        pass
        if kind in {"s", "inlineStr", "str"} and formula is None:
            try:
                number = format(parse_number(value), "f")
            except ValueError:
                pass
        if value.strip() or formula:
            if len(cells) >= MAX_FRAGMENTS or len(value) > MAX_PART_TEXT:
                raise DocumentError("Слишком много данных в строке Excel.")
            text = (
                value
                if not formula
                else f"{formula} → {value}"
                if value
                else f"{formula} (без кэша)"
            )
            cells.append(
                Fragment(
                    f"{row_ref}:{address}",
                    f"лист «{sheet_name}», {address}",
                    text,
                    number=number,
                    formula=formula,
                )
            )
    return cells


def xlsx(archive, role):
    book = xml_part(archive, "xl/workbook.xml")
    rels = xml_part(archive, "xl/_rels/workbook.xml.rels")
    if book.tag != SHEET + "workbook" or rels.tag != PACKAGE_REL + "Relationships":
        raise DocumentError("Некорректная структура книги Excel.")
    targets = {
        node.get("Id"): node.get("Target", "")
        for node in rels.findall(PACKAGE_REL + "Relationship")
        if node.get("TargetMode", "Internal") == "Internal"
        and node.get("Type") == RELATIONSHIPS + "/worksheet"
    }
    shared = []
    if "xl/sharedStrings.xml" in archive.namelist():
        shared = [
            sheet_text(node) for node in xml_part(archive, "xl/sharedStrings.xml")
        ]
    dates = date_styles(archive)
    row_index = 0
    paths = set()
    for sheet in book.findall(f"{SHEET}sheets/{SHEET}sheet"):
        name = sheet.get("name", "")
        target = targets[sheet.attrib[REL + "id"]]
        path = posixpath.normpath(posixpath.join("xl", target)).lstrip("/")
        if not name or not path.startswith("xl/") or path in paths:
            raise DocumentError("Некорректный путь к листу Excel.")
        paths.add(path)
        xml = xml_part(archive, path)
        if xml.tag != SHEET + "worksheet":
            raise DocumentError("Некорректная структура листа Excel.")
        row_numbers = set()
        for row in xml.findall(f"{SHEET}sheetData/{SHEET}row"):
            number = row.get("r", "")
            if number in row_numbers:
                raise DocumentError("Повторяется номер строки листа Excel.")
            row_numbers.add(number)
            ref = f"{role}:{row_index + 1}"
            cells = workbook_cells(shared, dates, ref, name, row)
            if cells:
                row_index += 1
                if role == "budget":
                    label = " | ".join(
                        cell.text
                        for cell in cells
                        if cell.number is None and not cell.formula
                    )
                else:
                    label = " ".join(cell.text for cell in cells)
                yield Fragment(
                    ref, f"лист «{name}», строка {number}", label, cells=cells
                )


def command(*args, timeout: float = 30):
    try:
        completed = subprocess.run(
            args,
            capture_output=True,
            check=True,
            timeout=timeout,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8", "OMP_THREAD_LIMIT": "1"},
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise DocumentError(f"Не удалось обработать PDF ({args[0]}).") from error
    return completed.stdout.decode("utf-8", errors="replace")


def pdf_blocks(text):
    blocks = [
        "\n".join(line.strip() for line in block.splitlines()).strip()
        for block in re.split(r"\n[ \t]*\n+", text.strip())
    ]
    return [block for block in blocks if re.search(r"\w", block)]


def ocr_layer(text, native_text, *, budget=False):
    if budget:
        # У калькуляции знак и десятичный разделитель входят в цитату.
        original = {" ".join(s.split()) for s in native_text.splitlines()}
        return "\n".join(
            "" if " ".join(line.split()) in original else line
            for line in text.splitlines()
        )

    def comparable(value):
        return "".join(char for char in value.casefold() if char.isalnum())

    layer = comparable(native_text)
    # Не сдвигаем номера строк и столбцов в слое распознавания.
    return "\n".join(
        "" if comparable(line) in layer else line for line in text.splitlines()
    )


def _tesseract(run, image, budget, layout, *, language="rus+eng"):
    options = ("-l", language, "--psm", "3")
    if budget:
        options += ("-c", "preserve_interword_spaces=1")
    if not layout:
        return run("tesseract", str(image), "stdout", *options), None
    # Один и тот же проход для цитат и координат, в каталоге временного PDF.
    run("tesseract", str(image), str(image.with_suffix("")), *options, "txt", "tsv")
    try:
        text = image.with_suffix(".txt").read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise DocumentError("Не удалось прочитать текст скана.") from error
    try:
        tsv = image.with_suffix(".tsv").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        tsv = None
    return text, tsv


def _gray_page(run, path, page, scale=1800):
    prefix = path.with_name("coverage")
    gray = prefix.with_suffix(".pgm")
    try:
        run(
            "pdftoppm",
            "-f",
            str(page),
            "-l",
            str(page),
            "-r",
            "200",
            "-scale-to",
            str(scale),
            "-gray",
            "-singlefile",
            str(path),
            str(prefix),
        )
        return gray.read_bytes()
    except (DocumentError, OSError):
        return b""
    finally:
        gray.unlink(missing_ok=True)


def recognize_page(document, page, layer, image, page_ocr, run):
    budget = document.role == "budget"
    if page_ocr is not None:
        recognized = page_ocr.recognize(document.scans[page])
        extra = ocr_layer(recognized, layer, budget=budget)
        blocks = pdf_blocks(extra)
        if (
            0 < len(blocks) <= MAX_FRAGMENTS
            and sum(map(len, blocks)) <= MAX_TEXT
            and all(len(block) <= MAX_PART_TEXT for block in blocks)
        ):
            document.ocr_sources[page] = "local_http"
            return extra, recognized, None
    document.ocr_sources[page] = (
        "tesseract_fallback" if page_ocr is not None else "tesseract"
    )
    try:
        layout = budget and (not layer.strip() or len(re.findall(r"\d+", layer)) >= 2)
        recognized, tsv = _tesseract(run, image, budget, layout)
    except DocumentError:
        if page not in document.raster_pages:
            raise
        return "", "", None
    return ocr_layer(recognized, layer, budget=budget), recognized, tsv


def _budget_scan(
    document,
    page,
    layer,
    recognized,
    rows,
    tsv,
    path,
    run,
    *,
    gray=None,
    cells=None,
    scale=2400,
    advise_grid=None,
):
    from .rules_budget import TableCell, header
    from .table_formats import pdf_table_rows

    # Сравниваем целые строки до удаления дубликатов, не достраиваем
    # ячейки одного источника по цифрам из другого.
    source, scan = numeric_lines(layer), numeric_lines(recognized)
    if tsv is not None:
        scanned = pdf_table_rows(recognized, "budget", page, ocr=True, tsv=tsv)
    else:
        scanned = pdf_table_rows(recognized, "budget", page, ocr=True)

    def title(table):
        return next(
            (r for r in table if {"price", "amount", "quantity"} <= header(r).keys()),
            None,
        )

    original, recognized_title = title(rows), title(scanned)
    if (
        original
        and recognized_title
        and (
            [c.text.split() for c in original.cells]
            != [c.text.split() for c in recognized_title.cells]
        )
    ):
        document.unverified_raster_pages.add(page)
        return []
    headings = {
        index
        for c in (recognized_title.cells if recognized_title else ())
        if isinstance(c, TableCell)
        for index in c.ocr_lines
    }
    grid = (
        page in document.raster_pages
        and not layer.strip()
        and not rows
        and document.ocr_sources.get(page) in {"tesseract", "tesseract_fallback"}
    )
    if gray is None:
        gray = _gray_page(run, path, page) if (tsv and scanned) or grid else b""
    if grid and gray and cells is None:
        from .ocr_grid import grid_cells

        cells = grid_cells(gray)

    @cache
    def second():
        return _gray_page(run, path, page, scale)

    check = (
        inspect_raster(gray, tsv, layer=recognized, headings=headings)
        if gray and scanned and tsv
        else RasterCheck()
    )

    def read_isolated(*, partial):
        from .ocr_grid import read_grid, verifier_for

        model = os.getenv("AUDIT_NUMERIC_OCR") if partial else None
        try:
            return read_grid(
                gray,
                recognized,
                tsv,
                page,
                run,
                path.parent,
                second,
                cells=cells,
                partial=partial,
                confirm=verifier_for(model) if model else None,
            )

        except (DocumentError, OSError):
            return []

    isolated_grid = grid and gray and cells and not check.complete
    if isolated_grid:
        isolated = read_isolated(partial=False)
        if isolated:
            if any(
                isinstance(c, TableCell) and c.disputed
                for row in isolated
                for c in row.cells
            ):
                document.unverified_raster_pages.add(page)
            return isolated
    if (
        grid
        and gray
        and tsv
        and document.pages == 1
        and (not scanned or not check.complete or check.disputed)
        and os.getenv("AUDIT_GRID_SEMANTICS", "1") == "1"
    ):
        from .ocr_preprocess import read_supported_grid

        try:
            recovered = read_supported_grid(
                path, gray, recognized, tsv, page, run, second, cells, advise_grid
            )
        except (DocumentError, OSError):
            recovered = []
        if recovered:
            disputed = any(c.disputed for row in recovered for c in row.cells)

            # Можно заменить только разметку. Сохраняем число строк,
            # порядок и все токены первого чтения в каждой ячейке.
            def tokens(table):
                return [[c.text.split() for c in r.cells] for r in table]

            if not scanned or (not disputed and tokens(scanned) == tokens(recovered)):
                if disputed:
                    document.unverified_raster_pages.add(page)
                return recovered
    if (
        isolated_grid
        and not scanned
        and (tsv or not recognized.strip())
        and os.getenv("AUDIT_TABLES_DIR")
    ):
        # Только после обеих полных проверок. Сохраняем исходный OCR
        # для сверки конфликтов, отдельные позиции не доказывают итог.
        isolated = read_isolated(partial=True)
        if isolated:
            document.unverified_raster_pages.add(page)
            return isolated
    if grid and gray and not cells and tsv and not scanned:
        from .ocr_columns import read_columns, secondary_ocr

        @cache
        def read_tsv():
            return secondary_ocr(gray, run, path.parent)

        try:
            columns = read_columns(
                gray, page, recognized, tsv, run, path.parent, read_tsv=read_tsv
            )
        except (DocumentError, OSError):
            columns = []
        if columns:
            if any(
                isinstance(c, TableCell) and c.disputed
                for row in columns
                for c in row.cells
            ):
                document.unverified_raster_pages.add(page)
            return columns
        if root := os.getenv("AUDIT_TABLES_DIR"):
            from .ocr_grid import read_embedded, verifier_for
            from .ocr_structure import read_structure

            model = os.getenv("AUDIT_NUMERIC_OCR")
            try:
                isolated = read_embedded(
                    gray,
                    page,
                    recognized,
                    tsv,
                    run,
                    path.parent,
                    second,
                    read_tsv,
                    verifier_for(model) if model else None,
                )
            except (DocumentError, OSError):
                isolated = []
            if isolated:
                document.unverified_raster_pages.add(page)
                return isolated
            try:
                partial = read_structure(
                    root,
                    gray,
                    page,
                    recognized,
                    tsv,
                    read_tsv,
                    second,
                    run,
                    path.parent,
                )
            except (DocumentError, OSError):
                partial = []
            if partial:
                # The detector may omit an item or the grand total.
                document.unverified_raster_pages.add(page)
                return partial
    bad = check.disputed
    if bad is not None:
        bad.update(
            idx
            for row in scanned
            for cell in row.cells
            if isinstance(cell, TableCell) and cell.disputed
            for idx in cell.ocr_lines
        )
    if not check.complete or bad:
        document.unverified_raster_pages.add(page)
        # При чтении по столбцам каждое число могло прийти из отдельной
        # строки TXT. Спор в любой из них относится ко всей позиции.
        all_rows = bad is None or bool(headings & bad)
        bad = bad or set()

        def dispute(row):
            for cell in row.cells:
                if isinstance(cell, TableCell):
                    cell.disputed = True
                    if tsv:
                        cell.number = None

        affected = set()
        for row in scanned:
            if all_rows or any(
                isinstance(c, TableCell) and not bad.isdisjoint(c.ocr_lines)
                for c in row.cells
            ):
                affected.update(numeric_lines(row.text))
                dispute(row)
        for row in rows:
            if all_rows or any(line in affected for line in numeric_lines(row.text)):
                dispute(row)
    missing = source - scan
    if missing:
        document.unverified_raster_pages.add(page)
        if rows:
            return uncontested(rows, missing)
        # Одиночный номер страницы не относится к операндам.
        if any(
            re.search(r"[+−-]", text) or re.findall(r"\d+", text) != [str(page)]
            for text in missing
        ):
            return uncontested(scanned, missing)
    if rows and source != scan:
        document.unverified_raster_pages.add(page)
        if scanned:
            return scanned
    return rows or scanned


def _parse_pdfimages_list(listing):
    by_page = {}
    object_pages = {}
    for match in _PDFIMAGES_ROW.finditer(listing or ""):
        page = int(match[1])
        kind = match[3]
        width, height = int(match[4]), int(match[5])
        raw_obj = match[6]
        obj_id = int(raw_obj) if raw_obj and raw_obj.isdigit() else None
        by_page.setdefault(page, []).append((kind, width, height, obj_id))
        if kind == "image" and obj_id:
            object_pages.setdefault(obj_id, set()).add(page)
    return by_page, object_pages


def _image_dimensions(raw: bytes) -> tuple[int, int] | None:
    if raw[:8] == b"\x89PNG\r\n\x1a\n" and len(raw) >= 24:
        return struct.unpack(">II", raw[16:24])
    if raw[:2] == b"\xff\xd8":
        i = 2
        length = len(raw)
        while i + 4 <= length:
            if raw[i] != 0xFF:
                i += 1
                continue
            while i < length and raw[i] == 0xFF:
                i += 1
            if i >= length:
                break
            marker = raw[i]
            i += 1
            if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
                continue
            if i + 2 > length:
                break
            seg_len = struct.unpack(">H", raw[i : i + 2])[0]
            if seg_len < 2 or i + seg_len > length:
                break
            if marker in (
                0xC0,
                0xC1,
                0xC2,
                0xC3,
                0xC5,
                0xC6,
                0xC7,
                0xC9,
                0xCA,
                0xCB,
                0xCD,
                0xCE,
                0xCF,
            ) and seg_len >= 7:
                height, width = struct.unpack(">HH", raw[i + 3 : i + 7])
                return width, height
            i += seg_len
    return None


def _image_qualifies(width: int, height: int) -> bool:
    if width < MIN_ARCHIVE_IMAGE_WIDTH or height < MIN_ARCHIVE_IMAGE_HEIGHT:
        return False
    if max(width, height) > MAX_ARCHIVE_IMAGE_SIDE:
        return False
    pixels = width * height
    if not MIN_ARCHIVE_IMAGE_PIXELS <= pixels <= MAX_ARCHIVE_IMAGE_PIXELS:
        return False
    return max(width / height, height / width) <= MAX_ARCHIVE_IMAGE_ASPECT


@dataclass
class _ArchiveImageBudget:
    deadline: float
    max_fragments: int
    max_text: int
    attempts: int = 0
    bytes_read: int = 0
    fragments_emitted: int = 0
    text_emitted: int = 0
    seen_hashes: set[bytes] = field(default_factory=set)
    ocr_unavailable: bool = False

    def remaining(self) -> float:
        return self.deadline - monotonic()


def _archive_report_images(
    page, layer, path, by_page, object_pages, budget: _ArchiveImageBudget
):
    if (
        budget.ocr_unavailable
        or budget.attempts >= MAX_ARCHIVE_IMAGES
        or budget.fragments_emitted >= budget.max_fragments
        or budget.remaining() <= 0.5
    ):
        return []
    entries = by_page.get(page, ())
    if not entries:
        return []
    # Защита от тяжёлых растров / decompression bomb до извлечения со страницы.
    if any(
        w * h > MAX_ARCHIVE_IMAGE_PIXELS or max(w, h) > MAX_ARCHIVE_IMAGE_SIDE
        for _, w, h, _ in entries
    ):
        return []
    candidates_meta = [
        (w, h)
        for kind, w, h, obj_id in entries
        if kind == "image"
        and _image_qualifies(w, h)
        and not (
            obj_id
            and (
                len(object_pages.get(obj_id, ())) >= 3
                or (len(object_pages.get(obj_id, ())) >= 2 and w * h < 150_000)
            )
        )
    ]
    if not candidates_meta:
        return []
    page_dir = path.parent / f"archive-img-{page}"
    page_dir.mkdir(exist_ok=True)
    fragments = []
    try:
        try:
            command(
                "pdfimages",
                "-f",
                str(page),
                "-l",
                str(page),
                "-png",
                "-j",
                str(path),
                str(page_dir / "img"),
                timeout=min(ARCHIVE_IMAGE_CALL_TIMEOUT, budget.remaining()),
            )
        except (DocumentError, OSError):
            return []
        files = []
        for idx, file_path in enumerate(sorted(page_dir.iterdir()), 1):
            if file_path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".tif", ".tiff"}:
                continue
            try:
                size = file_path.stat().st_size
                if size <= 0 or size > MAX_ARCHIVE_IMAGE_BYTES:
                    continue
                raw = file_path.read_bytes()
            except OSError:
                continue
            dims = _image_dimensions(raw)
            if dims is not None and not _image_qualifies(*dims):
                continue
            digest = hashlib.sha256(raw).digest()
            if digest in budget.seen_hashes:
                continue
            area = dims[0] * dims[1] if dims is not None else size
            files.append((area, idx, file_path, digest, size))
        if len(files) > MAX_ARCHIVE_IMAGES_PER_PAGE:
            files = sorted(
                sorted(files, key=lambda item: item[0], reverse=True)[
                    :MAX_ARCHIVE_IMAGES_PER_PAGE
                ],
                key=lambda item: item[1],
            )
        for _, img_num, file_path, digest, size in files:
            if (
                budget.ocr_unavailable
                or budget.attempts >= MAX_ARCHIVE_IMAGES
                or budget.fragments_emitted >= budget.max_fragments
                or budget.bytes_read + size > MAX_SCAN_BYTES
            ):
                break
            left = budget.remaining()
            if left <= 0.5:
                break
            budget.seen_hashes.add(digest)
            budget.bytes_read += size
            budget.attempts += 1
            try:
                recognized = command(
                    "tesseract",
                    str(file_path),
                    "stdout",
                    "-l",
                    "rus+eng",
                    "--psm",
                    "3",
                    timeout=min(ARCHIVE_IMAGE_CALL_TIMEOUT, left),
                )
            except DocumentError as error:
                if isinstance(error.__cause__, FileNotFoundError):
                    budget.ocr_unavailable = True
                    break
                continue
            except OSError:
                budget.ocr_unavailable = True
                break
            extra = ocr_layer(recognized, layer)
            for block_idx, block in enumerate(pdf_blocks(extra), 1):
                if (
                    len(block) > MAX_PART_TEXT
                    or budget.fragments_emitted >= budget.max_fragments
                    or budget.text_emitted + len(block) > budget.max_text
                ):
                    break
                budget.fragments_emitted += 1
                budget.text_emitted += len(block)
                fragments.append(
                    Fragment(
                        f"report:{page}:img{img_num}:{block_idx}",
                        f"стр. {page}, иллюстрация {img_num}, фрагмент {block_idx}",
                        block,
                        page=page,
                        ocr=True,
                    )
                )
    finally:
        shutil.rmtree(page_dir, ignore_errors=True)
    return fragments


def _is_sparse_financial_layer(layer: str) -> bool:
    lines = [line.strip() for line in layer.splitlines() if line.strip()]
    if not lines:
        return False
    joined = " ".join(lines)
    if len(lines) <= MAX_FINANCIAL_SPARSE_LINES and len(joined) <= MAX_FINANCIAL_SPARSE_CHARS:
        return True
    if len(lines) <= MAX_FINANCIAL_EDO_LINES and len(joined) <= MAX_FINANCIAL_EDO_CHARS:
        return (
            bool(_EDO_ID_RE.search(joined))
            and bool(_EDO_SIGN_RE.search(joined))
            and bool(_EDO_ELEC_RE.search(joined))
            and not _FINANCIAL_CONTENT_RE.search(joined)
        )
    return False


def _archive_financial_top_ocr(
    page, layer, path, by_page, budget: _ArchiveImageBudget
):
    if (
        budget.ocr_unavailable
        or budget.attempts >= MAX_ARCHIVE_FINANCIAL_PAGES
        or budget.fragments_emitted >= budget.max_fragments
        or budget.remaining() <= 0.5
        or not _is_sparse_financial_layer(layer)
    ):
        return []
    entries = by_page.get(page, ())
    if not entries:
        return []
    # Для ограниченного рендера верхней полоски pdftoppm допускаем сканы 400-600 dpi
    # до 50 Мп и стороны до 10 000 пикс., но отсекаем более тяжёлые растры.
    if any(
        w * h > MAX_FINANCIAL_TOP_PIXELS or max(w, h) > MAX_FINANCIAL_TOP_SIDE
        for _, w, h, _ in entries
    ):
        return []
    has_large_raster = any(
        kind == "image"
        and w >= MIN_FINANCIAL_RASTER_SIDE
        and h >= MIN_FINANCIAL_RASTER_SIDE
        and w * h >= MIN_FINANCIAL_RASTER_PIXELS
        for kind, w, h, _ in entries
    )
    if not has_large_raster:
        return []
    prefix = path.with_name(f"financial-top-{page}")
    top_png = prefix.with_suffix(".png")
    fragments = []
    try:
        left = budget.remaining()
        if left <= 0.5:
            return []
        try:
            command(
                "pdftoppm",
                "-f",
                str(page),
                "-l",
                str(page),
                "-scale-to",
                "2300",
                "-H",
                "620",
                "-png",
                "-singlefile",
                str(path),
                str(prefix),
                timeout=min(ARCHIVE_IMAGE_CALL_TIMEOUT, left),
            )
            size = top_png.stat().st_size
        except (DocumentError, OSError):
            return []
        if (
            size <= 0
            or size > MAX_ARCHIVE_IMAGE_BYTES
            or budget.bytes_read + size > MAX_SCAN_BYTES
        ):
            return []
        left = budget.remaining()
        if left <= 0.5:
            return []
        budget.bytes_read += size
        budget.attempts += 1
        try:
            recognized = command(
                "tesseract",
                str(top_png),
                "stdout",
                "-l",
                "rus+eng",
                "--psm",
                "6",
                timeout=min(ARCHIVE_IMAGE_CALL_TIMEOUT, left),
            )
        except DocumentError as error:
            if isinstance(error.__cause__, FileNotFoundError):
                budget.ocr_unavailable = True
            return []
        except OSError:
            budget.ocr_unavailable = True
            return []
        extra = ocr_layer(recognized, layer)
        for block_idx, block in enumerate(pdf_blocks(extra), 1):
            if (
                len(block) > MAX_PART_TEXT
                or budget.fragments_emitted >= budget.max_fragments
                or budget.text_emitted + len(block) > budget.max_text
            ):
                break
            budget.fragments_emitted += 1
            budget.text_emitted += len(block)
            fragments.append(
                Fragment(
                    f"financial:{page}:top:{block_idx}",
                    f"стр. {page}, верх скана, фрагмент {block_idx}",
                    block,
                    page=page,
                    ocr=True,
                )
            )
    finally:
        top_png.unlink(missing_ok=True)
    return fragments


def pdf_fragments(
    document,
    pages,
    path,
    run,
    page_ocr,
    archive,
    *,
    small_scans=(),
    advise_grid=None,
    image_listing="",
    pdf_deadline=None,
):
    role = document.role
    scan_bytes = 0
    native_pages = [pdf_blocks(layer) for layer in pages]
    img_by_page = img_obj_pages = None
    img_budget = None
    if archive and role in {"report", "financial"} and document.raster_pages:
        img_by_page, img_obj_pages = _parse_pdfimages_list(image_listing)
        native_count = sum(len(items) for items in native_pages)
        native_text = sum(len(block) for items in native_pages for block in items)
        max_img_frags = max(0, min(MAX_ARCHIVE_IMAGE_FRAGMENTS, MAX_FRAGMENTS - native_count))
        max_img_text = max(0, min(MAX_ARCHIVE_IMAGE_TEXT, MAX_TEXT - native_text))
        seconds = (
            ARCHIVE_IMAGE_OCR_SECONDS
            if role == "report"
            else ARCHIVE_FINANCIAL_OCR_SECONDS
        )
        img_deadline = monotonic() + seconds
        if pdf_deadline is not None:
            img_deadline = min(img_deadline, pdf_deadline)
        img_budget = _ArchiveImageBudget(img_deadline, max_img_frags, max_img_text)
    for page, (layer, native) in enumerate(zip(pages, native_pages), 1):
        blocks = [(block, False) for block in native]
        image_fragments = []
        raster = page in document.raster_pages
        recognized = ""
        tsv = None
        image = None
        # В архивном режиме достаточно текстового слоя. Номер страницы сам по
        # себе не заменяет текст, а пропущенный растр остаётся непроверенным.
        if archive and raster and native and any(c.isalpha() for c in layer):
            document.unverified_raster_pages.add(page)
            if role == "report" and img_budget is not None:
                image_fragments = _archive_report_images(
                    page, layer, path, img_by_page, img_obj_pages, img_budget
                )
            elif role == "financial" and img_budget is not None:
                image_fragments = _archive_financial_top_ocr(
                    page, layer, path, img_by_page, img_budget
                )
        elif not native or raster:
            prefix = path.with_name(f"scan-{page}")
            run(
                "pdftoppm",
                "-f",
                str(page),
                "-l",
                str(page),
                "-r",
                "200",
                "-scale-to",
                "1800",
                "-png",
                "-singlefile",
                str(path),
                str(prefix),
            )
            image = prefix.with_suffix(".png")
            scan_bytes += image.stat().st_size
            if scan_bytes > MAX_SCAN_BYTES:
                raise DocumentError("Слишком большой объём изображений страниц PDF.")
            document.scans[page] = image.read_bytes()
            extra, recognized, tsv = recognize_page(
                document, page, layer, image, page_ocr, run
            )
            if extra:
                blocks.extend((block, True) for block in pdf_blocks(extra))
            if role == "budget" and not blocks and not layer.strip() and raster:
                isolated = _budget_scan(
                    document,
                    page,
                    layer,
                    recognized,
                    [],
                    tsv,
                    path,
                    run,
                    scale=1350 if page in small_scans else 2400,
                    advise_grid=advise_grid,
                )
                if isolated:
                    yield from isolated
                    continue
                document.unverified_raster_pages.add(page)
                yield Fragment(
                    f"{role}:{page}:1",
                    f"стр. {page}, абзац 1",
                    "Текст на растровой странице не распознан.",
                    page=page,
                )
                continue
            if (
                not extra.strip()
                and raster
                and not (role == "budget" and recognized.strip())
            ):
                document.unverified_raster_pages.add(page)
                if not native:
                    blocks.append(("Текст на растровой странице не распознан.", False))
        if not blocks:
            raise DocumentError(f"На странице {page} не удалось прочитать текст.")
        for index, (block, ocr) in enumerate(blocks, 1):
            yield Fragment(
                f"{role}:{page}:{index}",
                f"стр. {page}, абзац {index}",
                block,
                page=page,
                ocr=ocr,
            )
        if image_fragments:
            yield from image_fragments
        if role == "budget":
            from .table_formats import pdf_table_rows

            # Один набор координат на страницу. OCR дополняет текст, но не
            # создаёт второй экземпляр таблицы из исходного слоя.
            rows = pdf_table_rows(layer, role, page) if native else []
            if image is not None:
                rows = _budget_scan(
                    document,
                    page,
                    layer,
                    recognized,
                    rows,
                    tsv,
                    path,
                    run,
                    scale=1350 if page in small_scans else 2400,
                    advise_grid=advise_grid,
                )
            yield from rows


def pdf(data, role, name, page_ocr=None, *, archive=False, advise_grid=None):
    deadline = monotonic() + MAX_PDF_SECONDS

    def remaining():
        seconds = deadline - monotonic()
        if seconds <= 0:
            raise DocumentError("Превышено время обработки PDF.")
        return seconds

    def run(*args):
        return command(*args, timeout=min(30, remaining()))

    document = Document(role, name, [])
    with TemporaryDirectory(prefix="auditor-") as workdir:
        path = Path(workdir) / "document.pdf"
        path.write_bytes(data)
        match = re.search(r"^Pages:\s+(\d+)", run("pdfinfo", str(path)), re.MULTILINE)
        if not match or not 1 <= int(match[1]) <= MAX_PDF_PAGES:
            raise DocumentError(
                f"PDF должен содержать от 1 до {MAX_PDF_PAGES} страниц."
            )
        document.pages = int(match[1])
        pages = run("pdftotext", "-layout", "-enc", "UTF-8", str(path), "-").split("\f")
        if len(pages) != document.pages + 1 or pages[-1].strip():
            raise DocumentError("Не удалось определить границы страниц PDF.")
        listing = run("pdfimages", "-list", str(path))
        document.raster_pages = {
            int(match[1])
            for match in re.finditer(
                r"^\s*(\d+)\s+\d+\s+image[ \t]",
                listing,
                re.MULTILINE,
            )
        }
        # For small originals a second enlargement magnifies interpolation
        # artifacts. Render at 3/4 of the display size instead.
        dimensions = {}
        for match in re.finditer(
            r"^\s*(\d+)\s+\d+\s+image[ \t]+(\d{1,7})[ \t]+(\d{1,7})\b",
            listing,
            re.MULTILINE,
        ):
            dimensions.setdefault(int(match[1]), []).append(
                max(int(match[2]), int(match[3]))
            )
        small = {
            n
            for n, sizes in dimensions.items()
            if len(sizes) == 1 and 0 < sizes[0] <= 1350
        }
        document.fragments = checked_fragments(
            pdf_fragments(
                document,
                pages[:-1],
                path,
                run,
                page_ocr,
                archive,
                small_scans=small,
                advise_grid=advise_grid,
                image_listing=listing,
                pdf_deadline=deadline,
            )
        )
        remaining()
    return document


def checked_fragments(fragments):
    result = []
    count = size = 0
    for fragment in fragments:
        for part in (fragment, *fragment.cells):
            count += 1
            size += len(part.text)
            if count > MAX_FRAGMENTS or size > MAX_TEXT:
                raise DocumentError("Слишком много текста или ячеек для одного аудита.")
            if len(part.text) > MAX_PART_TEXT:
                raise DocumentError("Один из фрагментов слишком длинный для проверки.")
        result.append(fragment)
    if not result:
        raise DocumentError("В документе нет читаемых фрагментов.")
    return result


def load_document(
    role, name, data, *, page_ocr=None, archive: bool = False
) -> Document:
    if not data or len(data) > MAX_FILE:
        raise DocumentError("Файл пуст или больше 20 МиБ.")
    suffix = Path(name).suffix.lower()
    if suffix not in ALLOWED_SUFFIXES.get(role, ()):
        raise DocumentError("Ожидается документ PDF, DOCX или XLSX известного типа.")
    try:
        if suffix == ".pdf":
            if not re.match(rb"%PDF-[12]\.\d[\r\n]", data) or not data[
                -1024:
            ].rstrip().endswith(b"%%EOF"):
                raise DocumentError("Файл не соответствует формату PDF.")
            archive_pdf = archive and role in (*ARCHIVE_ROLES, *PRIMARY_ROLES)
            return pdf(data, role, name, page_ocr, archive=archive_pdf)
        if not data.startswith(b"PK\x03\x04"):
            raise DocumentError("Файл не соответствует формату DOCX или XLSX.")
        with ZipFile(io.BytesIO(data)) as package:
            validate_office(package, suffix)
            reader = xlsx if suffix == ".xlsx" else docx
            return Document(role, name, checked_fragments(reader(package, role)))
    except DocumentError:
        raise
    except (
        BadZipFile,
        ZlibError,
        ET.ParseError,
        LookupError,
        ValueError,
        RuntimeError,
        EOFError,
        OSError,
    ) as error:
        raise DocumentError(
            "Файл повреждён или имеет неподдерживаемую структуру."
        ) from error
