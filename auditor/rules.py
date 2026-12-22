"""Детерминированные проверки явно подписанных полей проекта МЭЦ."""

from collections import Counter
from decimal import localcontext
from itertools import combinations

from auditor.documents import Document
from auditor.rules_attributes import check_attributes
from auditor.rules_budget import read_budget
from auditor.rules_core import DASHES, Field, refs_for, round_money, show_money
from auditor.rules_costs import check_costs
from auditor.rules_fields import (
    CONTRACT_REQUIRED,
    FULL,
    PARTIAL,
    PHOTO_EVIDENCE,
    PHOTO_REQUIRED,
    PRIMARY_NAMES,
    Reference,
    amount,
    contract_reference,
    fallback,
    matching_lines,
    payment_basis,
    period,
    photo_dates,
    photo_items,
    primary_reference,
    requirements,
)
from auditor.rules_narrative import check_narrative
from auditor.rules_tasks import check_tasks

# Для сходства важен регистр исходной буквы: B похоже на В, но b не на в.
OCR_LETTERS = str.maketrans("ABCEHKMOPTXaceopxy", "АВСЕНКМОРТХасеорху")


class ReferenceGroup:
    """Все чтения номера одного документа, включая происхождение каждой даты."""

    def __init__(self, fields, ocr_refs):
        readings = [
            pair
            for field in fields
            for pair in (
                field.occurrences() if isinstance(field, Reference) else [(field, None)]
            )
        ]
        self.numbers = {}
        self.facts = {}
        self.dated = {}
        for field, day in sorted(
            readings, key=lambda pair: pair[0].refs[-1] in ocr_refs
        ):
            self.numbers.setdefault(field.value, field)
            self.facts.setdefault((field.value, day), field)
            if day:
                self.dated.setdefault((field.value, day), []).append(field)
        # При совпадении проверены все исходные фрагменты, включая повторы.
        self.coverage = Field(refs=tuple(refs_for(self.support, *fields)))
        # Нет общей датированной альтернативы, если хотя бы один номер без даты.
        if self.numbers.keys() != {value for value, _ in self.dated}:
            self.dated.clear()

    @property
    def support(self):
        return Field(refs=tuple(refs_for(*self.facts.values())))

    @property
    def single(self):
        if len(self.numbers) == 1:
            return next(iter(self.numbers.values()))
        return Field(refs=self.support.refs, issue="указано несколько номеров")


