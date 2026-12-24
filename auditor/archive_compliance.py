"""Дополнительные предметные проверки комплекта «Договор и отчёты»."""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from auditor.rules_core import Field, normalize, refs_for
from auditor.rules_fields import DATE, MONTHS, NUM_SIGN, parse_date

MONTH_NOM = (
    "январь",
    "февраль",
    "март",
    "апрель",
    "май",
    "июнь",
    "июль",
    "август",
    "сентябрь",
    "октябрь",
    "ноябрь",
    "декабрь",
)
MONTH_PREP = tuple(name[:-1] + "е" for name in MONTHS)
MONTH_MAP: dict[str, int] = {
    **{name: idx for idx, name in enumerate(MONTH_NOM, 1)},
    **{name: idx for idx, name in enumerate(MONTHS, 1)},
    **{name: idx for idx, name in enumerate(MONTH_PREP, 1)},
    "окябре": 10,
    "октяб": 10,
}
MONTH_WORD = "|".join(sorted(MONTH_MAP, key=len, reverse=True))
SHORT_DATE = r"\d{2}\.\d{2}\.\d{2}(?!\d)"
ANY_DATE = rf"(?:{DATE}|{SHORT_DATE})"
MONEY_RE = re.compile(r"(?<!\d)(\d{1,3}(?:[ \u00a0]\d{3})+|\d{4,})(?:[.,-](\d{2}))?(?!\d)")
FOREIGN_CURR_RE = re.compile(
    r"(?<!\d)(\d{1,3}(?:[ \u00a0]\d{3})*(?:[.,]\d{2})?)\s*(cny|usd|eur|gbp|aed|rmb)\b"
    r"|\b(cny|usd|eur|gbp|aed|rmb)\s*(\d{1,3}(?:[ \u00a0]\d{3})*(?:[.,]\d{2})?)",
    re.IGNORECASE,
)
WORD_DATE_RE = re.compile(
    rf"[«\"']?(\d{{1,2}})[»\"']?\s+({'|'.join(MONTHS)})\s+(\d{{4}})",
    re.IGNORECASE,
)
NUM_DATE_RE = re.compile(r"\b(\d{2})\.(\d{2})\.(\d{2,4})\b")
SIGN = rf"(?:{NUM_SIGN}|#|номер\b|n(?=\s*\d))"


def _parse_any_date(raw: str | None) -> date | None:
    if not raw:
        return None
    s = normalize(raw)
    if m := NUM_DATE_RE.search(s):
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if y < 100:
            y += 2000
        try:
            return date(y, mo, d)
        except ValueError:
            return None
    if m := WORD_DATE_RE.search(s):
        d, mo, y = int(m.group(1)), MONTHS.index(m.group(2)) + 1, int(m.group(3))
        try:
            return date(y, mo, d)
        except ValueError:
            return None
    try:
        return parse_date(s)
    except ValueError:
        return None


def _parse_money(raw: str) -> Decimal | None:
    cleaned = raw.replace("\u00a0", "").replace(" ", "").replace("-", ".").replace(",", ".")
    try:
        return Decimal(cleaned).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


def _money_values(text: str) -> list[Decimal]:
    out: list[Decimal] = []
    for m in MONEY_RE.finditer(text):
        whole = m.group(1).replace(" ", "").replace("\u00a0", "")
        frac = m.group(2)
        if frac is None and len(whole) < 4:
            continue
        # Отсекаем годы и реквизиты вроде 2025, 042202824
        if frac is None and (len(whole) == 4 and 1990 <= int(whole) <= 2099):
            continue
        if len(whole) > 9:
            continue
        val = _parse_money(f"{whole}.{frac or '00'}")
        if val is not None:
            out.append(val)
    return out


def _reporting_period(periods: dict[str, Field]) -> tuple[date, date, tuple[str, ...]] | None:
    for role in ("financial", "report", "act"):
        field = periods.get(role)
        if field and isinstance(field.value, tuple) and len(field.value) == 2:
            a, b = field.value
            if isinstance(a, date) and isinstance(b, date) and a <= b:
                return a, b, tuple(refs_for(field))
    return None


def _period_months(start: date, end: date) -> set[tuple[int, int]]:
    months: set[tuple[int, int]] = set()
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        months.add((y, m))
        m += 1
        if m > 12:
            m = 1
            y += 1
    return months


def _page_text(doc, page: int, *, native_only: bool = False) -> tuple[str, list[str]]:
    parts = [
        p for p in doc.fragments if p.page == page and (not native_only or not p.ocr)
    ]
    return "\n".join(normalize(p.text) for p in parts), [p.id for p in parts]


def _doc_has_regulation(docs) -> tuple[bool, str | None]:
    contract = docs.get("contract")
    if not contract:
        return False, None
    for part in contract.fragments:
        txt = normalize(part.text)
        if "регламент подготовки отчетной документации" in txt:
            return True, part.id
    return False, None


# ---------------------------------------------------------------------------
# 1. Дата счёта на оплату раньше окончания отчётного периода (не аванс)
# ---------------------------------------------------------------------------
INVOICE_HDR_RE = re.compile(
    rf"счет(?:\s+на\s+оплату)?\s*{SIGN}?\s*[\w./-]+\s+от\s+({ANY_DATE}|[«\"']?\d{{1,2}}[»\"']?\s+(?:{'|'.join(MONTHS)})\s+\d{{4}})",
    re.IGNORECASE,
)


def check_invoice_issue_date(result, docs, rows, periods) -> None:
    inv_doc = docs.get("invoice")
    rep = _reporting_period(periods)
    if not inv_doc or not rep:
        return
    start, end, period_refs = rep
    full_text = " ".join(r.text for r in rows.get("invoice", ()))
    if re.search(r"\b(?:аванс\w*|предоплат\w*)\b", full_text):
        return
    for row in rows.get("invoice", ()):
        if m := INVOICE_HDR_RE.search(row.text):
            issue_date = _parse_any_date(m.group(1))
            if issue_date and issue_date < end:
                refs = list(dict.fromkeys([*period_refs, row.ref]))
                result.conflict(
                    "invoice_issue_date",
                    f"Дата выставления счёта ({issue_date:%d.%m.%Y}) раньше окончания отчётного "
                    f"периода ({start:%d.%m.%Y}–{end:%d.%m.%Y}), при этом счёт не оформлен как авансовый.",
                    refs,
                    "Проверить дату выставления счёта на оплату: итоговый счёт за период выставляется после его завершения.",
                )
            return


