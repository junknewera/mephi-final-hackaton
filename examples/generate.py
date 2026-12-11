"""Generate the two synthetic audit packs. Requires python-docx, openpyxl and Pillow."""

import sys
from pathlib import Path

from docx import Document
from openpyxl import Workbook
from openpyxl.styles import Font
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).parent


def word(path, heading, paragraphs):
    document = Document()
    document.core_properties.author = "Синтетический пример"
    document.add_heading(heading, level=0)
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    document.save(path)


def workbook(path, amount):
    book = Workbook()
    sheet = book.active
    sheet.title = "Работы"
    sheet.append(["Работа", "Часы", "Ставка, руб./ч", "Заявленная сумма, руб."])
    sheet.append(["Мониторинг ошибок", 12, 2000, amount])
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for column, width in zip("ABCD", (32, 12, 20, 32)):
        sheet.column_dimensions[column].width = width
    book.save(path)


def report(path, font, amount, corrected):
    image = Image.new("RGB", (1488, 1052), "white")
    draw = ImageDraw.Draw(image)
    heading = ImageFont.truetype(font, 49)
    text = ImageFont.truetype(font, 36)
    draw.text((105, 105), "Итоговый отчёт", fill="black", font=heading)
    draw.text(
        (105, 235),
        "Запущена панель наблюдения за сбоями сервиса.\n"
        "Работа выполнена 14 апреля 2026 года.",
        fill="black",
        font=text,
        spacing=14,
    )
    draw.text(
        (105, 395),
        f"Трудозатраты: 12 часов. Ставка: 2 000 руб./ч.\nСумма по работе: {amount:,} руб.".replace(
            ",", " "
        ),
        fill="black",
        font=text,
        spacing=14,
    )
    if corrected:
        draw.text(
            (105, 555),
            "Приложение 1. Выгрузка журнала событий.",
            fill="black",
            font=text,
        )
        draw.text(
            (105, 625),
            "14.04.2026 10:15 | Сервис А | Тестовое событие",
            fill="black",
            font=text,
        )
    image.save(
        path,
        "PDF",
        resolution=160,
        title="Синтетический итоговый отчёт",
        author="Синтетический пример",
    )


def generate(font):
    for folder, amount in (("sample", 30000), ("corrected", 24000)):
        target = ROOT / folder
        target.mkdir(exist_ok=True)
        word(
            target / "Заявка.docx",
            "Заявка на выполнение работ",
            [
                "Задача: настроить мониторинг ошибок сервиса.",
            ],
        )
        word(
            target / "Техническое задание.docx",
            "Техническое задание",
            [
                "Завершить настройку мониторинга ошибок сервиса к 15 апреля 2026 года.",
                "Приложить к итоговому отчёту выгрузку журнала событий.",
            ],
        )
        workbook(target / "Калькуляция.xlsx", amount)
        report(target / "Итоговый отчёт.pdf", font, amount, folder == "corrected")


if __name__ == "__main__":
    generate(sys.argv[1])
