import unittest
from unittest.mock import Mock
from xml.etree import ElementTree as ET

from auditor.agent import SemanticAuditTools, run_audit, table_fields
from auditor.documents import SHEET, Document, Fragment, workbook_cells
from auditor.qwen_evidence import review_proof
from auditor.rules_budget import TableCell
from tests.test_qwen_cycle import (
    classification,
    item,
    message,
    proof_reply,
    replay,
    semantic,
)


def sheet(role, headers, *rows):
    document = Document(role, role + ".xlsx", [])
    for index, values in enumerate((headers, *rows), 1):
        ref = f"{role}:{index}"
        cells = [
            Fragment(f"{ref}:{col}{index}", f"{col}{index}", value)
            for col, value in zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", values)
            if value is not None
        ]
        document.fragments.append(
            Fragment(
                ref,
                f"лист «Задания», строка {index}",
                " ".join(cell.text for cell in cells),
                cells=cells,
            )
        )
    return document


def documents(source, report):
    return {
        "specification": sheet(
            "specification", ("Работа", *source), ("Проверить привод", *source.values())
        ),
        "report": sheet(
            "report", (*report, "Описание работы"), (*report.values(), "Привод проверен")
        ),
    }


def tools(docs):
    return SemanticAuditTools(docs, {"findings": [], "comparisons": []})


def paired_tables(label="Пролёт", role="specification"):
    return {
        role: sheet(
            role,
            ("Работа", label, "Часы"),
            ("Проверить привод", "Северный", "1,5"),
        ),
        "report": sheet(
            "report",
            ("Часы", "Работа", label),
            ("1.50", "Привод проверен", "Северный"),
        ),
    }


class TableHeaderTests(unittest.TestCase):
    def test_paired_headers_keep_the_unknown_column_bound_to_the_work(self):
        for label, role in (
            ("Пролёт", "specification"),
            ("Горизонт", "application"),
            ("Область", "specification"),
        ):
            with self.subTest(label=label):
                docs = paired_tables(label, role)
                audit = tools(docs)
                self.assertEqual(audit.table_headers, {f"{role}:1", "report:1"})
                self.assertEqual(audit.expected, {f"{role}:1", f"{role}:2"})
                self.assertEqual(audit.fields[f"{role}:2"][label], "Северный")
                self.assertFalse(audit.disputed(f"{role}:2", ["report:2"]))
                self.assertTrue(audit.disputed(f"{role}:2", ["report:1"]))
                docs["report"].fragments[1].cells[2].text = "Восточный"
                docs["report"].fragments[1].text = "1.50 Привод проверен Восточный"
                audit = tools(docs)
                self.assertEqual(audit.table_headers, {f"{role}:1", "report:1"})
                self.assertTrue(audit.disputed(f"{role}:2", ["report:2"]))

    def test_typed_columns_validate_the_data_below_a_later_header(self):
        labels = ("№ задачи", "Наименование работ", "Сумма, руб.", "Влажность")
        for task_id, amount, confirmed in (
            ("Т-4", "5 200,50", True),
            ("Т-4", "5 20", False),
            ("неизвестно", "5200.50", False),
        ):
            with self.subTest(task_id=task_id, amount=amount):
                docs = {
                    "specification": sheet(
                        "specification", ("Участок испытаний",), labels,
                        ("Т-4", "Осмотреть датчик", "5200.50", "40 %"),
                    ),
                    "report": sheet(
                        "report", labels, (task_id, "Датчик проверен", amount, "40 %")
                    ),
                }
                audit = tools(docs)
                self.assertEqual(
                    audit.table_headers,
                    {"specification:2", "report:1"} if confirmed else set(),
                )

    def test_only_confirmed_table_labels_override_a_false_task_verdict(self):
        for label, expected in (("Шифр", "context"), ("Оплатить", "manual")):
            with self.subTest(label=label):
                result, _ = replay(paired_tables(label), [item(1, 1), item(2, 2)])
                self.assertEqual(result["execution"]["status"], "complete")
                by_ref = {row["source"]: row for row in semantic(result)}
                self.assertEqual(by_ref["specification:1"]["verdict"], expected)
                self.assertEqual(by_ref["specification:2"]["verdict"], "covered")

    def test_repeated_obligations_and_ambiguous_labels_are_not_headers(self):
        for label in (
            "Провести осмотр", "Согласовать", "Обесточьте", "Нужна подпись",
            "Монтаж", "Не отключать", "Срок 5 дней", "Часы", "", "Часы, мпа", "мПа",
        ):
            with self.subTest(label=label):
                docs = paired_tables(label)
                audit = tools(docs)
                self.assertFalse(audit.table_headers)
                self.assertIn("specification:1", audit.expected)
                self.assertEqual(
                    audit.semantic_text["specification:1"],
                    docs["specification"].fragments[0].text,
                )

    def test_source_documents_do_not_confirm_each_other(self):
        docs = paired_tables()
        docs["application"] = paired_tables(role="application")["application"]
        docs["report"].fragments.clear()
        self.assertFalse(tools(docs).table_headers)

    def test_schema_needs_matching_labels_and_real_values(self):
        labels = ("Часы", "Работа", "Пролёт")
        body = ("1.50", "Привод проверен", "Северный")
        for schema, rows in (
            (("Количество", "Работа", "Пролёт"), [body]),
            (("Часы", "Работа", "Ярус"), [body]),
            (labels, []),
            (labels, [labels]),
            (labels, [body[:2]]),
            (labels, [("нет", "Привод проверен", "Северный")]),
            (labels, [("1.50", "Привод проверен", "—")]),
            (labels, [("1.50", "78", "Северный")]),
        ):
            with self.subTest(schema=schema, rows=rows):
                docs = paired_tables()
                docs["report"] = sheet("report", schema, *rows)
                self.assertFalse(tools(docs).table_headers)

    def test_matching_labels_do_not_override_unreliable_structure(self):
        for variant in (
            "formula", "formula_label", "extra_text", "other_sheet", "ocr", "merged",
        ):
            with self.subTest(variant=variant):
                docs = paired_tables()
                header, row = docs["report"].fragments
                if variant == "formula":
                    row.cells[0].formula = "=A4"
                elif variant == "formula_label":
                    header.cells[2].formula = "=A4"
                elif variant == "extra_text":
                    header.text += " Включить обогрев."
                elif variant == "other_sheet":
                    row.location = "лист «Выезд», строка 2"
                elif variant == "ocr":
                    header.ocr = True
                else:
                    cell = row.cells[0]
                    row.cells[0] = TableCell(cell.id, cell.location, cell.text, span=2)
                self.assertFalse(tools(docs).table_headers)

    def test_too_few_recognized_columns_or_two_unknowns_stay_visible(self):
        for labels, values in (
            (("Работа", "Пролёт"), ("Проверить привод", "Восточный")),
            (("Работа", "Часы", "Ярус", "Пролёт"), ("Проверить привод", "2", "А", "Б")),
        ):
            with self.subTest(labels=labels):
                docs = {
                    role: sheet(role, labels, values)
                    for role in ("specification", "report")
                }
                self.assertFalse(tools(docs).table_headers)

    def test_header_ids_belong_to_rows_and_do_not_remove_text_or_work(self):
        docs = {
            "application": sheet(
                "application", ("№ задачи", "Работа"), ("Л-9", "Проверить клапан")
            ),
            "specification": sheet(
                "specification",
                ("Перечень операций",),
                ("Объект", "Вид работ", "Количество, шт.", "Ответственный"),
                ("Узел", "Заменить шайбу", "2", "Мастер"),
                ("Стоимость, руб.", "Задача"),
                ("800", "Испытать клапан"),
            ),
            "report": sheet(
                "report", ("Статус", "Описание работы"), ("Готово", "Клапан испытан")
            ),
        }
        audit = tools(docs)
        self.assertEqual(
            audit.table_headers,
            {"application:1", "specification:2", "specification:4", "report:1"},
        )
        self.assertEqual(
            audit.expected,
            {f"specification:{i}" for i in range(1, 6)}
            | {"application:1", "application:2"},
        )
        self.assertEqual(audit.report_refs, {"report:1", "report:2"})
        for ref in audit.table_headers:
            self.assertEqual(audit.semantic_text[ref], audit.refs[ref].text)
            self.assertNotIn(ref, audit.fields)
        rows = list(table_fields(docs["specification"]))
        self.assertEqual(
            [ref for ref, _, _, _ in rows],
            ["specification:1", "specification:3", "specification:5"],
        )
        self.assertEqual(rows[1][2]["Объект"], "Узел")
        self.assertEqual(rows[2][3]["amount"], "800")

    def test_only_complete_unambiguous_column_labels_are_context(self):
        for labels in (
            ("Описание",),
            ("Описание", "Отключить питание"),
            ("Работа", "Часы", "Приложить схему"),
            ("Задание", "Цена не выше 800 рублей"),
            ("Работа", "Количество 10"),
            ("Работа", "Количество, мвт"),
            ("Работа", "Получить смету за ч"),
            ("Услуга", "Неизвестный реквизит"),
            ("Работа", "Наименование", "Срок"),
            ("Работа", "№ задачи", "ID"),
            ("Задание", "Кол-во", "Количество"),
            ("Работа", "4"),
        ):
            with self.subTest(labels=labels):
                docs = {
                    "specification": sheet("specification", labels),
                    "report": sheet("report", ("Справка",)),
                }
                audit = tools(docs)
                self.assertEqual(audit.table_headers, set())
                self.assertIn("specification:1", audit.expected)
                self.assertEqual(
                    audit.semantic_text["specification:1"], " ".join(labels)
                )

    def test_metadata_and_text_outside_cells_prevent_exclusion(self):
        for variant in ("formula", "number", "duplicate", "extra", "ocr", "text"):
            with self.subTest(variant=variant):
                docs = documents({"Срок": "Сегодня"}, {})
                row = docs["specification"].fragments[0]
                if variant == "formula":
                    row.cells[1].formula = "=A14"
                elif variant == "number":
                    row.cells[1].number = "7"
                elif variant == "duplicate":
                    row.cells.append(row.cells[1])
                    row.text += " " + row.cells[1].text
                elif variant == "extra":
                    row.text += " Проверить соединения."
                elif variant == "ocr":
                    row.ocr = True
                else:
                    row.cells = []
                audit = tools(docs)
                self.assertFalse(audit.table_headers)
                self.assertEqual(audit.semantic_text[row.id], row.text)

    def test_description_in_body_does_not_replace_the_active_schema(self):
        docs = documents({}, {})
        docs["specification"] = sheet(
            "specification",
            ("Объект", "Задание"),
            ("Работа", "Осмотреть датчик"),
            ("Панель", "Заменить реле"),
        )
        audit = tools(docs)
        self.assertEqual(audit.table_headers, {"specification:1"})
        self.assertEqual(audit.semantic_text["specification:2"], "Осмотреть датчик")
        self.assertEqual(audit.fields["specification:2"]["Объект"], "Работа")
        self.assertEqual(audit.fields["specification:3"]["Объект"], "Панель")

    def test_header_alone_cannot_prove_an_unstructured_requirement(self):
        docs = documents({}, {"Статус": "Готово"})
        audit = tools(docs)
        self.assertTrue(audit.disputed("specification:2", ["report:1"]))
        self.assertFalse(audit.disputed("specification:2", ["report:2"]))

    def test_false_model_claim_cannot_promote_a_header_to_task_or_proof(self):
        docs = documents({"Часы": "3"}, {"Часы": "3"})
        for refs, expected in (((1,), "manual"), ((1, 2), "covered")):
            with self.subTest(refs=refs):
                result, _ = replay(docs, [item(1, 1), item(2, *refs)])
                self.assertEqual(result["execution"]["status"], "complete")
                by_ref = {row["source"]: row for row in semantic(result)}
                header = by_ref["specification:1"]
                self.assertEqual(header["verdict"], "context")
                self.assertFalse(header["evidence"])
                work = by_ref["specification:2"]
                self.assertEqual(work["verdict"], expected)
                self.assertEqual(work["evidence"], ["report:2"] if 2 in refs else [])