# ---------------------------------------------------------------------------
# 2. Расхождение суммы счёта и акта (даже если период счёта ошибочен)
# ---------------------------------------------------------------------------
def check_invoice_act_amount(result, docs, periods, totals) -> None:
    inv = totals.get("invoice")
    act = totals.get("act")
    if not inv or not act or inv.value is None or act.value is None:
        return
    # Если периоды совпадают, period_totals уже выполнил сравнение.
    p_inv = periods.get("invoice")
    p_act = periods.get("act")
    if p_inv and p_act and p_inv.value == p_act.value:
        return
    if inv.value != act.value:
        refs = list(dict.fromkeys([*refs_for(inv), *refs_for(act)]))
        result.conflict(
            "invoice_act_amount",
            f"Сумма счёта на оплату ({inv.value:,.2f} руб.) не совпадает с суммой к оплате по акту "
            f"({act.value:,.2f} руб.).".replace(",", " "),
            refs,
            "Сверить сумму счёта на оплату с итоговой суммой акта сдачи-приёмки.",
        )


# ---------------------------------------------------------------------------
# 3. Акт: лишняя шапка «Приложение № N к Договору» и расхождение наименования услуги
# ---------------------------------------------------------------------------
APPENDIX_HEADER_RE = re.compile(r"приложение\s*№?\s*\d+\s+к\s+договору\b", re.IGNORECASE)
SERVICE_PHRASE_RE = re.compile(
    r"\bоказани[ея]\s+(услуг[аи]?)\s+по\s+([а-яёa-z0-9()\"«» -]{12,120})",
    re.IGNORECASE,
)


def check_act_form_and_subject(result, docs, rows) -> None:
    act_doc = docs.get("act")
    if not act_doc:
        return
    # 3a. «Приложение № N к Договору» в шапке самого акта
    p1_frags = [p for p in act_doc.fragments if p.page == 1]
    if p1_frags:
        first_norm = normalize(p1_frags[0].text)
        if APPENDIX_HEADER_RE.search(first_norm) and "акт" in first_norm:
            result.conflict(
                "act_form_header",
                "В шапке Акта сдачи-приёмки ошибочно сохранена пометка формы «Приложение № … к Договору».",
                [p1_frags[0].id],
                "Удалить шапку формы приложения из оформленного Акта сдачи-приёмки.",
            )

    # 3b. «Оказание услуги» vs «Оказание услуг» по сравнению с предметом/калькуляцией договора
    contract = docs.get("contract")
    if not contract:
        return
    contract_phrases: list[tuple[str, set[str], str]] = []
    for part in contract.fragments:
        txt = normalize(part.text)
        for m in SERVICE_PHRASE_RE.finditer(txt):
            noun = m.group(1).lower()
            tail_words = {
                w for w in re.findall(r"[а-яёa-z]{4,}", m.group(2)) if w not in {"договору", "договора"}
            }
            if len(tail_words) >= 3:
                contract_phrases.append((noun, tail_words, part.id))

    if not contract_phrases:
        return

    for part in act_doc.fragments:
        if part.page != 1:
            continue
        txt = normalize(part.text)
        if "предусмотрено" not in txt and "всего" not in txt and "итого" not in txt:
            continue
        for m in SERVICE_PHRASE_RE.finditer(txt):
            act_noun = m.group(1).lower()
            act_words = {
                w for w in re.findall(r"[а-яёa-z]{4,}", m.group(2)) if w not in {"марте", "апреле", "ноябре", "года"}
            }
            if len(act_words) < 3:
                continue
            for c_noun, c_words, c_ref in contract_phrases:
                overlap = len(act_words & c_words)
                if overlap >= 3 and c_noun != act_noun:
                    if {c_noun, act_noun} == {"услуг", "услуги"}:
                        result.conflict(
                            "act_service_name",
                            f"Наименование услуги в Акте («оказание {act_noun} …») расходится с формулировкой "
                            f"договора («оказание {c_noun} …»).",
                            [c_ref, part.id],
                            "Привести наименование услуги в таблице Акта в точное соответствие с предметом договора.",
                        )
                        return


# ---------------------------------------------------------------------------
# 4. Титульные листы и наличие фотоматериалов по Регламенту МЭЦ
# ---------------------------------------------------------------------------
def check_regulation_form_and_visuals(result, docs) -> None:
    has_reg, reg_ref = _doc_has_regulation(docs)
    if not has_reg or not reg_ref:
        return

    # 4a. Титульный лист Содержательного отчёта (п. 4.2 Регламента)
    report = docs.get("report")
    if report:
        p1_txt, p1_refs = _page_text(report, 1, native_only=True)
        if p1_txt and len(p1_txt) >= 30:
            missing = []
            if "согласовано" not in p1_txt:
                missing.append("«СОГЛАСОВАНО» (Заказчик)")
            if "утверждаю" not in p1_txt:
                missing.append("«УТВЕРЖДАЮ» (Исполнитель)")
            if missing:
                result.conflict(
                    "report_title_form",
                    f"Титульный лист Содержательного отчёта не соответствует форме Регламента (п. 4.2): "
                    f"отсутствуют обязательные реквизиты {', '.join(missing)}.",
                    [reg_ref, p1_refs[0]],
                    "Оформить титульный лист Содержательного отчёта по утверждённой форме Регламента.",
                )

    # 4b. Титульный лист Финансового отчёта (п. 5.2 Регламента)
    fin = docs.get("financial")
    if fin:
        p1_txt, p1_refs = _page_text(fin, 1, native_only=True)
        if p1_txt and len(p1_txt) >= 30 and "утверждаю" not in p1_txt:
            result.conflict(
                "financial_title_form",
                "Титульный лист Финансового отчёта не соответствует форме Регламента (п. 5.2): "
                "отсутствует гриф «УТВЕРЖДАЮ» Исполнителя.",
                [reg_ref, p1_refs[0]],
                "Оформить титульный лист Финансового отчёта по утверждённой форме Регламента.",
            )

    # 4c. Полное отсутствие фотоматериалов/скриншотов в Содержательном отчёте (п. 4.4, 4.7 Регламента)
    if report and not report.raster_pages:
        contract = docs["contract"]
        if any("фотоматериал" in normalize(p.text) for p in contract.fragments):
            rep_ref = report.fragments[0].id
            result.conflict(
                "report_visual_evidence",
                "В Содержательном отчёте полностью отсутствуют встроенные фотоматериалы и скриншоты, "
                "подтверждающие оказание услуг (нарушение п. 4.4 и 4.7 Регламента).",
                [reg_ref, rep_ref],
                "Дополнить Содержательный отчёт подтверждающими фотоматериалами/скриншотами по пунктам ТЗ.",
            )


