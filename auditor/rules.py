"""Детерминированные проверки явно подписанных полей проекта МЭЦ."""

from collections import Counter
from decimal import localcontext

from auditor.documents import Document
from auditor.rules_attributes import check_attributes
from auditor.rules_budget import read_budget
from auditor.rules_core import Field, refs_for, round_money, show_money
from auditor.rules_costs import check_costs
from auditor.rules_fields import (
    CONTRACT_REQUIRED,
    FULL,
    PARTIAL,
    PHOTO_EVIDENCE,
    PHOTO_REQUIRED,
    PRIMARY_NAMES,
    amount,
    contract_reference,
    fallback,
    matching_lines,
    payment_basis,
    period,
    photo_dates,
    primary_reference,
    requirements,
)
from auditor.rules_narrative import check_narrative
from auditor.rules_tasks import check_tasks


class Result:
    def __init__(self, documents):
        self.documents = documents
        self.findings = []
        self.calculations = []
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
                self.parents.update((cell.id, part.id) for cell in part.cells)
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

    def finish(self):
        counts = sum(self.checks.values(), Counter())
        reviewed = self.reviewed & self.expected
        return {
            "findings": self.findings,
            "comparisons": self.comparisons,
            "calculations": self.calculations,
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
    if not budget.entries:
        result.manual(
            "budget_product",
            "Пересчёт строк XLSX",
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
    if budget.total.absent:
        result.state("budget_total", "not_applicable")
    elif not amounts or budget.issues:
        result.manual(
            "budget_total",
            "Сумма строк XLSX",
            budget.total,
            *budget.issues,
            reason="" if amounts else budget.total.issue or "строки затрат не найдены",
        )
    else:
        result.calculate(
            "budget_total", "Сумма строк XLSX", "sum", amounts, budget.total
        )
    return budget


def check_totals(result, contract, budget, report):
    if not contract and not contract.absent:
        result.manual("contract_total", "Сумма договора в заявке", contract)
    elif contract.absent or budget.absent:
        result.state("contract_total", "not_applicable")
    else:
        result.calculate(
            "contract_total",
            "Итог XLSX и сумма договора в заявке",
            "equal",
            [contract],
            budget,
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

    if budget and report:
        result.calculate(
            "budget_report_total" if contract else "report_total",
            "Итог отчёта и итог сметы XLSX",
            "equal",
            [budget],
            report,
            related=("budget_total", "contract_total", "report_total"),
        )
    elif not contract:
        if not report:
            result.manual("report_total", "Итог отчёта", report)
        else:
            result.state("report_total", "not_applicable")


def check_contract_reference(result, expected, document, label):
    code = "contract_ref"
    found = contract_reference(document)
    refs = refs_for(expected, found)
    optional = document is not None and document.role == "report"
    requirement = (
        matching_lines(result.documents.get("specification"), CONTRACT_REQUIRED)
        if optional
        else Field()
    )
    if found.absent and requirement.refs:
        result.manual(
            code, f"Номер договора в документе «{label}»", requirement, expected, found
        )
    elif (found.absent and expected.absent) or (
        optional
        and (found.absent or expected.absent)
        and (found or found.absent)
        and (expected or expected.absent)
        and not document.unverified_raster_pages
    ):
        result.state(code, "not_applicable")
    elif not expected or not found:
        result.manual(code, f"Номер договора в документе «{label}»", expected, found)
    elif expected.value != found.value:
        result.conflict(
            code,
            f"В документе «{label}» указан договор № {found.value.upper()}, "
            f"в заявке указан № {expected.value.upper()}.",
            refs,
            "Сверить номер договора по заявке и подтверждающему документу.",
        )
    else:
        result.compare(
            code,
            "covered",
            f"Документ «{label}» ссылается на договор № {found.value.upper()}.",
            refs,
        )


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
    if not window:
        return
    start, end = window.value
    for photo in photos.value or ():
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
    if not found or not expected:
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


def check_primary(result, documents, specification, contract_amount, contract_number):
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
            check_contract_reference(result, contract_number, document, name)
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
    contract_number = contract_reference(application)
    with localcontext() as context:
        context.prec = 100
        budget = check_budget(result, documents.get("budget"))
        check_totals(result, contract_amount, budget.total, amount(report))
        check_photos(result, specification, report)
        check_contract_reference(result, contract_number, report, "Отчёт")
        check_primary(
            result, documents, specification, contract_amount, contract_number
        )
        check_payment_reference(
            result, documents.get("payment"), documents.get("invoice")
        )
    check_tasks(result, documents)
    check_costs(result, budget, documents)
    check_narrative(result, budget, documents)
    check_attributes(result, documents)
    return result.finish()