class TableBlockTests(unittest.TestCase):
    def test_explicit_units_bind_custom_measurements_without_a_known_verb(self):
        labels = ("Работа", "Вылет оси, мм", "Ход, см")
        for stroke, expected in (("470", "covered"), ("47", "manual")):
            with self.subTest(stroke=stroke):
                docs = {
                    "specification": sheet(
                        "specification", labels, ("Обточить ротор", "320", "47")
                    ),
                    "report": sheet(
                        "report", labels, ("Шпиндель проверен", "25", "40"),
                        ("Ход, мм", "Работа", "Вылет оси (см)"),
                        (stroke, "Ротор обточен", "32"),
                    ),
                }
                result, calls = replay(docs, [item(1, verdict="context"), item(2, 4)])
                self.assertEqual(result["execution"]["status"], "complete")
                source = docs["specification"].fragments[1].text
                proofs = [c for c in calls if c.get("source") == source]
                self.assertTrue(proofs)
                self.assertEqual(proofs[0]["report_fields"]["r4"]["Ход, мм"], stroke)
                self.assertEqual(semantic(result)[1]["verdict"], expected)

    def test_dimensional_block_is_independent_of_the_description_verb(self):
        for depth, radius, disputed in (("9", "65", False), ("6,5", "90", True)):
            with self.subTest(depth=depth, radius=radius):
                docs = {
                    "specification": sheet(
                        "specification", ("Глубина, м", "Работа", "Радиус, м"),
                        ("0,09", "Отлить корпус", "0,065"),
                    ),
                    "report": sheet(
                        "report", ("Радиус, м", "Работа", "Глубина, м"),
                        ("2", "Цилиндр проверен", "1"),
                        ("Глубина (см)", "Работа", "Радиус, мм"),
                        (depth, "Корпус отлит", radius),
                    ),
                }
                audit = tools(docs)
                self.assertEqual(audit.semantic_text["report:4"], "Корпус отлит")
                self.assertEqual(audit.fields["report:4"]["Глубина (см)"], depth)
                self.assertEqual(audit.fields["report:4"]["Радиус, мм"], radius)
                self.assertEqual(audit.disputed("specification:2", ["report:4"]), disputed)
                self.assertEqual(audit.rows["report:4:C4"], "report:4")

    def test_numeric_rows_do_not_confirm_an_ambiguous_measurement_layout(self):
        for label, row in (
            ("Размах, см", ("4 мм", "30", "28")),
            ("Размах, см", ("Шкив выточен", "30", "28 кг")),
            ("Радиус, см", ("Шкив выточен", "30", "28")),
            ("Размах", ("Шкив выточен", "30", "28")),
        ):
            with self.subTest(label=label, row=row):
                docs = documents({}, {})
                docs["report"] = sheet(
                    "report", ("Работа", "Сумма"), ("Кожух проверен", "52"),
                    ("Работа", "Радиус, мм", label), row,
                )
                audit = tools(docs)
                self.assertIn("unverified", audit.columns["report:4"])
                self.assertFalse(audit.fields["report:4"])

    def test_changed_custom_columns_replace_old_bindings_in_either_document(self):
        old = ("Реестр", "Задание", "Объект")
        new = ("Марка изделия", "Задание", "Реестр")
        for role in ("specification", "report"):
            for other_schema in (old, new):
                with self.subTest(role=role, other_schema=other_schema):
                    docs = {}
                    for side, work in (
                        ("specification", "Испытать затвор"),
                        ("report", "Затвор испытан"),
                    ):
                        row = ("Р-109", work, "Р-602")
                        if side == role:
                            docs[side] = sheet(
                                side, old, ("З-8", "Замена корпуса", "Склад"), new, row
                            )
                        else:
                            docs[side] = sheet(side, other_schema, row)
                    audit = tools(docs)
                    source = (
                        "specification:4" if role == "specification" else "specification:2"
                    )
                    report = "report:4" if role == "report" else "report:2"
                    self.assertEqual(audit.disputed(source, [report]), other_schema == old)
                    self.assertEqual(audit.fields[f"{role}:4"]["Реестр"], "Р-602")
                    self.assertNotIn("Объект", audit.fields[f"{role}:4"])
                    self.assertEqual(audit.rows[f"{role}:4:C4"], f"{role}:4")

    def test_changed_dimension_labels_and_addresses_keep_their_own_values(self):
        docs = documents({"Высота, м": "4", "Глубина, м": "7"}, {})
        docs["report"] = sheet(
            "report",
            ("Работа", "Высота, м", "Глубина, м"),
            ("Шкаф осмотрен", "1", "3"),
            ("Глубина, мм", None, "Высота, см", "Работа"),
            ("7000", None, "400", "Привод проверен"),
            ("4000", None, "700", "Привод проверен"),
        )
        audit = tools(docs)
        self.assertFalse(audit.disputed("specification:2", ["report:4"]))
        self.assertTrue(audit.disputed("specification:2", ["report:5"]))
        self.assertEqual(audit.semantic_text["report:4"], "Привод проверен")

    def test_unconfirmed_block_cannot_reuse_old_fields(self):
        docs = documents({"Реестр": "Л-62"}, {})
        docs["report"] = sheet(
            "report",
            ("Работа", "Реестр"),
            ("Двигатель проверен", "М-7"),
            ("Работа", "Марка", "Паспорт"),
            ("Привод проверен", "Л-62"),
            ("---", "Л-62", "П-31"),
        )
        audit = tools(docs)
        for index in (4, 5):
            ref = f"report:{index}"
            self.assertFalse(audit.fields[ref])
            self.assertTrue(audit.disputed("specification:2", [ref]))
            self.assertIn("unverified", audit.columns[ref])

    def test_activity_noun_in_old_description_column_can_be_a_new_label(self):
        docs = documents({"Сборка": "Л-8", "Округ": "Юг"}, {})
        docs["report"] = sheet(
            "report",
            ("Работа", "Объект", "Округ"),
            ("Корпус проверен", "Ящик", "Запад"),
            ("Сборка", "Работа", "Округ"),
            ("Л-8", "Привод проверен", "Юг"),
        )
        audit = tools(docs)
        self.assertFalse(audit.disputed("specification:2", ["report:4"]))
        self.assertEqual(audit.fields["report:4"]["Сборка"], "Л-8")
        # При двух возможных описаниях нельзя выбирать, где находилась шапка.
        row = docs["report"].fragments[3]
        row.cells[0].text = "Модуль собран"
        row.text = " ".join(cell.text for cell in row.cells)
        audit = tools(docs)
        self.assertIn("unverified", audit.columns[row.id])
        self.assertFalse(audit.fields[row.id])

    def test_same_sheet_reordering_cannot_swap_named_values(self):
        labels = ("Работа", "Секция", "Объект", "Часы")
        for values, disputed in ((("Юг", "Пульт"), False), (("Пульт", "Юг"), True)):
            with self.subTest(values=values):
                docs = {
                    "specification": sheet(
                        "specification", labels, ("Осмотреть пульт", "Юг", "Пульт", "3")
                    ),
                    "report": sheet(
                        "report",
                        ("Работа", "Объект", "Секция", "Часы"),
                        ("Датчик проверен", "Датчик", "Запад", "1"),
                        labels,
                        ("Пульт осмотрен", *values, "3"),
                    ),
                }
                audit = tools(docs)
                self.assertEqual(
                    audit.disputed("specification:2", ["report:4"]), disputed
                )
                self.assertEqual(audit.fields["report:2"]["Секция"], "Запад")
                self.assertEqual(audit.fields["report:4"]["Секция"], values[0])
                self.assertIn("report:3", audit.table_headers)
                self.assertEqual(audit.rows["report:4:B4"], "report:4")

    def test_sparse_first_row_and_subtitle_are_not_the_header_or_the_sample(self):
        docs = paired_tables("Ярус")
        docs["specification"] = sheet(
            "specification",
            (None, "Ярус", None, "Работа", None, "Часы"),
            (None, "Верхний", None, "Снять кожух"),
            ("Следующий участок",),
            (None, "Северный", None, "Проверить привод", None, "1,5"),
        )
        audit = tools(docs)
        self.assertEqual(audit.table_headers, {"specification:1", "report:1"})
        self.assertEqual(
            audit.fields["specification:2"], {"Ярус": "Верхний", "Работа": "Снять кожух"}
        )
        self.assertTrue(audit.disputed("specification:2", ["report:2"]))
        self.assertEqual(audit.semantic_text["specification:3"], "Следующий участок")
        self.assertFalse(audit.disputed("specification:4", ["report:2"]))
        self.assertEqual(audit.rows["specification:4:F4"], "specification:4")

    def test_units_do_not_leak_between_repeated_or_moved_blocks(self):
        docs = documents({"Партия": "А", "Количество, кг": "1"}, {})
        labels = ("Партия", None, "Количество, г", "Работа")
        docs["report"] = sheet(
            "report",
            ("Работа", "Партия", "Количество, кг"),
            ("Привод проверен", "А", "1"),
            labels,
            ("А", None, "1000", "Привод проверен"),
            labels,
            ("А", None, "1", "Привод проверен"),
        )
        audit = tools(docs)
        for index, expected in ((2, False), (4, False), (6, True)):
            with self.subTest(index=index):
                self.assertEqual(
                    audit.disputed("specification:2", [f"report:{index}"]), expected
                )
        self.assertEqual(audit.columns["report:4"]["quantity_unit"], "г")
        self.assertEqual(audit.semantic_text["report:6"], "Привод проверен")

    def test_sample_does_not_cross_a_new_header_or_sheet(self):
        for boundary in ("known", "custom", "sheet", "table"):
            with self.subTest(boundary=boundary):
                docs = paired_tables()
                rows: list[tuple[str, ...]] = [("1", "Секция подготовлена")]
                if boundary in {"known", "custom"}:
                    label = "Объект" if boundary == "known" else "Зона"
                    rows.append(("Часы", "Работа", label))
                rows.append(("1", "Насос проверен", "Цех"))
                report = sheet("report", ("Часы", "Работа", "Пролёт"), *rows)
                if boundary in {"sheet", "table"}:
                    report.fragments[-1].location = f"{boundary} 2, строка 1"
                docs["report"] = report
                audit = tools(docs)
                self.assertNotIn("specification:1", audit.table_headers)
                self.assertNotIn("report:1", audit.table_headers)
                self.assertNotIn("Пролёт", audit.fields[report.fragments[-1].id])

    def test_one_heading_word_in_data_does_not_start_a_block(self):
        docs = documents({}, {})
        docs["report"] = sheet(
            "report",
            ("Сектор", "Объект", "Работа"),
            ("Работа", "Кран", "Осмотрен"),
            ("Работа",),
            ("Запад", "Редуктор", "Испытан"),
        )
        audit = tools(docs)
        self.assertEqual(audit.fields["report:2"]["Сектор"], "Работа")
        self.assertEqual(audit.semantic_text["report:4"], "Испытан")
        self.assertFalse(audit.table_headers.intersection({"report:2", "report:3"}))

    def test_repeated_custom_labels_rebind_without_exempting_the_row(self):
        docs = documents({}, {})
        docs["report"] = sheet(
            "report",
            ("Работа", "Ярус", "Секция"),
            ("Клапан проверен", "Верхний", "Запад"),
            ("Секция", "Работа", "Ярус"),
            ("Восток", "Насос проверен", "Нижний"),
        )
        audit = tools(docs)
        self.assertEqual(audit.semantic_text["report:4"], "Насос проверен")
        self.assertEqual(audit.fields["report:4"]["Секция"], "Восток")
        self.assertNotIn("report:3", audit.table_headers)
        self.assertTrue(audit.disputed("specification:2", ["report:3"]))