# ---------------------------------------------------------------------------
# 5. Содержание отчёта vs ТЗ (п. 4.3.1 Регламента) и не подтверждённые услуги из финотчёта
# ---------------------------------------------------------------------------
TZ_SUBSECTION_RE = re.compile(r"^(\d+\.\d+)\.?\s+([А-ЯЁA-Zа-яёa-z][^\n]{8,140})$")
TOC_LINE_RE = re.compile(r"^(\d+(?:\.\d+)?)\.?\s+([А-ЯЁA-Zа-яёa-z][^\n]{4,140}?)\s*(?:стр\.?\s*)?\d+(?:-\d+)?$")


def _extract_tz_subsections(contract) -> list[tuple[str, str, str]]:
    in_tz = False
    found: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for part in contract.fragments:
        txt = normalize(part.text)
        if "приложение № 1" in txt or "техническое задание" in txt:
            in_tz = True
        if in_tz and ("приложение № 2" in txt or "калькуляция" in txt) and len(found) > 0:
            break
        if not in_tz:
            continue
        for raw_line in part.text.splitlines():
            line = normalize(raw_line.replace("\u200b", ""))
            if m := TZ_SUBSECTION_RE.match(line):
                num, title = m.group(1), m.group(2).strip()
                if num not in seen:
                    seen.add(num)
                    found.append((num, title, part.id))
    return found


def check_report_toc_vs_tz(result, docs) -> None:
    has_reg, reg_ref = _doc_has_regulation(docs)
    report = docs.get("report")
    contract = docs.get("contract")
    if not has_reg or not report or not contract:
        return

    # Ищем страницу «Содержание» (нативную) на стр. 2-3
    toc_page = None
    toc_items: list[tuple[str, str, str]] = []
    for pg in (2, 3):
        p_txt, p_refs = _page_text(report, pg, native_only=True)
        if "содержание" not in p_txt:
            continue
        for part in report.fragments:
            if part.page != pg or part.ocr:
                continue
            for raw_line in part.text.splitlines():
                line = normalize(raw_line.replace("\u200b", ""))
                if m := TOC_LINE_RE.match(line):
                    toc_items.append((m.group(1), m.group(2).strip(), part.id))
        if len(toc_items) >= 3:
            toc_page = pg
            break

    if not toc_page or len(toc_items) < 3:
        return

    # Если все пункты TOC уже вида X.Y (или совпадают с пунктами калькуляции), не трогаем
    tz_items = _extract_tz_subsections(contract)
    # Ищем доминирующую группу подпунктов ТЗ (например, 4.1..4.6)
    groups: dict[str, list[tuple[str, str, str]]] = {}
    for num, title, ref in tz_items:
        major = num.split(".")[0]
        groups.setdefault(major, []).append((num, title, ref))

    # Проверяем, совпадают ли пункты TOC с пунктами Калькуляции (как в Договоре 3: 1..5)
    calc_items = _extract_contract_calc_items(contract)
    if calc_items:
        calc_words = {
            w for _, title, _, _, _ in calc_items for w in re.findall(r"[а-яё]{4,}", title)
        }
        toc_words = {
            w for _, title, _ in toc_items for w in re.findall(r"[а-яё]{4,}", title)
        }
        if calc_words and len(toc_words & calc_words) / max(1, len(calc_words)) >= 0.4:
            return

    # Если пункты TOC пересекаются с любой группой подпунктов ТЗ (например 4.1..4.6), порядок соблюдён
    toc_nums = {num for num, _, _ in toc_items}
    if any(len(toc_nums & {num for num, _, _ in g}) >= 2 for g in groups.values()):
        return

    # Ищем в ТЗ раздел с >= 4 подпунктами (например 4.1..4.6), отсутствующий в TOC
    best_group = max(groups.values(), key=len) if groups else []
    if len(best_group) < 4:
        return
    tz_nums = {num for num, _, _ in best_group}
    if tz_nums & toc_nums:
        return
    tz_words = {
        w
        for _, title, _ in best_group
        for w in re.findall(r"[а-яё]{5,}", title)
        if w not in {"услуг", "системы", "работ", "исполнитель", "заказчика"}
    }
    toc_words = {
        w
        for _, title, _ in toc_items
        for w in re.findall(r"[а-яё]{5,}", title)
        if w not in {"услуг", "системы", "работ", "аудит", "контура"}
    }
    overlap = len(tz_words & toc_words) / max(1, len(tz_words))
    if overlap < 0.2:
        refs = list(dict.fromkeys([reg_ref, best_group[0][2], toc_items[0][2]]))
        result.conflict(
            "report_toc_tz",
            f"Содержание Содержательного отчёта (стр. {toc_page}) не соответствует нумерации и "
            f"последовательности пунктов Технического задания ({best_group[0][0]}–{best_group[-1][0]}), "
            f"что нарушает п. 4.3.1 Регламента.",
            refs,
            "Привести структуру и нумерацию разделов Содержательного отчёта в соответствие с Техническим заданием.",
        )


def check_claimed_services_in_report(result, docs) -> None:
    """Проверяет, что услуги, заявленные в финансовой таблице, упомянуты в Содержательном отчёте."""
    fin = docs.get("financial")
    report = docs.get("report")
    contract = docs.get("contract")
    if not fin or not report or not contract:
        return

    report_text = " ".join(normalize(p.text) for p in report.fragments)
    contract_text = " ".join(normalize(p.text) for p in contract.fragments)
    # Извлекаем позиции услуг из Калькуляции договора и проверяем, какие из них заявлены в финтаблице, но отсутствуют в отчёте
    calc_items = _extract_contract_calc_items(contract)
    fin_table_parts = [p for p in fin.fragments if p.page in (2, 3) and not p.ocr]
    if not fin_table_parts or not calc_items:
        return
    fin_table_text = " ".join(normalize(p.text) for p in fin_table_parts)

    missing_services: list[tuple[str, str]] = []
    seen_names: set[str] = set()
    stop_words = {
        "услуга",
        "услуги",
        "услуг",
        "месяц",
        "оказание",
        "работ",
        "работы",
        "блоков",
        "основе",
        "первого",
        "разработка",
        "подготовка",
        "проведение",
        "обеспечение",
        "организация",
        "участия",
        "ежемесячная",
        "оплата",
    }

    for _, title, _, _, c_ref in calc_items:
        words = [w for w in re.findall(r"[а-яё]{4,}", title) if w not in stop_words]
        if len(words) < 2:
            continue
        stems = [w[: min(len(w), 6)] for w in words[:2]]
        key = " ".join(stems)
        if key in seen_names:
            continue
        # Проверяем, заявлена ли эта услуга в финансовой таблице
        fin_ref = None
        for p in fin_table_parts:
            pt = normalize(p.text)
            if all(st in pt for st in stems):
                fin_ref = p.id
                break
        if not fin_ref:
            continue
        seen_names.add(key)
        # Если в Содержательном отчёте отсутствуют ключевые слова этой заявленной услуги -> конфликт
        if not all(st in report_text for st in stems):
            missing_services.append((title.strip(), fin_ref))

    if missing_services:
        names = "; ".join(f"«{lbl}»" for lbl, _ in missing_services[:4])
        refs = list(dict.fromkeys([ref for _, ref in missing_services] + [report.fragments[0].id]))
        result.conflict(
            "report_missing_tz_service",
            f"В финансовом отчёте заявлены услуги ({names}), подтверждение выполнения которых "
            f"отсутствует в Содержательном отчёте.",
            refs,
            "Проверить соответствие состава услуг финансового отчёта выполненным пунктам ТЗ в Содержательном отчёте.",
        )


