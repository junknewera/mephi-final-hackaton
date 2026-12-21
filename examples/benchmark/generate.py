"""Сборка русскоязычных синтетических комплектов по явным реквизитам."""

import argparse
import os
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from xml.dom.minidom import parseString
from zipfile import ZipFile

import pymupdf
from docx import Document
from docx.shared import Pt, RGBColor
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from .corpus import FILENAMES, PRIMARY_TITLES

TITLE = "Синтетический учебный комплект"
ACT_INVOICE_PAYMENT = ("act", "invoice", "payment")
ALL = tuple(PRIMARY_TITLES)


@dataclass(frozen=True)
class Pack:
    contract: str
    task: str
    supplier: str
    items: tuple[str, str]
    period: tuple[str, str]
    photo: str
    total: int | Decimal
    lines: tuple[tuple, tuple]
    required: tuple[str, ...] = ACT_INVOICE_PAYMENT
    attached: tuple[str, ...] = ACT_INVOICE_PAYMENT
    budget_total: int | None = None
    report_total: int | None = None
    report_contract: str | None = None
    act_total: int | None = None
    invoice_total: int | None = None
    upd_total: int | None = None
    payment_total: int | None = None
    payment_invoice: str | None = None
    partial: bool = False
    report_layout: str = "text"


JUNE = Pack(
    "2605",
    "Монтаж выставочной экспозиции",
    "Макет Стенд",
    ("Монтаж модулей экспозиции", "Установка световых секций"),
    ("10.06.2026", "12.06.2026"),
    "09.06.2026",
    168000,
    ((3, 32000, 96000), (4, 18000, 72000)),
    required=ALL,
    attached=ALL,
    report_layout="scan",
)
PACKS = {
    "01": Pack(
        "147-26",
        "Подготовка интерактивного каталога",
        "Макет Каталог",
        ("Вёрстка карточек", "Тестирование каталога"),
        ("04.03.2026", "08.03.2026"),
        "06.03.2026",
        72000,
        ((4, 12000, 48000), (2, 12000, 24000)),
    ),
    "02": Pack(
        "2026/208",
        "Организация демонстрационной зоны",
        "Макет Демозона",
        ("Подготовка витрин", "Проверка демонстрационных точек"),
        ("20.04.2026", "24.04.2026"),
        "24.04.2026",
        Decimal("105000.25"),
        (
            (2, Decimal("18750.50"), 37501),
            (3, Decimal("22499.75"), Decimal("67499.25")),
        ),
        required=ALL,
        attached=ALL,
    ),
    "03": Pack(
        "33/С-26",
        "Подготовка учебных плакатов",
        "Макет Плакат",
        ("Печать комплектов", "Сборка стендов"),
        ("13.05.2026", "17.05.2026"),
        "15.05.2026",
        80000,
        ((5, 12500, 50000), (2, 15000, 30000)),
    ),
    "04": Pack(
        "74-2026",
        "Тестирование системы навигации",
        "Макет Маршрут",
        ("Тестирование маршрутов", "Проверка терминалов"),
        ("01.07.2026", "05.07.2026"),
        "03.07.2026",
        84000,
        ((3, 15500, 46500), (2, 21000, 42000)),
    ),
    "05": JUNE,
    "06": replace(JUNE, photo="11.06.2026", report_layout="mixed"),
    "07": Pack(
        "К-711",
        "Оформление переговорных зон",
        "Макет Диалог",
        ("Сборка стоек", "Установка экранов"),
        ("17.07.2026", "20.07.2026"),
        "18.07.2026",
        120000,
        ((3, 22000, 66000), (2, 30000, 60000)),
        budget_total=126000,
    ),
    "08": Pack(
        "916/26",
        "Подготовка площадки для лекций",
        "Макет Аудитория",
        ("Монтаж трибун", "Проверка звука"),
        ("10.08.2026", "14.08.2026"),
        "12.08.2026",
        93500,
        ((3, 20500, 61500), (2, 16000, 32000)),
        report_total=98900,
        report_contract="908/26",
    ),
    "09": Pack(
        "09-771",
        "Подготовка учебных макетов",
        "Макет Проекция",
        ("Изготовление корпусов", "Нанесение разметки"),
        ("24.08.2026", "26.08.2026"),
        "25.08.2026",
        114000,
        ((4, 21000, 84000), (2, 15000, 30000)),
        act_total=111000,
    ),
    "10": Pack(
        "Р-510",
        "Монтаж акустических панелей",
        "Макет Акустика",
        ("Изготовление панелей", "Установка креплений"),
        ("02.09.2026", "05.09.2026"),
        "03.09.2026",
        153000,
        ((6, 18500, 111000), (3, 14000, 42000)),
        invoice_total=159000,
        payment_total=150000,
        payment_invoice="790",
    ),
    "11": Pack(
        "445-26",
        "Подготовка демонстрационных моделей",
        "Макет Полигон",
        ("Сборка моделей", "Инвентаризация образцов"),
        ("21.09.2026", "25.09.2026"),
        "23.09.2026",
        108000,
        ((3, 24000, 72000), (2, 18000, 36000)),
        required=("invoice", "upd", "payment"),
        attached=("invoice", "upd", "payment"),
        upd_total=110200,
    ),
    "12": Pack(
        "10/624",
        "Организация лабораторного показа",
        "Макет Практикум",
        ("Подготовка лабораторий", "Проверка оборудования"),
        ("05.10.2026", "09.10.2026"),
        "07.10.2026",
        126000,
        ((4, 24000, 96000), (2, 15000, 30000)),
        required=ALL,
        attached=(),
    ),
    "13": Pack(
        "533/26",
        "Подготовка демонстрационных витрин",
        "Макет Витрина",
        ("Сборка витрин", "Монтаж подсветки"),
        ("19.10.2026", "23.10.2026"),
        "21.10.2026",
        140000,
        ((4, 26000, 104000), (2, 18000, 36000)),
        payment_total=55000,
        partial=True,
    ),
    "14": Pack(
        "Н-226",
        "Размещение учебных указателей",
        "Макет Указатель",
        ("Подготовка указателей", "Разметка зон"),
        ("01.12.2026", "04.12.2026"),
        "01.12.2026",
        62200,
        ((4, 9400, 37600), (3, 8200, 24600)),
        required=(),
        attached=(),
    ),
}