class Result:
    def __init__(self, documents):
        self.documents = documents
        self.findings = []
        self.calculations = []
        self.sum_observations = []
        self.comparisons = []
        self.checks = {}
        self.reviewed = set()
        self.parents = {}
        self.expected = set()
        self.ocr_refs = set()
        for role, document in documents.items():
            for part in document.fragments:
                if part.ocr:
                    self.ocr_refs.add(part.id)
                for cell in part.cells:
                    self.parents[cell.id] = part.id
                    if part.ocr or cell.ocr:
                        self.ocr_refs.add(cell.id)
                if role in {"application", "specification"} or any(
                    cell.number is not None or cell.formula for cell in part.cells
                ):
                    self.expected.add(part.id)

    def state(self, code, status, refs=()):
        self.checks.setdefault(code, Counter())[status] += 1
        if status in {"passed", "failed"}:
            self.reviewed.update(self.parents.get(ref, ref) for ref in refs)

    def finding(self, code, kind, message, refs, recommendation, calculation=None):
        self.findings.append(
            {
                "code": code,
                "type": kind,
                "explanation": message,
                "recommendation": recommendation,
                "severity": "medium" if kind == "manual" else "high",
                "confidence": "medium"
                if kind == "manual" or self.ocr_refs.intersection(refs)
                else "high",
                "sources": list(refs),
                **({"calculation": calculation} if calculation else {}),
            }
        )

    def compare(self, code, kind, message, refs):
        if refs:
            self.comparisons.append(
                {
                    "code": code,
                    "source": refs[0],
                    "evidence": refs[1:],
                    "verdict": kind,
                    "explanation": message,
                }
            )
        status = {
            "covered": "passed",
            "context": "not_applicable",
            "manual": "manual",
        }.get(kind, "failed")
        self.state(code, status, refs)

    def manual(self, code, label, *fields, reason="", recommendation=None):
        refs = refs_for(*fields)
        if not refs:
            refs = [
                ref
                for role in sorted(self.documents)
                for ref in fallback(self.documents[role])
            ][:1]
        issues = dict.fromkeys(field.issue for field in fields if field.issue)
        required = reason or "; ".join(issues) or "недостаточно однозначных данных"
        message = (
            f"Требуется ручная сверка по пункту «{label}», "
            f"поскольку {required.removesuffix('.')}."
        )
        self.compare(code, "manual", message, refs)
        self.finding(
            code,
            "manual",
            message,
            refs,
            recommendation
            or "Уточнить исходные реквизиты или приложить читаемый документ с нужными полями.",
        )

    def prefer_reference(self, choices, key, field):
        # У перенесённого заголовка последний фрагмент содержит сам номер.
        if key not in choices or (
            choices[key].refs[-1] in self.ocr_refs
            and field.refs[-1] not in self.ocr_refs
        ):
            choices[key] = field

    def number_proofs(self, groups, roles):
        proofs = {}
        for role, group in groups.items():
            if role in roles:
                for value, field in group.numbers.items():
                    self.prefer_reference(proofs, value, field)
        return proofs

    def ocr_variants(self, fields):
        if not self.ocr_refs or not all(isinstance(f, Reference) for f in fields):
            return False
        native = {f.value for f in fields if f.refs[-1] not in self.ocr_refs}
        if len(native) > 1 or len({f.value for f in fields}) < 2:
            return False
        shapes = {
            "".join(number.split()).translate(DASHES).translate(OCR_LETTERS)
            for field in fields
            for number, _, _ in field.originals
        }
        return len(shapes) == 1

    def date_conflict(self, left, right):
        # Идентичная обычная копия предпочтительна для цитаты, но не должна
        # стирать сведения о распознавании похожих букв в другом слое.
        if not left.dated or not right.dated:
            return False
        for (number, day), entries in left.dated.items():
            for (other, issued), copies in right.dated.items():
                if day == issued or (
                    number != other
                    and not any(
                        self.ocr_variants((a, b)) for a in entries for b in copies
                    )
                ):
                    return False
        return True

    def reference_groups(self, code, label, sources):
        groups = {
            role: ReferenceGroup(fields, self.ocr_refs)
            for role, fields in sources.items()
            if fields
        }
        different = set()
        conflicts = set()
        date_roles = set()
        for left, right in combinations(groups, 2):
            a, b = groups[left], groups[right]
            # Противоречие доказано, только если ни одна пара не согласуется.
            if all(
                x.value != y.value and not self.ocr_variants((x, y))
                for x in a.numbers.values()
                for y in b.numbers.values()
            ):
                different.update((left, right))
            if self.date_conflict(a, b):
                conflicts.update(a.dated, b.dated)
                date_roles.update((left, right))

        disputed = set()
        if conflicts:
            proofs = {}
            for role, group in groups.items():
                for key, field in group.facts.items():
                    if key in conflicts:
                        disputed.add(role)
                        # Заменять свидетеля может только однозначный дубль.
                        if role in date_roles or len(group.dated) == 1:
                            self.prefer_reference(proofs, key, field)
            numbers = self.number_proofs(groups, different)
            combined = bool(numbers) and numbers.keys() <= {
                number for number, _ in conflicts
            }
            reason = "номера и даты" if combined else "даты"
            details = ", ".join(
                f"«{number}» от {day:%d.%m.%Y}"
                for field in proofs.values()
                for number, day, _ in field.originals
            )
            evidence = list(proofs.values())
            if combined:
                evidence.extend(numbers.values())
                disputed.update(different)
                different.clear()
            self.conflict(
                code,
                f"{label}. Различаются {reason} документов {details}.",
                refs_for(*evidence),
                "Сверить номера и даты по оригиналам документов.",
            )
        for role, group in groups.items():
            if len(groups) < 2 or role in disputed or role in different:
                continue
            if group.single and len(group.dated) > 1:
                peers = [
                    g.single
                    for r, g in groups.items()
                    if r != role and g.single.value == group.single.value
                ]
                self.manual(
                    code,
                    label,
                    *peers,
                    group.support,
                    reason="одному номеру в одном документе соответствуют разные даты",
                )
                disputed.add(role)
        return groups, disputed, different

    def review_ocr_reference(self, code, label, fields):
        if not self.ocr_variants(fields):
            return False
        numbers = dict.fromkeys(
            number for field in fields for number, _, _ in field.originals
        )
        quoted = ", ".join(f"«{number}»" for number in numbers)
        self.manual(
            code,
            label,
            *fields,
            reason=(
                f"номера {quoted} различаются только похожими буквами латиницы и кириллицы. "
                "При распознавании текста (OCR) эти буквы могли быть перепутаны"
            ),
            recommendation="Сверить написание номера с оригиналами документов.",
        )
        return True

    def conflict(self, code, message, refs, recommendation):
        self.compare(code, "conflict", message, refs)
        self.finding(code, "conflict", message, refs, recommendation)

    def calculate(self, code, label, operation, operands, claimed, *, related=()):
        fields = [*operands, claimed]
        if not all(fields):
            self.manual(code, label, *fields)
            return
        values = [field.value for field in operands]
        computed = round_money(
            values[0] * values[1] if operation == "product" else sum(values)
        )
        delta = claimed.value - computed
        sources = [field.refs[0] for field in fields]
        record = {
            "code": code,
            "label": label,
            "operation": operation,
            "operands": [format(value, "f") for value in values],
            "computed": format(computed, "f"),
            "claimed": format(claimed.value, "f"),
            "delta": format(delta, "f"),
            "matches": not delta,
            "sources": sources,
        }
        self.calculations.append(record)
        refs = refs_for(*fields)
        self.state(code, "failed" if delta else "passed", refs)
        if delta:
            for finding in self.findings:
                if finding["code"] not in related or "calculation" not in finding:
                    continue
                other = finding["calculation"]
                if {other["claimed"], other["computed"]} == {
                    record["claimed"],
                    record["computed"],
                }:
                    finding["sources"] = list(
                        dict.fromkeys([*finding["sources"], *refs])
                    )
                    if self.ocr_refs.intersection(refs):
                        finding["confidence"] = "medium"
                    finding["explanation"] += (
                        f" Это же расхождение подтверждает проверка «{label}»."
                    )
                    return
            self.finding(
                code,
                "amount",
                f"{label}. Указано {show_money(claimed.value)}, "
                f"ожидается {show_money(computed)} Разница {show_money(delta)}",
                refs,
                "Сверить значения по указанным источникам и уточнить сумму.",
                record,
            )

    def observe_sum(self, amounts, footer):
        # Знак разницы тот же, что в calculate. У последней суммы нет
        # доказанного охвата, поэтому не создаём расчёт или вердикт по ней.
        computed = round_money(sum(item.value for item in amounts))
        last = footer.amount.value
        delta = last - computed
        sources = refs_for(*amounts, footer.amount)
        caption = footer.caption.text.strip()
        self.sum_observations.append({
            "code": "budget_total",
            "operation": "sum",
            "scope": "unverified",
            "caption": caption,
            "caption_source": footer.caption.id,
            "operands": [format(item.value, "f") for item in amounts],
            "computed": format(computed, "f"),
            "last_amount": format(last, "f"),
            "delta": format(delta, "f"),
            "sources": sources,
        })
        message = (
            f"Сумма позиций - {show_money(computed)} "
            f"В строке «{caption}» указано {show_money(last)} "
            f"Разница составляет {show_money(delta)} "
            "Из подписи неясно, входят ли в сумму все позиции."
        )
        refs = [*sources, footer.caption.id]
        self.compare("budget_total", "manual", message, refs)
        self.finding(
            "budget_total",
            "manual",
            message,
            refs,
            "Сверьте состав суммы по оригиналу калькуляции.",
        )

    def finish(self):
        counts = sum(self.checks.values(), Counter())
        reviewed = self.reviewed & self.expected
        return {
            "findings": self.findings,
            "comparisons": self.comparisons,
            "calculations": self.calculations,
            "sum_observations": self.sum_observations,
            "coverage": {
                "documents": len(self.documents),
                "required": len(self.expected),
                "reviewed": len(reviewed),
                "calculations": len(self.calculations),
                "covered": sum(
                    item["verdict"] == "covered" for item in self.comparisons
                ),
                "manual": counts["manual"],
                "confirmed": sum(item["type"] != "manual" for item in self.findings),
                "not_applicable": counts["not_applicable"],
                "unreviewed": sorted(self.expected - reviewed),
                "by_code": {code: dict(checks) for code, checks in self.checks.items()},
            },
            "execution": {
                "source": "rules",
                "steps": sum(counts.values()),
                "tool_calls": 0,
            },
        }