# ---------------------------------------------------------------------------
# 6. Дата бухгалтерской справки (таблица финотчёта vs приложенная справка)
# ---------------------------------------------------------------------------
ACC_NOTE_REF_RE = re.compile(
    rf"(?:бухгалтерск\w+|бух\.?)\s*справк\w*\s+от\s+({ANY_DATE})",
    re.IGNORECASE,
)


def check_accounting_note_date(result, docs) -> None:
    fin = docs.get("financial")
    if not fin:
        return
    # Ссылки в таблице (стр. 2-3)
    cited: list[tuple[date, str]] = []
    for part in fin.fragments:
        if part.page not in (2, 3):
            continue
        txt = normalize(part.text)
        for m in ACC_NOTE_REF_RE.finditer(txt):
            d = _parse_any_date(m.group(1))
            if d:
                cited.append((d, part.id))
    if not cited:
        return

    # Приложенные бухгалтерские справки (стр. >= 3)
    attached_dates: list[tuple[date, str]] = []
    by_page: dict[int, list] = {}
    for part in fin.fragments:
        if part.page and part.page >= 3:
            by_page.setdefault(part.page, []).append(part)

    for pg, parts in sorted(by_page.items()):
        joined = "\n".join(normalize(p.text) for p in parts)
        if "бухгалтерская справка" not in joined:
            continue
        # Ищем дату в первых строках этой страницы
        for p in parts[:5]:
            t = normalize(p.text)
            if m := re.search(rf"дата\s*:?\s*({ANY_DATE})", t):
                d = _parse_any_date(m.group(1))
                if d:
                    attached_dates.append((d, p.id))
                    break
            if m := WORD_DATE_RE.search(t):
                d = _parse_any_date(m.group(0))
                if d:
                    attached_dates.append((d, p.id))
                    break

    if not attached_dates:
        return
    att_set = {d for d, _ in attached_dates}
    for c_date, c_ref in cited:
        if c_date not in att_set:
            att_d, att_ref = attached_dates[0]
            result.conflict(
                "accounting_note_date",
                f"В финансовой таблице указана бухгалтерская справка от {c_date:%d.%m.%Y}, "
                f"тогда как приложенная бухгалтерская справка датирована {att_d:%d.%m.%Y}.",
                [c_ref, att_ref],
                "Сверить дату бухгалтерской справки в финансовой таблице и в приложении.",
            )
            return


# ---------------------------------------------------------------------------
# 7. Прибыль в расчёте стоимости, не предусмотренная договором
# ---------------------------------------------------------------------------
def check_uncontracted_profit(result, docs) -> None:
    fin = docs.get("financial")
    contract = docs.get("contract")
    if not fin or not contract:
        return
    contract_has_profit = any(
        "прибыл" in normalize(p.text) and "калькуляц" in normalize(p.text)
        for p in contract.fragments
    )
    if contract_has_profit:
        return
    for part in fin.fragments:
        if not part.page or part.page < 3:
            continue
        txt = normalize(part.text)
        if "фот" not in txt and "расчет стоимости" not in txt and "начислено" not in txt:
            continue
        for raw_line in part.text.splitlines():
            ln = normalize(raw_line)
            if re.search(r"\bприбыл[ьи]\b", ln):
                vals = _money_values(ln)
                if any(v > 0 for v in vals):
                    result.conflict(
                        "uncontracted_profit",
                        f"В таблице расчёта стоимости (стр. {part.page}) включена статья «Прибыль» "
                        f"({vals[-1]:,.2f} руб.), не предусмотренная условиями договора.".replace(",", " "),
                        [part.id],
                        "Исключить прибыль из расчёта фактических затрат или подтвердить её условиями договора.",
                    )
                    return