def rubles(value):
    return format(value, ",.2f").replace(",", " ").replace(".", ",") + " руб."


def save_office(path, save):
    buffer = BytesIO()
    save(buffer)
    with ZipFile(buffer) as source, ZipFile(path, "w") as target:
        for entry in source.infolist():
            contents = source.read(entry)
            if entry.filename == "docProps/core.xml":
                # Сохраняем префиксы пространств имён, включая значение xsi:type.
                with parseString(contents) as core:
                    for field in ("created", "modified"):
                        for node in core.getElementsByTagNameNS(
                            "http://purl.org/dc/terms/", field
                        ):
                            node.firstChild.data = "2000-01-01T00:00:00Z"
                    contents = core.toxml(encoding="utf-8")
            entry.date_time = (2000, 1, 1, 0, 0, 0)
            target.writestr(entry, contents)


def word(path, heading, sections):
    document = Document()
    document.core_properties.author = "Учебный проект"
    document.core_properties.title = heading
    style = document.styles["Normal"]
    style.font.name = "DejaVu Sans"
    style.font.size = Pt(11)
    document.add_heading(heading, level=0)
    note = document.add_paragraph(TITLE)
    note.runs[0].font.color.rgb = RGBColor.from_string("264760")
    for title, lines in sections:
        document.add_heading(title, level=2)
        for line in lines:
            document.add_paragraph(line)
    save_office(path, document.save)


def workbook(path, pack):
    book = Workbook()
    book.properties.creator = "Учебный проект"
    sheet = book.active
    sheet.title = "Калькуляция"
    sheet.merge_cells("A1:D1")
    sheet["A1"] = TITLE
    sheet.merge_cells("A2:D2")
    sheet["A2"] = pack.task
    sheet.append(["Наименование", "Количество", "Цена", "Сумма"])
    for name, line in zip(pack.items, pack.lines, strict=True):
        sheet.append([name, *line])
    sheet.append(["Итого", None, None, pack.budget_total or pack.total])
    for column, width in zip("ABCD", (47, 16, 20, 20), strict=True):
        sheet.column_dimensions[column].width = width
    for index in (3, 6):
        sheet.row_dimensions[index].height = 23
        for cell in sheet[index]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="264760")
            cell.alignment = Alignment(vertical="center")
    for row in sheet.iter_rows(min_row=4, min_col=3, max_col=4):
        for cell in row:
            cell.number_format = '#,##0.00 "₽"'
    sheet.freeze_panes = "B4"
    sheet.sheet_view.showGridLines = False
    save_office(path, book.save)


def put_text(page, font, point, text, size, color=(0.10, 0.15, 0.20)):
    page.insert_text(
        point,
        text,
        fontname="DocumentSans",
        fontfile=str(font),
        fontsize=size,
        color=color,
    )