def check_budget(result, document):
    budget = read_budget(document)
    budget.check_hours(result)
    if not budget.entries:
        result.manual(
            "budget_product",
            "Пересчёт строк калькуляции",
            budget.total,
            reason=budget.total.issue or "строки затрат не найдены",
        )
    for entry in budget.entries:
        result.calculate(
            "budget_product",
            f"Стоимость позиции «{entry.name}»",
            "product",
            [entry.quantity, entry.price],
            entry.amount,
        )
    amounts = [entry.amount for entry in budget.entries]
    if budget.unscoped:
        result.observe_sum(amounts, budget.unscoped)
    elif budget.total.absent:
        result.state("budget_total", "not_applicable")
    elif not amounts or budget.issues:
        result.manual(
            "budget_total",
            "Сумма строк калькуляции",
            budget.total,
            *budget.issues,
            reason="" if amounts else budget.total.issue or "строки затрат не найдены",
        )
    else:
        result.calculate(
            "budget_total", "Сумма строк калькуляции", "sum", amounts, budget.total
        )
    return budget


def budget_operands(budget):
    # Нечитаемый или неоднозначный итог нельзя заменить суммой позиций.
    if budget.unscoped:
        return []
    if not budget.total.absent:
        return [budget.total] if budget.total else [budget.total, *budget.issues]
    amounts = []
    for entry in budget.entries:
        fields = (entry.quantity, entry.price, entry.amount)
        if not all(fields) or (
            round_money(entry.quantity.value * entry.price.value) != entry.amount.value
        ):
            amounts.append(
                Field(
                    refs=tuple(refs_for(*fields)),
                    issue="не подтверждена сумма одной или нескольких позиций",
                )
            )
        else:
            amounts.append(entry.amount)
    return [*amounts, *budget.issues]