class TableScopeTests(unittest.TestCase):
    def check_verification(self, labels, required, selected, other, conflict, *, report_labels=None):
        from tests.test_qwen_checklist import answer, reply
        from tests.test_qwen_cycle import reverse_reply

        for index, rows in ((2, (selected, other)), (3, (other, selected))):
            for strategy in ("reverse", "checklist"):
                with self.subTest(other=other, index=index, strategy=strategy):
                    docs = {
                        "specification": sheet("specification", labels, required),
                        "report": sheet("report", report_labels or labels, *rows),
                    }
                    followup = (
                        [reverse_reply(index)] if strategy == "reverse" else [
                            reply({"questions": ["Получен требуемый результат?"]}),
                            reply({"q1": answer(f"r{index}")}),
                        ]
                    )
                    client = Mock(
                        model="local", max_steps=8,
                        side_effect=[
                            classification("", "Измерение"), classification(""),
                            message(item(2, index)), proof_reply("supported", index),
                            *followup,
                        ],
                    )
                    result = run_audit(docs, client, lambda _: None, strategy=strategy)
                    self.assertEqual(result["execution"]["status"], "complete")
                    decision = semantic(result)[1]
                    self.assertEqual(decision["verdict"], "manual" if conflict else "covered")
                    refs = [f"report:{index}"]
                    if conflict:
                        refs.append(f"report:{5 - index}")
                        self.assertEqual(client.call_args.args[0].stage, "verification")
                    self.assertEqual(decision["evidence"], refs)

    def test_report_annotations_cannot_hide_a_second_reading(self):
        for key in (None, "Маркировка секции", "Код изделия"):
            label = (key,) if key else ()
            serial = ("НЖ-037",) if key else ()
            part = "насос" if key else "насос НЖ-037"
            for value, conflict in (("19", True), ("27", False)):
                self.check_verification(
                    ("Работа", *label, "Давление, кПа"),
                    (f"Измерить {part}", *serial, "27"),
                    ("27", f"{part} измерен", *serial, "Иванова", "Внесено вручную"),
                    (value, f"Измерен {part}", *serial, "Чен", "Из архива"),
                    conflict, report_labels=("Давление, кПа", "Работа", *label, "Виза", "Помета"),
                )

    def test_optional_details_keep_the_marked_subject_and_operation(self):
        for other, conflict in (
            ("Измерен чугунный барабан БО-043", True),
            ("Радиус барабана БО-043 измерен", True),
            ("БО-043 измерен чугунный барабан", True),
            ("Измерен чугунный барабан БО-43", False),
            ("Измерен чугунный обод БО-043", False),
            ("Измерен обод барабана БО-043", False),
            ("Чугунный барабан БО-043 заменён", False),
        ):
            self.check_verification(
                ("Радиус, мм", "Работа"), ("153", "Измерить барабан БО-043"),
                ("153", "Барабан БО-043 измерен"), ("142", other), conflict,
            )

    def test_required_coordinates_distinguish_measurements_for_every_key(self):
        for key in (None, "Маркировка секции", "Код изделия"):
            label = (key,) if key else ()
            serial = ("ЛЯ-260",) if key else ()
            part = "фильтр" if key else "фильтр ЛЯ-260"
            for day, point, conflict in (
                ("03.09.2025", "Вход", True),
                ("03.09.2025", "Выход", False),
                ("04.09.2025", "Вход", False),
                ("2025-09-03", "Вход", True),
                (None, "Вход", True),
            ):
                self.check_verification(
                    (*label, "Работа", "Сечение", "Дата контроля", "Масса, кг"),
                    (*serial, f"Проверить {part}", "Вход", "03.09.2025", "32"),
                    (*serial, f"{part} проверен", "Вход", "03.09.2025", "32"),
                    (*serial, f"Проверен {part}", point, day, "36"), conflict,
                )

    def test_selecting_the_more_detailed_reading_keeps_the_other_reference(self):
        for key in ("Бирка", "Код узла"):
            labels = ("Работа", key, "Толщина, мм", "Комментарий")
            for other, note, value, conflict in (
                ("Измерен экран", "Печать", "16", True),
                ("Измерен экран", "Копия", "16", True),
                ("Толщина экрана измерена", "Копия", "16", True),
                ("Измерен экран", "Копия", "25", False),
                ("Измерен кожух", "Копия", "16", False),
                ("Измерен каркас экрана", "Печать", "16", False),
            ):
                self.check_verification(
                    labels, ("Измерить экран", "ПТ-690", "25", "Печать"),
                    ("Латунный экран измерен", "ПТ-690", "25", "Печать"),
                    (other, "ПТ-690", value, note), conflict,
                )

    def test_distinct_station_or_day_cannot_supply_or_refute_a_reading(self):
        labels = ("Код изделия", "Работа", "№ поста", "День испытания", "Ток, А")
        for post, day, value in (
            ("08", "21.06.2026", "43"),
            ("07", "22.06.2026", "ошибка считывания"),
        ):
            docs = {
                "specification": sheet(
                    "specification", labels,
                    ("У-63", "Испытать насос", "07", "21.06.2026", "34"),
                ),
                "report": sheet(
                    "report", labels,
                    ("У-63", "Насос испытан", "07", "21.06.2026", "34"),
                    ("У-63", "Испытан насос", post, day, value),
                ),
            }
            audit = tools(docs)
            refs = ["report:2"]
            self.assertFalse(audit.disputed("specification:2", refs))
            self.assertEqual(refs, ["report:2"])
            docs["report"] = sheet(
                "report", labels, ("У-63", "Испытан насос", post, day, "34")
            )
            self.assertTrue(tools(docs).disputed("specification:2", ["report:2"]))

    def test_unrecognized_predicate_is_bound_by_both_report_rows(self):
        for other, conflict in (
            (("Обточен ротор СР-085", "52"), True),
            (("СР-085 ротор обточен", "52"), True),
            (("Обточен СР-085 ротор", "52"), True),
            (("СР-085 ротор промыт", "52"), False),
            (("Обточен ротор СР-085", "63"), False),
            (("Обточен ротор СР-85", "52"), False),
            (("Промыт ротор СР-085", "52"), False),
            (("Обточен шпиндель СР-085", "52"), False),
        ):
            self.check_verification(
                ("Работа", "Диаметр, мм"), ("Обточить ротор СР-085", "63"),
                ("Ротор СР-085 обточен", "63"), other, conflict,
            )

    def test_custom_field_is_only_a_clue_for_the_same_reading(self):
        for code, voltage, conflict in (
            ("РТ-4/008", "12", True),
            ("РТ-4/08", "12", False),
            ("РТ-4/008", "18", False),
        ):
            self.check_verification(
                ("Работа", "Шасси", "Напряжение, В"),
                ("Проверить привод", "РТ-4/008", "18"),
                ("Привод проверен", "РТ-4/008", "18"),
                ("Проверен привод", code, voltage), conflict,
            )

    def test_partial_identity_needs_shared_code_and_no_explicit_mismatch(self):
        for area, serial, conflict in (
            (None, "Ф-991", True),
            ("Лаборатория", "Ф-991", True),
            ("Котельная", "Ф-991", False),
            (None, "Ф-992", False),
            ("Лаборатория", None, False),
            ("Лаборатория", "Ф-992", False),
        ):
            self.check_verification(
                ("Работа", "Объект", "Шифр блока", "Ток, А"),
                ("Проверить генератор", "Лаборатория", "Ф-991", "23"),
                ("Генератор проверен", "Лаборатория", "Ф-991", "23"),
                ("Проверен генератор", area, serial, "25"), conflict,
            )

    def test_only_a_complete_code_in_the_same_field_can_link_measurements(self):
        for label, token, conflict in (
            ("Паспортная привязка", "КЧ-30/006", True),
            ("Контур", "41Т_107", True),
            ("Контур", "41", False),
            ("Контур", "5м13см", False),
            ("Контур", "14кВт", False),
            ("Контур", "Север", False),
            ("Контур", "блок РП-332 в сборе", False),
            ("Формат", "MP4", False),
            ("Формат", "H265", False),
            ("Номер договора", "КЧ-30/006", False),
            ("Протокол", "КЧ-30/006", False),
            ("Площадка", "КЧ-30/006", False),
            ("Примечание", "КЧ-30/006", False),
        ):
            with self.subTest(label=label, token=token):
                docs = {
                    "specification": sheet(
                        "specification", (label, "Работа", "Толщина, мм"),
                        (token, "Проверить втулку", "87"),
                    ),
                    "report": sheet(
                        "report", ("Толщина, мм", label, "Работа"),
                        ("87", token, "Втулка проверена"),
                        ("Работа", "Толщина, см", label),
                        ("Проверена втулка", "8,7", token),
                        ("Проверена втулка", "7,8", token),
                        ("Работа", "Толщина, см", "Поле другой секции"),
                        ("Проверена втулка", "7,3", token),
                    ),
                }
                audit = tools(docs)
                refs = ["report:2"]
                self.assertEqual(audit.disputed("specification:2", refs), conflict)
                self.assertEqual(refs, ["report:2", "report:5"] if conflict else ["report:2"])

    def test_partial_code_is_never_sufficient_as_positive_evidence(self):
        labels = ("Гнездо", "Работа", "Объект", "Давление, Па")
        for serial, site, conflict in (
            ("КТ-88", None, True),
            ("КТ-88", "Юг", False),
            ("КТ-89", "Восток", False),
            (None, "Восток", False),
        ):
            with self.subTest(serial=serial, site=site):
                docs = {
                    "specification": sheet(
                        "specification", labels, ("КТ-88", "Осмотреть клапан", "Восток", "240")
                    ),
                    "report": sheet(
                        "report", labels,
                        ("КТ-88", "Клапан осмотрен", "Восток", "240"),
                        (serial, "Осмотрен клапан", site, "150"),
                        ("КТ-88", "Клапан осмотрен", None, "240"),
                    ),
                }
                audit = tools(docs)
                self.assertEqual(audit.disputed("specification:2", ["report:2"]), conflict)
                self.assertTrue(audit.disputed("specification:2", ["report:4"]))

    def test_shared_location_is_not_an_object_code(self):
        labels = ("Работа", "Площадка", "Код изделия", "Высота, см")
        for location, code, conflict in (
            ("Юг", None, False),
            ("Юг", "ДС-027", False),
            ("Север", "ДС-207", False),
            (None, "ДС-207", True),
        ):
            with self.subTest(location=location, code=code):
                docs = {
                    "specification": sheet(
                        "specification", labels, ("Осмотреть шкаф", "Юг", "ДС-207", "98")
                    ),
                    "report": sheet(
                        "report", labels, ("Шкаф осмотрен", "Юг", "ДС-207", "98"),
                        ("Осмотрен шкаф", location, code, "67"),
                    ),
                }
                self.assertEqual(tools(docs).disputed("specification:2", ["report:2"]), conflict)

    def test_multiple_codes_distinguish_omitted_and_changed_qualifiers(self):
        labels = ("Трасса", "Сегмент", "Работа", "Отступ, мм")
        for second, conflict in (
            (None, True), ("—", True), ("7", False), ("Д-07", True), ("Д-7", False)
        ):
            with self.subTest(second=second):
                docs = {
                    "specification": sheet(
                        "specification", labels, ("МР-85", "Д-07", "Проверить зазор", "59")
                    ),
                    "report": sheet(
                        "report", labels, ("МР-85", "Д-07", "Зазор проверен", "59"),
                        ("МР-85", second, "Проверен зазор", "64"),
                    ),
                }
                self.assertEqual(tools(docs).disputed("specification:2", ["report:2"]), conflict)

    def test_partial_identity_does_not_use_a_document_or_plain_number(self):
        for label, token, conflict in (
            ("ID", "АР-048", True),
            ("ID", "48", False),
            ("Заявка", "АР-048", False),
            ("Оборудование", "АР-048", True),
            ("Оборудование", "Щит", False),
        ):
            with self.subTest(label=label, token=token):
                labels = ("Работа", label, "Объект", "Напряжение, В")
                docs = {
                    "specification": sheet(
                        "specification", labels, ("Проверить стенд", token, "Пост", "29")
                    ),
                    "report": sheet(
                        "report", labels, ("Стенд проверен", token, "Пост", "29"),
                        ("Проверен стенд", token, None, "33"),
                    ),
                }
                self.assertEqual(tools(docs).disputed("specification:2", ["report:2"]), conflict)

    def test_omitted_object_qualifier_preserves_the_code_in_the_description(self):
        labels = ("Работа", "Объект", "Смещение, мм")
        for place, suffix, conflict in (
            (None, "91", True), ("Депо", "91", False), (None, "92", False),
        ):
            with self.subTest(place=place, suffix=suffix):
                docs = {
                    "specification": sheet(
                        "specification", labels, ("Измерить рельс РН-91", "Станция", "14")
                    ),
                    "report": sheet(
                        "report", labels, ("Рельс РН-91 измерен", "Станция", "14"),
                        (f"Измерен рельс РН-{suffix}", place, "26"),
                    ),
                }
                self.assertEqual(tools(docs).disputed("specification:2", ["report:2"]), conflict)

    def test_reordered_section_keeps_measurement_and_custom_code_together(self):
        labels = ("Обозначение яруса", "Работа", "Диаметр, мм")
        for code, size, conflict in (
            ("БГ-012", "3,3", True), ("БГ-012", "2,3", False), ("БГ-12", "3,3", False)
        ):
            with self.subTest(code=code, size=size):
                docs = {
                    "specification": sheet(
                        "specification", labels, ("БГ-012", "Обточить ротор", "23")
                    ),
                    "report": sheet(
                        "report", labels, ("БГ-012", "Ротор обточен", "23"),
                        ("Диаметр (см)", "Работа", "Обозначение яруса"),
                        (size, "Обточен ротор", code),
                        ("92", "Ротор обточен", "12"),
                    ),
                }
                audit = tools(docs)
                self.assertEqual(audit.fields["report:4"]["Обозначение яруса"], code)
                self.assertIn("unverified", audit.columns["report:5"])
                refs = ["report:2"]
                self.assertEqual(audit.disputed("specification:2", refs), conflict)
                self.assertEqual(refs, ["report:2", "report:4"] if conflict else ["report:2"])