# ---------------------------------------------------------------------------
# 8. Сумма строк по штатным сотрудникам (финтаблица) vs таблица расчёта стоимости (с НДС)
# ---------------------------------------------------------------------------
def check_payroll_calc_total(result, docs) -> None:
    fin = docs.get("financial")
    if not fin:
        return
    # Ищем таблицу расчёта стоимости (стр. >= 4) с «фот сотрудников» и «итого стоимость (с ндс)»
    calc_total: Decimal | None = None
    calc_ref: str | None = None
    for part in fin.fragments:
        if not part.page or part.page < 4:
            continue
        txt = normalize(part.text)
        if "фот сотрудников" not in txt:
            continue
        for raw_line in part.text.splitlines():
            ln = normalize(raw_line)
            if "итого стоимость" in ln and "с ндс" in ln:
                vals = _money_values(ln)
                if vals:
                    calc_total = vals[-1]
                    calc_ref = part.id
                    break
        if calc_total is not None:
            break

    if calc_total is None or not calc_ref:
        return

    # Суммируем строки финансовой таблицы (стр. 2-3), относящиеся к штатным сотрудникам / бух. справке
    row_sums: list[tuple[Decimal, str]] = []
    for part in fin.fragments:
        if part.page not in (2, 3) or part.ocr:
            continue
        txt = normalize(part.text)
        if "итого" in txt and "бух." not in txt:
            continue
        if "бух." not in txt and "штатные сотрудники" not in txt:
            continue
        # В одном фрагменте может быть несколько строк таблицы — разбиваем по упоминаниям "бух. справка"
        chunks = re.split(r"(?=бух\.?\s*справк)", txt)
        for ch in chunks:
            if "бух." not in ch:
                continue
            # Убираем итог таблицы и даты DD.MM.YY(YY), чтобы они не попали в денежные суммы строки
            ch_clean = re.split(r"\bитого\b", ch)[0]
            ch_nodate = re.sub(r"\b\d{2}\.\d{2}\.\d{2,4}\b", " ", ch_clean)
            # Берём денежные суммы с копейками (формат NNN,NN) в этой строке: обычно [калькуляция, факт]
            exact_money = [
                _parse_money(m.group(0))
                for m in re.finditer(r"(?<!\d)(?:\d{1,3}(?:[ \u00a0]\d{3})+|\d{4,}),\d{2}(?!\d)", ch_nodate)
            ]
            exact_money = [v for v in exact_money if v is not None]
            if len(exact_money) >= 2:
                # Фактические затраты — вторая (последняя) сумма в строке
                row_sums.append((exact_money[-1], part.id))

    if len(row_sums) < 2:
        return
    total_rows = sum(v for v, _ in row_sums)
    if abs(total_rows - calc_total) >= Decimal("1.00"):
        refs = list(dict.fromkeys([*(r for _, r in row_sums), calc_ref]))
        result.conflict(
            "payroll_calc_total",
            f"Сумма фактических затрат по строкам штатных сотрудников в финансовой таблице "
            f"({total_rows:,.2f} руб.) не соответствует итогу таблицы расчёта стоимости с НДС "
            f"({calc_total:,.2f} руб.).".replace(",", " "),
            refs,
            "Сверить итоговую сумму затрат по штатным сотрудникам в финансовой таблице и в расчёте к бухгалтерской справке.",
        )


# ---------------------------------------------------------------------------
# 9. Платёжные поручения: ранняя финальная зарплата, отсутствующий счёт, чужой период подписки
# ---------------------------------------------------------------------------
PAY_INV_REF_RE = re.compile(
    r"(?:по\s+)?(?:сч\.?|счет[ау]?)\s*№?\s*([0-9a-zа-я/-]{2,20})",
    re.IGNORECASE,
)
ATTACHED_INV_RE = re.compile(
    r"счет\s+на\s+оплату\s*№?\s*([0-9a-zа-я/-]{2,20})",
    re.IGNORECASE,
)
PAY_PERIOD_RE = re.compile(
    rf"\bза\s+({MONTH_WORD})(?:\s*[-–—]\s*({MONTH_WORD}))?(?:\s+(\d{{4}})\s*г?\.?)?\b",
    re.IGNORECASE,
)


def _page_covered_months(text: str) -> set[int]:
    months: set[int] = set()
    for m in re.finditer(rf"\b({MONTH_WORD})\b", text):
        months.add(MONTH_MAP[m.group(1)])
    return months


def check_payments_and_invoices(result, docs, periods) -> None:
    fin = docs.get("financial")
    rep = _reporting_period(periods)
    if not fin or not rep:
        return
    start, end, period_refs = rep
    rep_months = _period_months(start, end)
    rep_month_nums = {m for _, m in rep_months}

    by_page: dict[int, list] = {}
    for part in fin.fragments:
        if part.page and part.page >= 3:
            by_page.setdefault(part.page, []).append(part)

    # 9a. Собираем все приложенные счета на оплату (№ -> (page, ref, covered_months))
    attached_invoices: dict[str, tuple[int, str, set[int]]] = {}
    for pg, parts in sorted(by_page.items()):
        joined = "\n".join(normalize(p.text) for p in parts)
        if m := ATTACHED_INV_RE.search(joined):
            inv_num = re.sub(r"[^0-9a-zа-я]", "", m.group(1).lower())
            if inv_num:
                attached_invoices[inv_num] = (pg, parts[0].id, _page_covered_months(joined))

    # 9b. Проверяем каждое приложенное платёжное поручение
    cited_invoices_in_payments: set[str] = set()
    has_any_invoice_payment = False

    for pg, parts in sorted(by_page.items()):
        joined = "\n".join(normalize(p.text) for p in parts)
        if "платежное поручение" not in joined:
            continue

        # Ищем дату платёжки (первая дата на странице)
        pay_date: date | None = None
        for p in parts[:3]:
            if d := _parse_any_date(p.text):
                pay_date = d
                break

        # Ищем фрагмент назначения платежа
        purpose_part = None
        for idx, p in enumerate(parts):
            t = normalize(p.text)
            if any(
                k in t
                for k in (
                    "заработная плата",
                    "оплата по сч",
                    "оплата по счет",
                    "подписк",
                    "единый налоговый",
                )
            ):
                purpose_part = p
                break
        if not purpose_part:
            continue
        purpose_txt = normalize(purpose_part.text)

        # (i) Финальная «Заработная плата» (НЕ аванс) в первой половине отчётного месяца (day <= 15)
        if (
            "заработная плата" in purpose_txt
            and "аванс" not in purpose_txt
            and pay_date is not None
            and start <= pay_date <= start + timedelta(days=14)
        ):
            refs = list(dict.fromkeys([*period_refs, purpose_part.id]))
            result.conflict(
                "salary_payment_early",
                f"Платёжное поручение по заработной плате (стр. {pg}) исполнено {pay_date:%d.%m.%Y} "
                f"(в первой половине отчётного месяца {start:%d.%m.%Y}–{end:%d.%m.%Y}), что соответствует "
                f"выплате за предыдущий месяц, а не за отчётный период.",
                refs,
                "Приложить платёжное поручение по выплате заработной платы за отчётный месяц.",
            )

        # (ii) Ссылка на счёт в назначении платежа: «Оплата по сч.№9999 ...»
        inv_match = PAY_INV_REF_RE.search(purpose_txt)
        cited_inv_norm = None
        if inv_match:
            has_any_invoice_payment = True
            cited_inv_norm = re.sub(r"[^0-9a-zа-я]", "", inv_match.group(1).lower())
            if cited_inv_norm:
                cited_invoices_in_payments.add(cited_inv_norm)
                if attached_invoices and cited_inv_norm not in attached_invoices:
                    result.conflict(
                        "payment_missing_invoice",
                        f"В назначении платёжного поручения (стр. {pg}) указан счёт № {inv_match.group(1)}, "
                        f"который отсутствует среди приложенных документов финансового отчёта.",
                        [purpose_part.id],
                        "Приложить счёт, указанный в платёжном поручении, либо проверить корректность платёжного поручения.",
                    )

        # (iii) Явный период в назначении платежа (например «за октябрь 2025г.», «за сентябрь-октябрь 2025г.»)
        # Если приложенный счёт с таким номером покрывает отчётный месяц (как сч. 9999 в принятом комплекте), не ругаемся!
        covered_by_attached = (
            cited_inv_norm is not None
            and cited_inv_norm in attached_invoices
            and bool(attached_invoices[cited_inv_norm][2] & rep_month_nums)
        )
        if not covered_by_attached:
            for pm in PAY_PERIOD_RE.finditer(purpose_txt):
                m1 = MONTH_MAP.get(pm.group(1))
                m2 = MONTH_MAP.get(pm.group(2)) if pm.group(2) else m1
                if not m1:
                    continue
                found_months = {m1} | ({m2} if m2 else set())
                if found_months.isdisjoint(rep_month_nums):
                    refs = list(dict.fromkeys([*period_refs, purpose_part.id]))
                    m_label = (
                        f"{MONTH_NOM[m1 - 1]}–{MONTH_NOM[m2 - 1]}"
                        if m2 and m2 != m1
                        else MONTH_NOM[m1 - 1]
                    )
                    result.conflict(
                        "payment_purpose_period",
                        f"В назначении платёжного поручения (стр. {pg}) указан период «{m_label}», "
                        f"который не входит в отчётный период ({start:%d.%m.%Y}–{end:%d.%m.%Y}).",
                        refs,
                        "Проверить соответствие платёжного поручения отчётному периоду.",
                    )
                    break

    # 9c. Обратная проверка: приложенный счёт на оплату не подтверждён ни одним платёжным поручением
    if attached_invoices and has_any_invoice_payment:
        for inv_num, (pg, ref, _) in attached_invoices.items():
            if inv_num not in cited_invoices_in_payments:
                result.conflict(
                    "invoice_missing_payment",
                    f"К приложенному счёту на оплату № {inv_num} (стр. {pg}) отсутствует "
                    f"подтверждающее платёжное поручение с ссылкой на этот счёт.",
                    [ref],
                    "Приложить платёжное поручение об оплате указанного счёта.",
                )