def check_totals(result, contract, budget, report):
    operands = budget_operands(budget)
    operation = "sum" if len(operands) > 1 else "equal"
    label = "Сумма строк калькуляции" if budget.total.absent else "Итог калькуляции"
    if not contract and not contract.absent:
        result.manual("contract_total", "Сумма договора в заявке", contract)
    elif contract.absent or not operands:
        result.state("contract_total", "not_applicable")
    else:
        result.calculate(
            "contract_total",
            f"{label} и сумма договора в заявке",
            operation,
            operands if budget.total.absent else [contract],
            contract if budget.total.absent else budget.total,
            related=("budget_total",),
        )

    if report.absent:
        result.state("report_total", "not_applicable")
        return
    if contract:
        result.calculate(
            "report_total",
            "Итог отчёта и сумма договора в заявке",
            "equal",
            [contract],
            report,
            related=("contract_total",),
        )

    if operands and report and "budget" in result.documents:
        result.calculate(
            "budget_report_total" if contract else "report_total",
            f"{label} и итог отчёта",
            operation,
            operands,
            report,
            related=("budget_total", "contract_total", "report_total"),
        )
    elif not contract:
        if not report:
            result.manual("report_total", "Итог отчёта", report)
        else:
            result.state("report_total", "not_applicable")