class TableCounterevidenceTests(unittest.TestCase):
    def test_description_code_conflict_precedes_both_proof_strategies(self):
        source = sheet(
            "specification", ("Высота", "Работа"), ("81", "Измерить профиль КВ-022")
        )
        selected = ("Профиль КВ-022 измерен", "81")
        for strategy in ("reverse", "checklist"):
            for other, verdict in (
                (("Измерен профиль КВ-022", "74"), "manual"),
                (("Измерен профиль КВ-22", "74"), "covered"),
                (("Измерен профиль КВ-022", "81"), "covered"),
            ):
                for index, rows in ((2, (selected, other)), (3, (other, selected))):
                    with self.subTest(strategy=strategy, other=other, index=index):
                        report = sheet("report", ("Работа", "Высота"), *rows)
                        answers = Mock(
                            model="local", max_steps=8,
                            side_effect=[
                                classification("", "Измерение"), classification(""),
                                message(item(2, index)), proof_reply("supported", index),
                            ],
                        )
                        result = run_audit(
                            {"specification": source, "report": report},
                            answers, lambda _: None, strategy=strategy,
                        )
                        self.assertEqual(result["execution"]["status"], "complete")
                        decision = semantic(result)[1]
                        self.assertEqual(decision["verdict"], verdict)
                        refs = [f"report:{index}"]
                        if verdict == "manual":
                            refs.append(f"report:{5 - index}")
                        self.assertEqual(decision["evidence"], refs)

    def test_description_code_and_result_follow_their_own_operation_across_sheets(self):
        docs = {
            "specification": sheet(
                "specification", ("Работа", "Погрешность, мм"),
                ("Откалибровать манометр РТ-093/8", "17"),
            ),
            "report": sheet(
                "report", ("Погрешность, мм", "Работа"),
                ("17", "Манометр РТ-093/8 откалиброван"),
                ("19", "Откалиброван манометр РТ-093/9"),
                ("22", "Манометр РТ-093/8 заменён"),
                ("20", "Откалиброван термометр РТ-093/8"),
                ("Работа", "Допуск, мм"),
                ("Откалиброван манометр РТ-093/8", "34"),
                ("Работа", "Погрешность, см"),
                ("Манометр РТ-093/8 откалиброван", "1,70"),
                ("Откалиброван манометр РТ‑093/8", "1,30"),
                ("РТ-093/8 манометр откалиброван", "1,90"),
            ),
        }
        for row in docs["report"].fragments[7:]:
            row.location = row.location.replace("Задания", "Результаты")
        audit = tools(docs)
        refs = ["report:2"]
        self.assertTrue(audit.disputed("specification:2", refs))
        self.assertEqual(refs, ["report:2", "report:10", "report:11"])

    def test_description_match_needs_an_object_code_in_the_same_event(self):
        for noun, conflict in (
            ("затвор 54Л007", True),
            ("счётчик ПС-15", True),
            ("ось ТП-83", True),
            ("клапан с кодом РК-85", True),
            ("клапан РК-85 по договору № РН-31", True),
            ("затвор № 910", False),
            ("затвор 6кг", False),
            ("полотно м2", False),
            ("видеоряд MP4", False),
            ("видеоряд в формате AV1", False),
            ("формат H265", False),
            ("протокол СД-76", False),
            ("договор ДЛ-712", False),
            ("заявку ПС-15", False),
            ("задание ДД-51", False),
            ("затвор по заявке № ПС-15", False),
            ("затвор на стенде ПС-15", False),
            ("затвор. Протокол ПС-15", False),
        ):
            with self.subTest(noun=noun):
                docs = {
                    "specification": sheet(
                        "specification", ("Работа", "Часы"), (f"Проверить {noun}", "6")
                    ),
                    "report": sheet(
                        "report", ("Работа", "Часы"),
                        (f"{noun} проверен", "6"), (f"Проверен {noun}", "8"),
                    ),
                }
                self.assertEqual(tools(docs).disputed("specification:2", ["report:2"]), conflict)

    def test_description_code_does_not_override_other_populated_fields(self):
        labels = ("Работа", "Площадка", "Ответственный", "Масса, кг")
        for place, person, serial, conflict in (
            ("Запад", "Орехов", "№ Л-44", False),
            ("Юг", "Ким", "№ Л-44", False),
            ("Юг", "Орехов", "№ Л-45", False),
            ("Юг", "Орехов", "№ Л-44", True),
        ):
            with self.subTest(place=place, person=person, serial=serial):
                docs = {
                    "specification": sheet(
                        "specification", labels, ("Проверить клапан ТС-109", "Юг", "Орехов", "7")
                    ),
                    "report": sheet(
                        "report", (*labels, "Серийный номер"),
                        ("Клапан ТС-109 проверен", "Юг", "Орехов", "7", "№ Л-44"),
                        ("Проверен клапан ТС-109", place, person, "9", serial),
                    ),
                }
                self.assertEqual(tools(docs).disputed("specification:2", ["report:2"]), conflict)

    @staticmethod
    def readings(label, *rows):
        return {
            "specification": sheet(
                "specification", (label, "Работа", "Смещение, мм"),
                ("Р-08/072", "Измерить вал", "58"),
            ),
            "report": sheet("report", ("Работа", "Смещение, мм", label), *rows),
        }

    def test_uncited_conflict_reaches_the_finding_in_either_order(self):
        good = ("Вал измерен", "58", "Р-08/072")
        bad = ("Измерен вал", "49", "Р-08/072")
        for label in ("Серийный номер", "ID объекта", "ID"):
            for rows, selected in (((good, bad), 2), ((bad, good), 3)):
                with self.subTest(label=label, selected=selected):
                    docs = self.readings(label, *rows)
                    result, _ = replay(docs, [item(1, verdict="context"), item(2, selected)])
                    self.assertEqual(result["execution"]["status"], "complete")
                    decision = semantic(result)[1]
                    self.assertEqual(decision["verdict"], "manual")
                    refs = [f"report:{selected}", f"report:{5 - selected}"]
                    self.assertEqual(decision["evidence"], refs)
                    self.assertTrue(
                        any(
                            {"specification:2", *refs} <= set(f["sources"])
                            for f in result["findings"]
                        )
                    )

    def test_all_related_readings_keep_their_own_keys_actions_and_units(self):
        rows = (
            ("Вал измерен", "58", "Р-08/072"),
            ("Измерен вал", "47", "Р-08/72"),
            ("Вал заменён", "37", "Р-08/072"),
            ("Измерен подшипник", "83", "Р-08/072"),
            ("Код вала", "Смещение, см", "Работа"),
            ("Р-08/072", "5,80", "Измерен вал"),
            ("Код вала", "Допуск, мм", "Работа"),
            ("Р-08/072", "32", "Вал измерен"),
        )
        contrary = (
            ("Код вала", "Смещение, см", "Работа"),
            ("Р-08/072", "5,1", "Вал измерен"),
            ("Р-08/072", "6", "Измерен вал"),
        )
        for conflict in (False, True):
            docs = self.readings("Код вала", *rows, *(contrary if conflict else ()))
            audit = tools(docs)
            for reverse in (True, False):
                with self.subTest(conflict=conflict, reverse=reverse):
                    status, _, evidence = review_proof(
                        audit, "specification:2", "supported", ["report:2"],
                        gap=False, rechecked=reverse, links=(), reverse=reverse,
                        conflict=None, unlinked=False,
                    )
                    self.assertEqual(status, "insufficient" if conflict else "supported")
                    self.assertEqual(
                        evidence, ["report:2", "report:11", "report:12"]
                        if conflict else ["report:2"],
                    )

    def test_denial_is_isolated_only_by_a_comparable_complete_identifier(self):
        for label in ("Код", "ID объекта", "№ акта", "Акт", "Идентификатор изделия"):
            for value, expected in (
                ("Р-08/72", "covered"), ("Р-08/072", "manual"), (None, "manual"),
            ):
                with self.subTest(label=label, value=value):
                    audit = tools(self.readings(
                        label, ("Вал не измерен", "58", value),
                        ("Вал измерен", "58", "Р-08/072"),
                    ))
                    audit.read.update(audit.refs)
                    decision = audit.evaluate(item(2, 3))
                    self.assertEqual(decision["verdict"], expected)
                    self.assertEqual(
                        decision["evidence"],
                        ["report:3"] if expected == "covered" else ["report:3", "report:2"],
                    )

    def test_inconsistent_results_do_not_depend_on_the_selected_value(self):
        for with_target in (True, False):
            docs = self.readings(
                "Код", ("Вал измерен", "51", "Р-08/072"), ("Измерен вал", "58", "Р-08/072")
            )
            if not with_target:
                docs["specification"] = sheet(
                    "specification", ("Работа", "Код"), ("Измерить вал", "Р-08/072")
                )
            audit = tools(docs)
            audit.read.update(audit.refs)
            both = ["report:2", "report:3"]
            self.assertTrue(audit.disputed("specification:2", both))
            self.assertEqual(both, ["report:2", "report:3"])
            for selected in (2, 3):
                with self.subTest(with_target=with_target, selected=selected):
                    decision = audit.evaluate(item(2, selected))
                    self.assertEqual(decision["verdict"], "manual")
                    self.assertEqual(
                        decision["evidence"], [f"report:{selected}", f"report:{5 - selected}"]
                    )

    def test_equal_task_number_cannot_merge_distinct_report_objects(self):
        source = sheet("specification", ("№ задачи", "Работа"), ("АБ-14", "Осмотреть трос"))
        for other, expected in (("И-180", False), ("И-018", True)):
            with self.subTest(other=other):
                report = sheet(
                    "report", ("№ задачи", "Серийный номер", "Работа", "Толщина, мм"),
                    ("АБ-14", "И-018", "Трос осмотрен", "17"),
                    ("АБ-14", other, "Осмотрен трос", "13"),
                )
                audit = tools({"specification": source, "report": report})
                self.assertEqual(audit.disputed("specification:2", ["report:2"]), expected)

    def test_composite_identity_and_unverified_columns_cannot_hide_a_denial(self):
        header = ("Код узла", "Работа", "№ задачи", "Код линии")
        for labels, other, expected in (
            (header, ("074", "Ротор не испытан", "Д-2", "7"), "covered"),
            (header, ("074", "Ротор не испытан", "Д-2", "007"), "manual"),
            (header, ("074", "Ротор не испытан", "Д-2", None), "manual"),
            (("№ п/п", "Работа"), ("75", "Ротор не испытан"), "manual"),
            (("ID", "Работа", "ID"), ("71", "Ротор не испытан", "53"), "manual"),
        ):
            with self.subTest(labels=labels, other=other):
                docs = {
                    "specification": sheet(
                        "specification", header, ("074", "Испытать ротор", "Д-2", "007")
                    ),
                    "report": sheet(
                        "report", header, ("074", "Ротор испытан", "Д-2", "007"),
                        labels, other,
                    ),
                }
                audit = tools(docs)
                audit.read.update(audit.refs)
                decision = audit.evaluate(item(2, 2))
                self.assertEqual(decision["verdict"], expected)
                self.assertEqual("report:4" in decision["evidence"], expected == "manual")


