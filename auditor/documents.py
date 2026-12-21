import io
import posixpath
import re
import subprocess
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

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
    }
)
MAX_FILE = 12 * 1024 * 1024
MAX_FRAGMENTS = 220
MAX_TEXT = 85_000
MAX_PDF_PAGES = 20

WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
SHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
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
        value = {"id": self.id, "location": self.location, "text": self.text}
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


def docx(archive, role):
    body = xml_part(archive, "word/document.xml").find(WORD + "body")
    if body is None:
        raise DocumentError("В DOCX нет основного текста.")
    fragments = []
    for index, paragraph in enumerate(body.iter(WORD + "p"), 1):
        text = "".join(
            node.text or "" if node.tag == WORD + "t" else " "
            for node in paragraph.iter()
            if node.tag in {WORD + "t", WORD + "tab", WORD + "br"}
        )
        if text.strip():
            fragments.append(
                Fragment(f"{role}:{index}", f"абзац {index}", text.strip())
            )
    return fragments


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
    for cell in row.findall(SHEET + "c"):
        address = cell.get("r", "")
        if not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,6}", address):
            raise DocumentError("В книге найдена ячейка без корректного адреса.")
        if re.search(r"[0-9]+$", address)[0] != row.get("r"):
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
                if (
                    -12 <= exact.adjusted() <= 23
                    and abs(exact.as_tuple().exponent) <= 25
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
    targets = {
        node.get("Id"): node.get("Target")
        for node in rels
        if node.get("TargetMode") != "External"
        and node.get("Type", "").endswith("/worksheet")
    }
    shared = []
    if "xl/sharedStrings.xml" in archive.namelist():
        shared = [
            sheet_text(node) for node in xml_part(archive, "xl/sharedStrings.xml")
        ]
    dates = date_styles(archive)
    fragments = []
    for sheet in book.findall(f"{SHEET}sheets/{SHEET}sheet"):
        name = sheet.get("name", "")
        target = targets[sheet.get(REL + "id")]
        path = (
            target.lstrip("/")
            if target.startswith("/")
            else posixpath.normpath(f"xl/{target}")
        )
        if not path.startswith("xl/"):
            raise DocumentError("Некорректный путь к листу Excel.")
        xml = xml_part(archive, path)
        for row in xml.findall(f"{SHEET}sheetData/{SHEET}row"):
            number = row.get("r", "")
            ref = f"{role}:{len(fragments) + 1}"
            cells = workbook_cells(shared, dates, ref, name, row)
            if cells:
                label = " | ".join(
                    cell.text
                    for cell in cells
                    if cell.number is None and not cell.formula
                )
                fragments.append(
                    Fragment(ref, f"лист «{name}», строка {number}", label, cells=cells)
                )
    return fragments


def command(*args, timeout=30):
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


def ocr_blocks(text, native_text):
    def comparable(value):
        return "".join(char for char in value.casefold() if char.isalnum())

    layer = comparable(native_text)
    return pdf_blocks(
        "\n".join(
            "" if comparable(line) in layer else line for line in text.splitlines()
        )
    )


def pdf(data, role, name, page_ocr=None):
    document = Document(role, name, [])
    with TemporaryDirectory(prefix="auditor-") as workdir:
        path = Path(workdir) / "document.pdf"
        path.write_bytes(data)
        match = re.search(
            r"^Pages:\s+(\d+)", command("pdfinfo", str(path)), re.MULTILINE
        )
        if not match or not 1 <= int(match[1]) <= MAX_PDF_PAGES:
            raise DocumentError(
                f"PDF должен содержать от 1 до {MAX_PDF_PAGES} страниц."
            )
        document.pages = int(match[1])
        pages = command("pdftotext", "-layout", "-enc", "UTF-8", str(path), "-").split(
            "\f"
        )
        if len(pages) != document.pages + 1 or pages[-1].strip():
            raise DocumentError("Не удалось определить границы страниц PDF.")
        document.raster_pages = {
            int(match[1])
            for match in re.finditer(
                r"^\s*(\d+)\s+\d+\s+image[ \t]",
                command("pdfimages", "-list", str(path)),
                re.MULTILINE,
            )
        }
        for page, layer in enumerate(pages[:-1], 1):
            native = pdf_blocks(layer)
            blocks = [(block, False) for block in native]
            if not native or page in document.raster_pages:
                prefix = str(Path(workdir) / "scan")
                command(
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
                    prefix,
                )
                image = Path(prefix + ".png")
                document.scans[page] = image.read_bytes()
                extra = []
                source = "tesseract"
                if page_ocr is not None:
                    source = "local_http"
                    extra = ocr_blocks(page_ocr.recognize(document.scans[page]), layer)
                    if (
                        len(extra) > MAX_FRAGMENTS
                        or sum(map(len, extra)) > MAX_TEXT
                        or any(len(block) > 9000 for block in extra)
                    ):
                        extra = []
                if not extra:
                    source = (
                        "tesseract_fallback" if page_ocr is not None else "tesseract"
                    )
                    try:
                        recognized = command(
                            "tesseract",
                            str(image),
                            "stdout",
                            "-l",
                            "rus+eng",
                            "--psm",
                            "3",
                        )
                    except DocumentError:
                        if page not in document.raster_pages:
                            raise
                    else:
                        extra = ocr_blocks(recognized, layer)
                document.ocr_sources[page] = source
                blocks.extend((block, True) for block in extra)
                if not extra and page in document.raster_pages:
                    document.unverified_raster_pages.add(page)
                    if not native:
                        blocks.append(
                            ("Текст на растровой странице не распознан.", False)
                        )
            if not blocks:
                raise DocumentError(f"На странице {page} не удалось прочитать текст.")
            for index, (block, ocr) in enumerate(blocks, 1):
                document.fragments.append(
                    Fragment(
                        f"{role}:{page}:{index}",
                        f"стр. {page}, абзац {index}",
                        block,
                        page=page,
                        ocr=ocr,
                    )
                )
    return document


def load_document(role, name, data, *, page_ocr=None):
    if not data or len(data) > MAX_FILE:
        raise DocumentError("Файл пуст или больше 12 МиБ.")
    if not name.lower().endswith(ROLES[role][1]):
        raise DocumentError(f"Ожидается файл {ROLES[role][1]}.")
    try:
        if ROLES[role][1] == ".pdf":
            document = pdf(data, role, name, page_ocr)
        else:
            with ZipFile(io.BytesIO(data)) as archive:
                if (
                    len(archive.infolist()) > 2000
                    or sum(entry.file_size for entry in archive.infolist())
                    > 48 * 1024**2
                ):
                    raise DocumentError(
                        "Слишком большой объём данных внутри офисного файла."
                    )
                fragments = (
                    xlsx(archive, role) if role == "budget" else docx(archive, role)
                )
            document = Document(role, name, fragments)
    except DocumentError:
        raise
    except (
        BadZipFile,
        ET.ParseError,
        KeyError,
        ValueError,
        IndexError,
        RuntimeError,
    ) as error:
        raise DocumentError(
            "Файл повреждён или имеет неподдерживаемую структуру."
        ) from error
    fragments = document.fragments
    if not fragments:
        raise DocumentError("В документе нет читаемых фрагментов.")
    parts = [part for fragment in fragments for part in [fragment, *fragment.cells]]
    if len(parts) > MAX_FRAGMENTS or sum(len(part.text) for part in parts) > MAX_TEXT:
        raise DocumentError("Слишком много текста или ячеек для одного аудита.")
    if any(len(part.text) > 9000 for part in parts):
        raise DocumentError("Один из фрагментов слишком длинный для проверки.")
    return document