def pdf(path, font, heading, section, lines, layout="text"):
    metrics = pymupdf.Font(fontfile=str(font))
    heading_size = min(24, 495 / metrics.text_length(heading, fontsize=1))
    with pymupdf.open() as document:
        page = document.new_page(width=595, height=842)
        put_text(page, font, (50, 67), TITLE, 14)
        put_text(page, font, (50, 119), heading, heading_size)
        page.draw_line((50, 140), (545, 140), width=1, color=(0.19, 0.38, 0.48))
        put_text(page, font, (50, 177), section, 16)
        for index, line in enumerate(lines):
            put_text(page, font, (50, 225 + 34 * index), line, 16)
        document.set_metadata({"title": heading, "author": "Учебный проект"})
        if layout == "text":
            document.subset_fonts()
            document.save(path, garbage=4, deflate=True, no_new_id=True)
            return
        pixmap = page.get_pixmap(dpi=210, colorspace=pymupdf.csGRAY)
        with pymupdf.open() as raster:
            raster.set_metadata({"title": heading, "author": "Учебный проект"})
            result = raster.new_page(width=595, height=842)
            result.insert_image(result.rect, pixmap=pixmap)
            if layout == "mixed":
                put_text(result, font, (50, 806), "Лист 1", 10)
                raster.subset_fonts()
            raster.save(path, garbage=4, deflate=True, no_new_id=True)


def write_pack(target, pack, font):
    def file_for(role):
        return target / FILENAMES[role]

    contract = f"Договор № {pack.contract}"
    party = f"Исполнитель: ООО «{pack.supplier}»"
    word(
        file_for("application"),
        "Заявка на выполнение работ",
        [
            (
                "Реквизиты проекта",
                [contract, party, f"Сумма договора: {rubles(pack.total)}"],
            ),
            (
                "Описание работ",
                [pack.task, "Планируемый результат: " + "; ".join(pack.items) + "."],
            ),
        ],
    )
    specification = [
        f"Период выполнения работ: {' - '.join(pack.period)}",
        "Результат: " + pack.task.lower() + ".",
    ]
    required = [f"Требуется: {PRIMARY_TITLES[role]}" for role in pack.required]
    word(
        file_for("specification"),
        "Техническое задание",
        [
            ("Сроки и результат", specification),
            ("Документы к сдаче", required or ["Достаточно итогового отчёта."]),
        ],
    )
    workbook(file_for("budget"), pack)
    pdf(
        file_for("report"),
        font,
        "Итоговый отчёт",
        "Выполненные работы",
        [
            f"Договор № {pack.report_contract or pack.contract}",
            pack.task,
            f"Дата фото: {pack.photo}",
            f"Итого: {rubles(pack.report_total or pack.total)}",
        ],
        pack.report_layout,
    )

    # В исправленном варианте проекта сохраняются все реквизиты первички.
    end = date.fromisoformat("-".join(reversed(pack.period[1].split("."))))
    number = end.timetuple().tm_yday
    references = {
        "act": (str(100 + number), pack.period[1]),
        "invoice": (str(400 + number), pack.period[0]),
        "upd": (str(700 + number), pack.period[1]),
        "payment": (str(900 + number), pack.period[1]),
    }
    for role in pack.attached:
        document_number, document_date = references[role]
        heading = f"{PRIMARY_TITLES[role]} № {document_number} от {document_date}"
        total = getattr(pack, f"{role}_total") or pack.total
        lines = [contract, party, pack.task, f"Итого: {rubles(total)}"]
        if role == "payment":
            invoice_number, invoice_date = references["invoice"]
            lines += [
                f"Основание: Счёт № {pack.payment_invoice or invoice_number} от {invoice_date}",
                "Назначение платежа: частичная оплата по договору."
                if pack.partial
                else "Назначение платежа: полная оплата по договору.",
            ]
            if pack.partial:
                lines.append("Остаток оплачивается отдельно.")
        pdf(file_for(role), font, heading, "Реквизиты и сумма", lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out", type=Path, required=True, help="Новый каталог комплектов"
    )
    parser.add_argument(
        "--font", type=Path, required=True, help="Кириллический TTF DejaVu Sans"
    )
    args = parser.parse_args()
    if not args.font.is_file():
        parser.error("Шрифт не найден.")
    os.umask(0o077)
    args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, pack in PACKS.items():
        target = args.out / name
        target.mkdir(mode=0o700)
        write_pack(target, pack, args.font)


if __name__ == "__main__":
    main()