# ---------------------------------------------------------------------------
# 10. Пояснительное письмо: расхождение суммы с финансовой таблицей / первичкой
# ---------------------------------------------------------------------------
EXPL_AMOUNT_RE = re.compile(
    r"(?:фактически\s+затрачено[^0-9]{0,40}|составила\s+)(\d{1,3}(?:[ \u00a0]\d{3})*(?:[.,]\d{2})?)",
    re.IGNORECASE,
)


def check_explanatory_note_amount(result, docs) -> None:
    fin = docs.get("financial")
    if not fin:
        return
    by_page: dict[int, list] = {}
    for part in fin.fragments:
        if part.page and part.page >= 3:
            by_page.setdefault(part.page, []).append(part)

    for pg, parts in sorted(by_page.items()):
        joined = "\n".join(normalize(p.text) for p in parts)
        if "пояснительн" not in joined:
            continue
        note_amount: Decimal | None = None
        note_ref: str | None = None
        for p in parts:
            t = normalize(p.text)
            if m := EXPL_AMOUNT_RE.search(t):
                val = _parse_money(m.group(1))
                if val and val >= Decimal("1000.00"):
                    note_amount = val
                    note_ref = p.id
                    break
        if note_amount is None or not note_ref:
            continue

        # Ищем сумму в финансовой таблице (стр. 2-3) и в актах/счетах-фактурах субподрядчика (стр. >= 4)
        table_amounts: list[tuple[Decimal, str]] = []
        for part in fin.fragments:
            if part.page in (2, 3) and not part.ocr:
                for m in re.finditer(r"(?<!\d)\d{1,3}(?:[ \u00a0]\d{3})*[.,]\d{2}(?!\d)", normalize(part.text)):
                    v = _parse_money(m.group(0))
                    if v and v >= Decimal("1000.00"):
                        table_amounts.append((v, part.id))

        if any(abs(v - note_amount) < Decimal("0.01") for v, _ in table_amounts):
            continue

        # Ищем ближайшую сумму в приложенном акте/счёте-фактуре (например 180 000 vs 176 716,94)
        best_ref = None
        best_val = None
        for p2, parts2 in sorted(by_page.items()):
            if p2 == pg:
                continue
            j2 = "\n".join(normalize(p.text) for p in parts2)
            if "всего к оплате" not in j2:
                continue
            if "акт сдачи-приемки" not in j2 and "счет-фактура" not in j2:
                continue
            for p in parts2:
                t = normalize(p.text)
                if "всего к оплате" in t:
                    vals = _money_values(t)
                    if vals:
                        v = vals[-1]
                        if abs(v - note_amount) <= max(v, note_amount) * Decimal("0.2"):
                            best_val = v
                            best_ref = p.id
                            break
            if best_val is not None:
                break

        if best_val is not None and best_ref and best_val != note_amount:
            result.conflict(
                "explanatory_note_amount",
                f"Сумма фактических затрат в пояснительном письме (стр. {pg}: {note_amount:,.2f} руб.) "
                f"не совпадает с суммой по подтверждающему документу ({best_val:,.2f} руб.) и не "
                f"встречается в финансовой таблице.".replace(",", " "),
                [note_ref, best_ref],
                "Сверить сумму в пояснительном письме с финансовой таблицей и первичными документами.",
            )
            return


# ---------------------------------------------------------------------------
# 11. Калькуляция vs УПД и Финансовая таблица (структура, валюта, ссылки на страницы)
# ---------------------------------------------------------------------------
CALC_ITEM_RE = re.compile(
    r"(?<!\d)(\d{1,2})\s+(.+?)\s+(кв\.?\s*м\.?|м2|услуга|шт\.?|месяц|чел\.?/?час)\s+(\d+(?:[.,]\d+)?)",
    re.IGNORECASE,
)


def _extract_contract_calc_items(contract) -> list[tuple[str, str, str, str, str]]:
    in_calc = False
    items: list[tuple[str, str, str, str, str]] = []
    for part in contract.fragments:
        txt = normalize(part.text)
        if "приложение № 2" in txt or "калькуляция" in txt:
            in_calc = True
        if in_calc and ("приложение № 3" in txt or "регламент" in txt) and items:
            break
        if not in_calc:
            continue
        # Склеиваем многострочные ячейки калькуляции внутри фрагмента
        flat = " ".join(txt.splitlines())
        for m in re.finditer(
            r"\b(\d{1,2}(?:\.\d+)*)\.?\s+([а-яёa-z0-9()«»\" -]{6,90}?)\s+(кв\.?\s*м\.?|м2|услуга|шт\.?|месяц|мес\.)\s+(\d{1,5})\s+\d",
            flat,
        ):
            items.append((m.group(1), m.group(2).strip(), m.group(3), m.group(4), part.id))
    return items