class TableEvidenceTests(unittest.TestCase):
    def test_untyped_references_preserve_digits_even_with_a_unit_like_suffix(self):
        for label, code, different in (
            ("Пропуск", "0009 В", "9 В"),
            ("Индекс партии", "14 кг", "14000 г"),
            ("Шифр заявки", "005 km", "5000 m"),
        ):
            for actual in (code, different):
                with self.subTest(label=label, actual=actual):
                    docs = documents(
                        {"Количество": "1,5 кг", label: code},
                        {label: actual, "Количество": "1500 г"},
                    )
                    audit = tools(docs)
                    self.assertEqual(audit.fields["specification:2"][label], code)
                    self.assertEqual(
                        audit.disputed("specification:2", ["report:2"]), actual != code
                    )

    def test_measurement_role_is_required_for_conversion(self):
        for label, expected in (("Масса", False), ("Обозначение", True)):
            with self.subTest(label=label):
                audit = tools(documents({label: "4 кг"}, {label: "4000 г"}))
                self.assertEqual(audit.disputed("specification:2", ["report:2"]), expected)

    def test_code_identity_includes_its_column(self):
        source = {"Шифр партии": "008 М"}
        for label in ("Шифр партии", "Шифр пропуска"):
            with self.subTest(label=label):
                audit = tools(documents(source, {label: "008 М"}))
                self.assertEqual(
                    audit.disputed("specification:2", ["report:2"]), label not in source
                )
        source["Код точки"] = "8 М"
        for first, second in (("8 М", "008 М"), ("008 М", "8 М")):
            with self.subTest(first=first):
                report = {"Код точки": first, "Шифр партии": second}
                audit = tools(documents(source, report))
                self.assertEqual(
                    audit.disputed("specification:2", ["report:2"]), source != report
                )

    def test_bad_proof_cannot_override_a_named_condition(self):
        for field, required, actual in (
            ("Количество", "12", "21"),
            ("Объект", "Линия В", "Линия Б"),
            ("Ответственный", "М. А. Белова", "А. М. Белова"),
            ("Код допуска", "Т-12", "Т-21"),
            ("Ед. изм.", "см", "мм"),
        ):
            with self.subTest(field=field):
                docs = documents({field: required}, {field: actual})
                result, _ = replay(docs, [item(1, verdict="context"), item(2, 2)])
                self.assertEqual(result["execution"]["status"], "complete")
                self.assertEqual(semantic(result)[1]["verdict"], "manual")

    def test_reordered_fields_are_lossless_for_search_and_proof(self):
        source = {"Количество": "1,25", "Ед. изм.": "км", "Объект": "Линия  Ж-7"}
        report = {"Объект": "Линия Ж-7", "Единица измерения": "м", "Кол-во": "1 250"}
        docs = documents(source, report)
        result, calls = replay(docs, [item(1, verdict="context"), item(2, 2)])
        self.assertEqual(semantic(result)[1]["verdict"], "covered")
        expected = {"Работа": "Проверить привод", **source}
        actual = {**report, "Описание работы": "Привод проверен"}
        search = next(call for call in calls if "sources" in call)
        self.assertIn(expected, [row.get("fields") for row in search["sources"]])
        self.assertIn(actual, [row.get("fields") for row in search["report"]])
        source_text = docs["specification"].fragments[1].text
        proofs = [call for call in calls if call.get("source") == source_text]
        self.assertTrue(proofs)
        for proof in proofs:
            self.assertEqual(proof["source_fields"], expected)
            self.assertEqual(proof["report_fields"]["r2"], actual)
        self.assertEqual(semantic(result)[1]["source_quote"], source_text)

    def test_role_bound_numbers_identifiers_and_units(self):
        source = {
            "№ задачи": "К-007",
            "Количество": "4,50",
            "Ед. изм.": "кг",
            "Цена": "1 200,50",
            "Сумма": "5 402,25",
            "Часы": "3,25",
        }
        actual = {
            "Сумма": "5402.25",
            "Часы": "3.250",
            "Единица измерения": "г",
            "Кол-во": "4500",
            "Цена": "1200.5",
            "Номер задачи": "№ К-007",
        }
        for change in (
            {},
            {"Номер задачи": "К-7"},
            {"Номер задачи": "К-008"},
            {"Кол-во": "4,5"},
            {"Единица измерения": "кг"},
            {"Цена": "5402.25", "Сумма": "1200.5"},
            {"Сумма": None},
            {"Кол-во": "4 50 0"},
            {"Часы": "3.24"},
            {"Единица измерения": None},
        ):
            with self.subTest(change=change):
                audit = tools(documents(source, {**actual, **change}))
                self.assertEqual(
                    audit.disputed("specification:2", ["report:2"]), bool(change)
                )

    def test_no_borrowing_fields_or_outcomes_from_another_task(self):
        docs = documents({"Номер задачи": "А-6", "Объект": "Цех Р", "Сумма": "860"}, {})
        docs["report"] = sheet(
            "report",
            ("Работа", "Объект", "ID", "Сумма"),
            ("Привод проверен", "Цех Р", "А-7", "860"),
            ("Привод проверен", "Цех С", "А-6", "860"),
            ("Смета составлена", "Цех Р", "А-6", "860"),
        )
        audit = tools(docs)
        for refs in (["report:2", "report:3"], ["report:2", "report:4"]):
            self.assertTrue(audit.disputed("specification:2", refs))

    def test_missing_and_unrecognized_columns_are_not_discarded(self):
        for source, report in (
            ({"Условия хранения": "Без света"}, {}),
            ({"Условия хранения": "Без света"}, {"Порядок доставки": "Без света"}),
            ({"Формат": "PDF", "Язык": "ES"}, {"Язык": "ES", "Формат": None}),
            ({"Количество": "12", "Ед. изм.": "шт."}, {"Количество": "12"}),
            ({"Количество": None}, {"Количество": "12"}),
        ):
            with self.subTest(source=source):
                audit = tools(documents(source, report))
                self.assertTrue(audit.disputed("specification:2", ["report:2"]))

    def test_explicit_task_id_survives_renumbering_and_row_selection(self):
        docs = documents(
            {"№ п/п": "1", "№ задачи": "И-014", "Объект": "Зал А"},
            {"Объект": "Зал А", "ID": "И-014", "№ п/п": "5"},
        )
        audit = tools(docs)
        self.assertFalse(audit.disputed("specification:2", ["report:2"]))
        self.assertTrue(audit.disputed("specification:2", ["report:1"]))
        self.assertTrue(audit.disputed("specification:2", []))

    def test_named_fields_and_unlabelled_extras_remain_visible(self):
        docs = documents({"Ответственный": "Оператор"}, {})
        docs["report"] = sheet(
            "report",
            ("Работа", "Ответственный"),
            ("Привод проверен", "Оператор", "С ограничениями"),
        )
        audit = tools(docs)
        self.assertEqual(audit.fields["report:2"]["Ответственный"], "Оператор")
        self.assertIn("С ограничениями", audit.fields["report:2"].values())
        self.assertTrue(audit.disputed("specification:2", ["report:2"]))

    def test_same_address_on_another_sheet_does_not_inherit_the_schema(self):
        docs = documents({"Допуск": "А-15"}, {"Допуск": "А-15"})
        docs["report"].fragments[1].location = "лист «Архив», строка 2"
        self.assertTrue(tools(docs).disputed("specification:2", ["report:2"]))

    def test_excel_number_is_usable_but_formula_cache_is_not(self):
        for role, col in (("specification", "B"), ("report", "A")):
            for formula in ("", "<f>C15</f>"):
                with self.subTest(role=role, formula=formula):
                    docs = documents({"Часы": "7,5"}, {"Часы": "7,5"})
                    row = docs[role].fragments[1]
                    xml = ET.fromstring(
                        f'<row xmlns="{SHEET[1:-1]}" r="2">'
                        f'<c r="{col}2">{formula}<v>75E-1</v></c></row>'
                    )
                    (cell,) = workbook_cells([], set(), row.id, "Задания", xml)
                    row.cells["AB".index(col)] = cell
                    audit = tools(docs)
                    self.assertEqual(audit.fields[row.id]["Часы"], cell.text)
                    self.assertEqual(
                        audit.disputed("specification:2", ["report:2"]), bool(formula)
                    )

    def test_repeated_headers_cannot_overwrite_a_conflicting_field(self):
        for heading in ("Объект", "Категория"):
            docs = documents({heading: "Блок Л"}, {})
            cells = ("Блок М", "Привод проверен", "Блок Л")
            docs["report"] = sheet("report", (heading, "Работа", heading), cells)
            audit = tools(docs)
            self.assertCountEqual(audit.fields["report:2"].values(), cells)
            self.assertTrue(audit.disputed("specification:2", ["report:2"]))

    def test_units_in_headings_and_cells_must_agree(self):
        for source, actual in (
            ({"Объём, м³": "0,45"}, {"Количество": "450", "Ед. изм.": "л"}),
            ({"Количество": "900 г"}, {"Количество": "0,9 килограмма"}),
        ):
            with self.subTest(source=source):
                audit = tools(documents(source, actual))
                self.assertFalse(audit.disputed("specification:2", ["report:2"]))
        for source, actual in (
            ({"Сумма, тыс. руб.": "25"}, {"Сумма, руб.": "25"}),
            ({"Количество": "2", "Ед. изм.": "МВт"}, {"Количество": "2 мВт"}),
            ({"Количество, л": "6"}, {"Количество": "6 мл", "Ед. изм.": "л"}),
        ):
            with self.subTest(source=source):
                audit = tools(documents(source, actual))
                self.assertTrue(audit.disputed("specification:2", ["report:2"]))

    def test_ambiguous_units_never_match_themselves(self):
        for symbol in ("mv", "МПА", "МW", "Mb"):
            for fields in (
                {"Количество": f"8 {symbol}"},
                {"Количество": "8", "Ед. изм.": symbol},
                {f"Кол-во ({symbol})": "8"},
                {"Единица измерения": symbol},
                {"Показатель": f"8 {symbol}"},
                {f"Показатель, {symbol}": "8"},
            ):
                with self.subTest(fields=fields):
                    audit = tools(documents(fields, fields))
                    self.assertTrue(audit.disputed("specification:2", ["report:2"]))

    def test_si_prefixes_preserve_case_across_columns(self):
        for source, equivalent, different in (
            ({"Объём, Мл": "0,02"}, {"Количество": "20000 л"}, {"Объём, мл": "0,02"}),
            (
                {"Количество": "32", "Ед.": "mV"},
                {"Кол-во (V)": "0,032"},
                {"Количество": "32 MV"},
            ),
            (
                {"Кол-во": "0,04 МПа"},
                {"Количество": "40", "Ед. изм.": "кПа"},
                {"Количество": "0,04 мПа"},
            ),
            (
                {"Давление": "2 MPa"},
                {"Давление": "2000 kPa"},
                {"Давление": "2 mPa"},
            ),
            (
                {"Давление, МПа": "2"},
                {"Давление (кПа)": "2000"},
                {"Давление, мПа": "2"},
            ),
            (
                {"Скорость": "16 мм/с"},
                {"Скорость": "0,016 м/с"},
                {"Скорость": "16 Мм/с"},
            ),
            (
                {"Количество": "25 mm^2"},
                {"Кол-во": "0,000025 м²"},
                {"Кол-во": "25 Mm^2"},
            ),
        ):
            for report, disputed in ((equivalent, False), (different, True)):
                with self.subTest(source=source, report=report):
                    audit = tools(documents(source, report))
                    self.assertEqual(
                        audit.disputed("specification:2", ["report:2"]), disputed
                    )
                    self.assertEqual(
                        audit.fields["specification:2"],
                        {"Работа": "Проверить привод", **source},
                    )

    def test_task_ids_and_unknown_units_keep_their_own_comparison_rules(self):
        source = {"№ задачи": "MV-008", "Ед.": "рулон", "Количество": "8"}
        report = {"ID": "mv-008", "Кол-во": "8 рулон"}
        for change in ({}, {"ID": "MV-8"}, {"Кол-во": "8 лист"}):
            with self.subTest(change=change):
                audit = tools(documents(source, {**report, **change}))
                self.assertEqual(
                    audit.disputed("specification:2", ["report:2"]), bool(change)
                )

    def test_numeric_codes_and_distinct_properties_do_not_merge(self):
        for source, report in (
            ({"Код детали": "001A"}, {"Код детали": "1A"}),
            ({"Нагрузка, W": "40"}, {"Потери, W": "40"}),
            ({"Ток, A": "1", "Ток, mA": "2"}, {"Ток": "2 mA"}),
            ({"Ток, A": "2 mA"}, {"Ток": "2 mA"}),
        ):
            with self.subTest(source=source, report=report):
                audit = tools(documents(source, report))
                self.assertTrue(audit.disputed("specification:2", ["report:2"]))