def check_contract_references(result, expected):
    labels = {"report": "Отчёт", **PRIMARY_NAMES}
    found = {
        role: contract_reference(result.documents.get(role), multiple=True)
        for role in labels
        if role == "report" or role in result.documents
    }
    groups, disputed, different = result.reference_groups(
        "contract_ref",
        "Номер договора",
        {
            role: field.value
            for role, field in {"application": expected, **found}.items()
            if field
        },
    )
    preferred = result.number_proofs(groups, different or groups)
    if different:
        names = {"application": "Заявка", **labels}
        evidence = []
        descriptions = []
        for role, group in groups.items():
            if role not in different:
                continue
            for number, item in group.numbers.items():
                if preferred[number] is item:
                    descriptions.append(f"{names[role]} - № {number.upper()}")
                    evidence.append(item)
        result.conflict(
            "contract_ref",
            "В документах указаны разные номера договора. "
            + ", ".join(descriptions)
            + ".",
            refs_for(*evidence),
            "Сверить номера договоров по оригиналам документов.",
        )

    original = groups.get("application")
    variants = {}
    for role, field in found.items():
        group = groups.get(role)
        if not original or not group:
            check_missing_contract_reference(
                result, expected, result.documents.get(role), labels[role], field
            )
            continue
        if role in disputed or "application" in disputed:
            continue
        if not original.single or not group.single:
            if role not in different and "application" not in different:
                result.manual(
                    "contract_ref", "Номер договора", original.single, group.single
                )
            continue
        item = group.single
        if role in different and (
            item.value != original.single.value
            or original.single.refs[-1] in result.ocr_refs
        ):
            continue
        if item.value != original.single.value:
            result.prefer_reference(variants, item.value, item)
        else:
            result.compare(
                "contract_ref",
                "covered",
                f"Документ «{labels[role]}» ссылается на договор № {item.value.upper()}.",
                refs_for(original.coverage, group.coverage),
            )
    if variants and original:
        anchor = preferred.get(original.single.value, original.single)
        result.review_ocr_reference(
            "contract_ref", "Номер договора", (anchor, *variants.values())
        )


def check_missing_contract_reference(
    result, expected: Field, document: Document | None, label, found
):
    code = "contract_ref"
    report = document if document is not None and document.role == "report" else None
    requirement = (
        matching_lines(result.documents.get("specification"), CONTRACT_REQUIRED)
        if report is not None
        else Field()
    )
    if found.absent and requirement.refs:
        result.manual(
            code, f"Номер договора в документе «{label}»", requirement, expected, found
        )
    elif (found.absent and expected.absent) or (
        report is not None
        and (found.absent or expected.absent)
        and (found or found.absent)
        and (expected or expected.absent)
        and not report.unverified_raster_pages
    ):
        result.state(code, "not_applicable")
    else:
        result.manual(code, f"Номер договора в документе «{label}»", expected, found)


def check_photos(result, specification, report):
    window = period(specification)
    photos, pending = photo_dates(report)
    requirement = matching_lines(specification, PHOTO_REQUIRED)
    evidence = matching_lines(report, PHOTO_EVIDENCE)
    if (
        photos.absent
        and not requirement.refs
        and not evidence.refs
        and not (report and report.unverified_raster_pages)
        and (window.absent or not pending)
    ):
        result.state("photo_date", "not_applicable")
        return
    for page, source in pending.items():
        result.manual("photo_date", f"Дата фото на странице {page} отчёта", source)
    if (not window and not pending) or photos.issue or (not window and photos.value):
        result.manual(
            "photo_date", "Даты фото в отчёте", window, photos, requirement, evidence
        )
    if not window or not isinstance(window.value, tuple):
        return
    start, end = window.value
    for photo in photo_items(photos):
        text = f"Дата фото {photo.value:%d.%m.%Y}, период работ {start:%d.%m.%Y} - {end:%d.%m.%Y}"
        refs = refs_for(window, photo)
        if start <= photo.value <= end:
            result.compare("photo_date", "covered", text + ".", refs)
        else:
            result.conflict(
                "photo_date",
                text + ". Дата фото за пределами периода.",
                refs,
                "Сверить дату съёмки и приложить фото за период выполнения работ.",
            )