def check_upd_and_financial_vs_calculation(result, docs) -> None:
    contract = docs.get("contract")
    if not contract:
        return
    calc_items = _extract_contract_calc_items(contract)

    # 11a. УПД: 1 агрегированная строка («Комплекс услуг» / «усл. ед») вместо детализации Калькуляции
    upd = docs.get("upd")
    if upd and len(calc_items) >= 3:
        upd_text = " ".join(normalize(p.text) for p in upd.fragments)
        # Считаем, сколько уникальных наименований из Калькуляции есть в УПД
        matched_calc = 0
        for _, title, _, _, _ in calc_items:
            stems = [w[: min(len(w), 6)] for w in re.findall(r"[а-яё]{4,}", title)[:2]]
            if stems and all(st in upd_text for st in stems):
                matched_calc += 1
        if matched_calc == 0 and ("комплекс услуг" in upd_text or "усл. ед" in upd_text):
            upd_ref = next(
                (p.id for p in upd.fragments if "комплекс услуг" in normalize(p.text) or "усл. ед" in normalize(p.text)),
                upd.fragments[0].id,
            )
            result.conflict(
                "upd_calculation_items",
                f"В УПД услуги указаны одной обобщённой позицией («Комплекс услуг» / «усл. ед.») "
                f"вместо {len(calc_items)} позиций Калькуляции договора (наименования, единицы измерения и объёмы не совпадают).",
                [calc_items[0][4], upd_ref],
                "Детализировать строки УПД в точном соответствии с Калькуляцией (Приложение № 2 к договору).",
            )

    # 11b. Финансовая таблица: агрегация пунктов Калькуляции (например «3.1-3.5» / «Мероприятие») и валюта вместо рублей
    fin = docs.get("financial")
    if not fin:
        return
    fin_table_parts = [p for p in fin.fragments if p.page in (2, 3) and not p.ocr]
    for part in fin_table_parts:
        txt = normalize(part.text)
        if "фактические затраты" not in txt and "реквизиты первичных" not in txt:
            continue

        # Проверка агрегации строк относительно Калькуляции (п. 5.3.2 Регламента)
        if len(calc_items) >= 3:
            matched_calc = 0
            for _, title, _, _, _ in calc_items:
                stems = [w[: min(len(w), 6)] for w in re.findall(r"[а-яё]{4,}", title)[:2]]
                if stems and all(st in txt for st in stems):
                    matched_calc += 1
            if matched_calc == 0 and (
                re.search(r"\b\d+\.\d+\s*[-–]\s*\d+\.\d+\b", txt) or "мероприятие" in txt
            ):
                result.conflict(
                    "financial_calc_structure",
                    f"Финансовая таблица (стр. {part.page}) объединяет услуги в одну обобщённую строку "
                    f"и не соответствует нумерации, единицам измерения и составу {len(calc_items)} пунктов "
                    f"Калькуляции договора (нарушение п. 5.3.2 Регламента).",
                    [calc_items[0][4], part.id],
                    "Привести строки финансовой таблицы в точное соответствие с пунктами и единицами измерения Калькуляции.",
                )

        # Проверка иностранной валюты в финансовой таблице вместо рублей
        if m := FOREIGN_CURR_RE.search(txt):
            curr = (m.group(2) or m.group(3) or "").upper()
            result.conflict(
                "financial_foreign_currency",
                f"В финансовой таблице (стр. {part.page}) фактические затраты указаны в иностранной валюте "
                f"({curr}) вместо пересчёта в рубли.",
                [part.id],
                "Пересчитать фактические затраты в рубли РФ с указанием и приложением курса валюты.",
            )

        # Проверка самоссылки на страницу таблицы в колонке «Стр. отчета» (например «3-18» на стр. 3)
        if part.page and re.search(rf"\b{part.page}\s*[-–]\s*{fin.pages}\b", txt):
            # Убеждаемся, что на этой странице именно таблица, а первичные документы начинаются позже
            if any(p.page == part.page + 1 for p in fin.fragments):
                result.conflict(
                    "attachment_page_ref",
                    f"В финансовой таблице на стр. {part.page} указан диапазон страниц «{part.page}–{fin.pages}», "
                    f"включающий саму страницу таблицы вместо страниц размещения первичных документов.",
                    [part.id],
                    "Исправить номера страниц размещения первичных документов в финансовой таблице.",
                )


# ---------------------------------------------------------------------------
# 12. Проверка колонки «Стр. отчета» на очевидную путаницу (строка ссылается на стр. чужого документа)
# ---------------------------------------------------------------------------
def check_financial_table_page_refs(result, docs) -> None:
    fin = docs.get("financial")
    if not fin:
        return
    # Находим страницы приложенных актов/счетов-фактур/счетов (стр. >= 4)
    doc_pages: dict[str, int] = {}
    for part in fin.fragments:
        if not part.page or part.page < 4:
            continue
        t = normalize(part.text)
        for m in re.finditer(r"(?:акт\s+сдачи-приемки|счет-фактура|счет\s+на\s+оплату)\s*№?\s*(\d{3,10})", t):
            doc_pages.setdefault(m.group(1), part.page)

    if not doc_pages:
        return

    # Проверяем строки финансовой таблицы на стр. 2-3, в которых есть ссылки на найденные номера документов
    for part in fin.fragments:
        if part.page not in (2, 3) or part.ocr:
            continue
        t = normalize(part.text)
        matched_pages = [pg for num, pg in doc_pages.items() if re.search(rf"(?<!\d){re.escape(num)}(?!\d)", t)]
        if not matched_pages:
            continue
        min_actual = min(matched_pages)
        # Ищем число-страницу рядом с суммой фактических затрат (формат: "175000,00  5  MindBox")
        if m := re.search(r"\d+[.,]\d{2}\s+(\d{1,2})\s+[а-яёa-z]", t):
            cited_pg = int(m.group(1))
            if cited_pg < min_actual - 2 and cited_pg >= 3:
                # Убеждаемся, что на cited_pg действительно лежит НЕ документ этой строки (а например бух. справка)
                cited_txt, _ = _page_text(fin, cited_pg)
                if "бухгалтерская справка" in cited_txt and "бух." not in t:
                    result.conflict(
                        "attachment_page_ref",
                        f"В строке финансовой таблицы (стр. {part.page}) указана стр. {cited_pg} размещения "
                        f"первичных документов, однако на стр. {cited_pg} находится бухгалтерская справка, "
                        f"а документы этой строки начинаются со стр. {min_actual}.",
                        [part.id],
                        "Исправить номера страниц размещения первичных документов в финансовой таблице.",
                    )
                    return