def check_primary_amount(result, role, document, contract_amount):
    label = f"{PRIMARY_NAMES[role]} и сумма договора в заявке"
    code = f"{role}_total"
    reference = primary_reference(document, role)
    actual = amount(document)
    partial = matching_lines(document, PARTIAL)
    full = matching_lines(document, FULL)
    payment_recommendation = (
        "Сверить основание и график платежей с договором, "
        "при необходимости запросить подтверждение остатка."
        if role == "payment"
        else None
    )
    if not reference:
        result.manual(code, label, contract_amount, actual, reference)
    elif partial.refs:
        detail = "в документе есть признаки частичного расчёта или отдельного этапа"
        if actual and contract_amount:
            detail += (
                f" при сумме в документе {show_money(actual.value)} "
                f"и сумме договора {show_money(contract_amount.value)}"
            )
        result.manual(
            code,
            label,
            contract_amount,
            actual,
            partial,
            reason=detail,
            recommendation=payment_recommendation,
        )
    elif (
        role == "payment"
        and actual
        and contract_amount
        and actual.value != contract_amount.value
        and not full.refs
    ):
        result.manual(
            code,
            label,
            contract_amount,
            actual,
            reason=f"платёж {show_money(actual.value)} при сумме договора "
            f"{show_money(contract_amount.value)} может быть частью расчёта",
            recommendation=payment_recommendation,
        )
    else:
        result.calculate(code, label, "equal", [contract_amount], actual)


def check_payment_reference(result, payment, invoice):
    code = "payment_ref"
    label = "Основание платежа и реквизиты счёта"
    if payment is None:
        result.state(code, "not_applicable")
        return
    found = payment_basis(payment)
    expected = primary_reference(invoice, "invoice")
    if (
        not found
        or not expected
        or not isinstance(found.value, tuple)
        or not isinstance(expected.value, tuple)
    ):
        result.manual(code, label, expected, found)
        return
    refs = refs_for(expected, found)
    actual_num, actual_date = found.value
    number, when = expected.value
    if found.value == expected.value:
        result.compare(
            code,
            "covered",
            f"Основание платежа совпадает со счётом № "
            f"{number.upper()} от {when:%d.%m.%Y}.",
            refs,
        )
    else:
        result.conflict(
            code,
            f"Основание платежа указывает счёт № {actual_num.upper()} от "
            f"{actual_date:%d.%m.%Y}, загружен счёт № {number.upper()} от {when:%d.%m.%Y}.",
            refs,
            "Уточнить основание платежа или приложить счёт с указанными реквизитами.",
        )


def check_primary(result, documents, specification, contract_amount):
    checklist = requirements(specification)
    for role, name in PRIMARY_NAMES.items():
        document = documents.get(role)
        required = checklist.required.get(role)
        code = f"missing_{role}"
        if document is not None:
            if required:
                result.compare(
                    code,
                    "covered",
                    f"Требование ТЗ выполнено по комплектности. "
                    f"Документ «{name}» загружен.",
                    refs_for(required, Field(refs=fallback(document))),
                )
            else:
                result.state(code, "not_applicable")
            check_primary_amount(result, role, document, contract_amount)
        else:
            if required:
                message = f"ТЗ требует документ «{name}», файл в этой роли не загружен."
                result.compare(code, "missing", message, list(required.refs))
                result.finding(
                    code,
                    "missing",
                    message,
                    required.refs,
                    f"Загрузить документ «{name}».",
                )
            elif checklist.complete or not checklist.mentioned:
                result.state(code, "not_applicable")
            else:
                result.manual(
                    code,
                    f"Требование приложить документ «{name}»",
                    Field(refs=checklist.refs),
                    reason="перечень первичных документов в ТЗ не удалось установить",
                )
            result.state(f"{role}_total", "not_applicable")
            result.state("contract_ref", "not_applicable")


def run_rules(documents: dict[str, Document]) -> dict:
    """Сверяет фрагменты без внешних вызовов. Не изменяет исходные документы."""
    result = Result(documents)
    application = documents.get("application")
    specification = documents.get("specification")
    report = documents.get("report")
    contract_amount = amount(application, application=True)
    contract_number = contract_reference(application, multiple=True)
    with localcontext() as context:
        context.prec = 100
        budget = check_budget(result, documents.get("budget"))
        check_totals(result, contract_amount, budget, amount(report))
        check_photos(result, specification, report)
        check_contract_references(result, contract_number)
        check_primary(result, documents, specification, contract_amount)
        check_payment_reference(
            result, documents.get("payment"), documents.get("invoice")
        )
    check_tasks(result, documents)
    check_costs(result, budget, documents)
    check_narrative(result, budget, documents)
    check_attributes(result, documents)
    return result.finish()