# ---------------------------------------------------------------------------
# 13. Отсутствие курса валюты при валютных расходах
# ---------------------------------------------------------------------------
def check_missing_exchange_rate(result, docs) -> None:
    fin = docs.get("financial")
    if not fin:
        return
    foreign_ref: str | None = None
    has_rate = False
    for part in fin.fragments:
        t = normalize(part.text)
        if not foreign_ref and (
            "перевод иностранной валюты" in t or FOREIGN_CURR_RE.search(t)
        ):
            foreign_ref = part.id
        if any(
            k in t
            for k in (
                "официальные курсы валют",
                "курсы иностранных валют",
                "курс цб",
                "курс валют",
                "центральный банк российской федерации установил",
            )
        ):
            has_rate = True

    if foreign_ref and not has_rate:
        result.conflict(
            "missing_exchange_rate",
            "В финансовом отчёте присутствуют расходы в иностранной валюте, но отсутствует "
            "подтверждение курса валюты (справка ЦБ РФ / курс пересчёта в рубли).",
            [foreign_ref],
            "Приложить официальный курс валюты на дату операции и привести расчёт пересчёта в рубли.",
        )


# ---------------------------------------------------------------------------
# 14. Сверка реквизитов счёта-оферты (таблица финотчёта vs приложенный счёт-оферта)
# ---------------------------------------------------------------------------
OFFER_INV_REF_RE = re.compile(
    r"(?:счет(?:а|у|ом|е)?[- ]оферт(?:а|ы|е|у|ой)?\s*№?|с-о\s*№)\s*([0-9a-zа-я/-]{3,30})",
    re.IGNORECASE,
)


def check_offer_invoice_link(result, docs) -> None:
    fin = docs.get("financial")
    if not fin:
        return
    cited: list[tuple[str, str, str]] = []
    for part in fin.fragments:
        if part.page not in (2, 3) or part.ocr:
            continue
        t = normalize(part.text)
        for m in OFFER_INV_REF_RE.finditer(t):
            raw_id = m.group(1)
            norm_id = re.sub(r"[^0-9a-zа-я]", "", raw_id.lower())
            if norm_id and re.search(r"\d", norm_id):
                cited.append((raw_id, norm_id, part.id))
    if not cited:
        return

    attached: list[tuple[str, str, int, str]] = []
    by_page: dict[int, list] = {}
    for part in fin.fragments:
        if part.page and part.page >= 4:
            by_page.setdefault(part.page, []).append(part)
    for pg, parts in sorted(by_page.items()):
        joined = "\n".join(normalize(p.text) for p in parts)
        if "счет-оферта" not in joined:
            continue
        # Пропускаем страницы других документов (акт, счёт-фактура, счёт на оплату), где счёт-оферта лишь упомянут в основании
        if (
            "акт сдачи-приемки" in joined
            or "счет-фактура" in joined
            or "счет на оплату" in joined
        ):
            continue
        for p in parts:
            t = normalize(p.text)
            if m := OFFER_INV_REF_RE.search(t):
                raw_id = m.group(1)
                norm_id = re.sub(r"[^0-9a-zа-я]", "", raw_id.lower())
                if norm_id and re.search(r"\d", norm_id):
                    attached.append((raw_id, norm_id, pg, p.id))
                    break
    if not attached:
        return

    att_norms = {n for _, n, _, _ in attached}
    for raw_c, norm_c, c_ref in cited:
        if norm_c not in att_norms:
            raw_a, _, a_pg, a_ref = attached[0]
            result.conflict(
                "offer_invoice_mismatch",
                f"В финансовой таблице указан счёт-оферта № {raw_c}, но в приложении (стр. {a_pg}) "
                f"приложен счёт-оферта с другим номером № {raw_a}.",
                [c_ref, a_ref],
                "Проверить реквизиты счёта-оферты и приложить документ, указанный в финансовой таблице.",
            )
            return


# ---------------------------------------------------------------------------
# 15. Неверный месяц в формулировке выполненного объёма в отчёте (в т.ч. «в окябре»)
# ---------------------------------------------------------------------------
REPORT_DECL_MONTH_RE = re.compile(
    rf"\bв\s+({MONTH_WORD})\s+(?:осуществлен\w*|проведен\w*|выполнен\w*|оказан\w*)\s+\d+",
    re.IGNORECASE,
)


def check_report_decl_month(result, docs, periods) -> None:
    report = docs.get("report")
    rep = _reporting_period(periods)
    if not report or not rep:
        return
    start, end, period_refs = rep
    rep_month_nums = {m for _, m in _period_months(start, end)}
    for part in report.fragments:
        t = normalize(part.text)
        if m := REPORT_DECL_MONTH_RE.search(t):
            mo = MONTH_MAP.get(m.group(1).lower())
            if mo and mo not in rep_month_nums:
                refs = list(dict.fromkeys([*period_refs, part.id]))
                result.conflict(
                    "report_decl_month",
                    f"В тексте Содержательного отчёта (стр. {part.page}) указан период «{MONTH_NOM[mo - 1]}», "
                    f"который не совпадает с отчётным периодом ({start:%d.%m.%Y}–{end:%d.%m.%Y}).",
                    refs,
                    "Проверить отчётный месяц в тексте Содержательного отчёта.",
                )
                return


def run_archive_compliance(result, docs, rows, periods, totals) -> None:
    """Точка входа предметных проверок комплекта «Договор и отчёты»."""
    check_invoice_issue_date(result, docs, rows, periods)
    check_act_form_and_subject(result, docs, rows)
    check_regulation_form_and_visuals(result, docs)
    check_report_toc_vs_tz(result, docs)
    check_claimed_services_in_report(result, docs)
    check_accounting_note_date(result, docs)
    check_uncontracted_profit(result, docs)
    check_payroll_calc_total(result, docs)
    check_payments_and_invoices(result, docs, periods)
    check_explanatory_note_amount(result, docs)
    check_upd_and_financial_vs_calculation(result, docs)
    check_financial_table_page_refs(result, docs)
    check_missing_exchange_rate(result, docs)
    check_offer_invoice_link(result, docs)
    check_report_decl_month(result, docs, periods)
