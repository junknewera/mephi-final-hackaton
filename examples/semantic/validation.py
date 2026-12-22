"""Проверки источников, версий и полноты до расчёта метрик."""

import math
import re
from collections import Counter
from typing import TypeGuard

from .common import (
    CHECKLIST,
    LEGACY,
    OBSERVED,
    PREVIOUS,
    PROTOCOL,
    SCOPED,
    SOURCES,
    digest,
    is_rule,
    read_rows,
)
from .metrics import CLASSES, VERDICT

CONFIG = (
    "protocol",
    "agent_protocol",
    "classify_sources",
    "verify_per_source",
    "reverse_protocol",
    "auditor_sha256",
    "runner_sha256",
    "mode",
    "model",
    "endpoint_sha256",
    "timeout",
    "request_timeout",
)


def fragments(case, roles):
    return {
        f"{role}:{n}": text for role in roles for n, text in enumerate(case[role], 1)
    }


def valid_links(links, report) -> TypeGuard[list[str]]:
    return (
        isinstance(links, list)
        and all(isinstance(ref, str) and ref in report for ref in links)
        and len(links) == len(set(links))
    )


def read_gold(path, cases, hashes=None):
    rows = read_rows(path, hashes)
    if rows.keys() != cases.keys():
        raise ValueError(
            f"Не совпадают id входа и эталона: {sorted(rows.keys() ^ cases.keys())}"
        )
    result = {}
    for key, row in rows.items():
        if row.keys() - {"input_sha256"} != {"id", "labels"} or not isinstance(
            row["labels"], list
        ):
            raise ValueError(f"{key}: ожидаются id и список labels")
        if "input_sha256" in row and row["input_sha256"] != digest(cases[key]):
            raise ValueError(f"{key}: SHA-256 в эталоне не соответствует входу")
        expected = fragments(cases[key], SOURCES)
        report = fragments(cases[key], ("report",))
        indexed = {}
        for label in row["labels"]:
            if not isinstance(label, dict) or label.keys() != {
                "source",
                "status",
                "evidence",
            }:
                raise ValueError(f"{key}: некорректный формат метки")
            ref, status, links = label["source"], label["status"], label["evidence"]
            if (
                not isinstance(ref, str)
                or ref not in expected
                or ref in indexed
                or status not in tuple(VERDICT)
                or not valid_links(links, report)
                or (status in ("supported", "contradicted") and not links)
            ):
                raise ValueError(f"{key}: некорректная или повторная метка {ref!r}")
            indexed[ref] = label
        if indexed.keys() != expected.keys():
            raise ValueError(
                f"{key}: нет меток {sorted(expected.keys() - indexed.keys())}"
            )
        result[key] = indexed
    return result, sum("input_sha256" in row for row in rows.values())


def nonnegative(value) -> TypeGuard[int]:
    return type(value) is int and value >= 0


def configuration(records, cases):
    first = next(iter(records.values()))
    config = {name: first.get(name) for name in CONFIG}
    qwen = config["mode"] == "qwen"
    candidate = config["protocol"] == CHECKLIST
    if candidate:
        config["strategy"] = "checklist"
    modern = config["protocol"] != LEGACY
    if config["mode"] not in ("rules", "qwen") or config["protocol"] not in (
        LEGACY,
        PREVIOUS,
        *SCOPED,
    ):
        raise ValueError("Неизвестный режим или версия журнала")
    hashes = ["auditor_sha256"]
    if modern:
        hashes.append("runner_sha256")
        if qwen:
            hashes.append("endpoint_sha256")
        if config["agent_protocol"] not in (
            ("native", "cycle") if qwen else ("rules",)
        ):
            raise ValueError("Некорректный протокол агента")
    for field in hashes:
        if not isinstance(config[field], str) or not re.fullmatch(
            "[0-9a-f]{64}", config[field]
        ):
            raise ValueError(f"Некорректный {field}")
    if qwen:
        if not isinstance(config["model"], str) or not config["model"].strip():
            raise ValueError("Нет имени модели")
        for field in ("timeout", "request_timeout"):
            t = config[field]
            if type(t) not in (int, float) or not math.isfinite(t) or t <= 0:
                raise ValueError(f"Некорректный {field}")
    elif any(
        config[name] is not None
        for name in ("model", "timeout", "request_timeout", "endpoint_sha256")
    ):
        raise ValueError("У правил не должно быть параметров модели")

    # v1 выпускался с обоими агентами. Выбираем схему для всего журнала.
    cycle = has_comparisons = False
    for key, row in records.items():
        single = row.get("verify_per_source")
        reverse = row.get("reverse_protocol")
        if candidate:
            if (
                row.get("strategy") != "checklist"
                or not qwen
                or single is not True
                or "reverse_protocol" not in row
                or reverse is not None
            ):
                raise ValueError(f"{key}: несовместимые настройки checklist")
        elif "strategy" in row and not (
            qwen and config["protocol"] == PROTOCOL and row["strategy"] == "reverse"
        ):
            raise ValueError(f"{key}: стратегия не соответствует версии журнала")
        if config["protocol"] in OBSERVED and qwen:
            if (
                "reverse_protocol" not in row
                or reverse not in (None, "review_refs", "selected")
                or type(single) is not bool
                or (reverse and not single)
            ):
                raise ValueError(f"{key}: несовместимые флаги сверки")
        elif reverse is not None:
            raise ValueError(f"{key}: reverse доступен только в v4 для Qwen")
        if single is not None and (
            type(single) is not bool
            or not qwen
            or (
                single
                and (
                    config["agent_protocol"] != "cycle"
                    or row.get("classify_sources") is not True
                )
            )
        ):
            raise ValueError(f"{key}: некорректный verify_per_source")
        if config["protocol"] in SCOPED or "classify_sources" in row:
            flag = row.get("classify_sources")
            if (
                qwen
                and (
                    type(flag) is not bool
                    or (modern and flag and config["agent_protocol"] != "cycle")
                )
            ) or (not qwen and flag is not None):
                raise ValueError(f"{key}: некорректный classify_sources")
        if any(row.get(k) != v for k, v in config.items()):
            raise ValueError(f"{key}: смешаны версии или настройки")
        if key not in cases or row.get("input_sha256") != digest(cases[key]):
            raise ValueError(f"{key}: неизвестный id или не совпадает SHA-256 входа")
        validate_record(row, qwen, modern)
        if "result" in row:
            result = row["result"]
            if ("checklist" in result["execution"]) != candidate:
                raise ValueError(
                    f"{key}: execution.checklist не соответствует версии журнала"
                )
            cycle |= bool({"trace", "report_coverage"} & result["execution"].keys())
            for item in result["comparisons"]:
                if not is_rule(item):
                    has_comparisons = True
                    cycle |= bool(
                        item.keys() & {"assessment", "source_quote", "evidence_quotes"}
                    )
    if not modern:
        protocol = "native" if has_comparisons else "unknown"
        if cycle:
            protocol = "cycle"
        config["agent_protocol"] = protocol if qwen else "rules"
    elif cycle and config["agent_protocol"] != "cycle":
        raise ValueError("Признаки нового агента в результате другого протокола")
    return config


def validate_record(row, qwen, modern):
    key, calls, elapsed = row["id"], row.get("calls"), row.get("elapsed_s")
    if (
        type(elapsed) not in (int, float)
        or not math.isfinite(elapsed)
        or elapsed < 0
        or not nonnegative(calls)
        or (not qwen and calls)
    ):
        raise ValueError(f"{key}: некорректное время или число вызовов")
    if modern:
        if row["protocol"] == CHECKLIST and (
            calls > 128 or not nonnegative(row.get("steps")) or row["steps"] > 128
        ):
            raise ValueError(f"{key}: превышен лимит шагов checklist")
        attempts = row.get("http_attempts")
        if (
            not nonnegative(attempts)
            or attempts > (2 if row["agent_protocol"] == "cycle" else 1) * calls
            or not nonnegative(row.get("steps"))
            or (qwen and not calls <= row["steps"] <= calls + 1)
        ):
            raise ValueError(f"{key}: некорректное число шагов или попыток HTTP")
    if ("error" in row) == ("result" in row):
        raise ValueError(f"{key}: нужен ровно один из result и error")
    if "error" in row:
        if not isinstance(row["error"], str) or not row["error"].strip():
            raise ValueError(f"{key}: пустая ошибка")
        return
    result = row["result"]
    execution = result.get("execution") if isinstance(result, dict) else None
    if (
        not isinstance(execution, dict)
        or execution.get("source") != row["mode"]
        or execution.get("model") != row.get("model")
        or not isinstance(result.get("comparisons"), list)
        or (qwen and execution.get("status") not in ("partial", "complete"))
        or (not qwen and execution.get("status", "complete") != "complete")
        or ("trace" in execution and not isinstance(execution["trace"], list))
    ):
        raise ValueError(f"{key}: неверный источник или формат результата")
    for name in ("steps", "tool_calls"):
        if (modern or name in execution) and not nonnegative(execution.get(name)):
            raise ValueError(f"{key}: некорректный счётчик {name}")
    if "steps" in row and (
        not nonnegative(row["steps"])
        or row["steps"] != execution.get("steps", row["steps"])
    ):
        raise ValueError(f"{key}: расходится число шагов")
    if qwen and execution.get("steps", calls) < calls:
        raise ValueError(f"{key}: вызовов больше, чем шагов")


def compact(text):
    return " ".join(text.casefold().replace("ё", "е").split())


def valid_decision(item, original, report, cycle):
    links, verdict = item.get("evidence"), item.get("verdict")
    if not valid_links(links, report) or verdict not in CLASSES:
        return False
    if (verdict == "covered" and not links) or (verdict == "context" and links):
        return False
    quotes = [report[r] for r in links]
    quote = item.get("evidence_quote")
    if not cycle:
        scoped = verdict == "manual" and "scope" in item
        if scoped:
            scope = item["scope"]
            if (
                not isinstance(scope, dict)
                or scope.get("document") != "report"
                or not nonnegative(scope.get("fragments"))
                or scope["fragments"] != len(report)
            ):
                return False
        if quote is None:
            return verdict != "covered" and "evidence_quote" not in item
        matches = any if scoped else all
        return (
            bool(links)
            and isinstance(quote, str)
            and bool(quote.strip())
            and matches(compact(quote) in compact(text) for text in quotes)
        )
    status = item.get("assessment")
    return (
        isinstance(status, str)
        and VERDICT.get(status) == verdict
        and (status != "contradicted" or bool(links))
        and item.get("source_quote") == original
        and item.get("evidence_quotes") == quotes
        and quote == (quotes[0] if quotes else "")
    )


def final_items(row, case, protocol):
    result = row["result"]
    key = case["id"]
    expected, report = fragments(case, SOURCES), fragments(case, ("report",))
    indexed = {}
    rule_covered = 0
    for item in result["comparisons"]:
        if is_rule(item):
            rule_covered += item.get("verdict") == "covered"
            continue
        ref = item.get("source")
        if (
            not isinstance(ref, str)
            or ref not in expected
            or ref in indexed
            or not valid_decision(item, expected[ref], report, protocol == "cycle")
        ):
            raise ValueError(f"{key}, {ref}: некорректное решение, повтор или цитата")
        indexed[ref] = item
    coverage = result.get("coverage", {})
    if not isinstance(coverage, dict):
        raise TypeError(f"{key}: некорректное покрытие")
    # Верхний covered приходит из run_rules, независимо от решений Qwen.
    if "covered" in coverage and (
        not nonnegative(coverage["covered"]) or coverage["covered"] != rule_covered
    ):
        raise ValueError(f"{key}: расходится число подтверждений правил")
    if row["mode"] == "rules":
        if indexed:
            raise ValueError(f"{key}: сравнение правил без code")
        return indexed
    complete = result["execution"]["status"] == "complete"
    if (indexed or complete) and (
        row["calls"] == len(row.get("call_errors", [])) or row.get("http_attempts") == 0
    ):
        raise ValueError(f"{key}: решение без вызова модели")
    if complete and len(indexed) != len(expected):
        raise ValueError(f"{key}: полный результат с пропусками")
    if "manual" in coverage:
        findings = result.get("findings")
        if (
            not isinstance(findings, list)
            or not all(isinstance(f, dict) and "type" in f for f in findings)
            or not nonnegative(coverage["manual"])
            or coverage["manual"] != sum(f["type"] == "manual" for f in findings)
        ):
            raise ValueError(f"{key}: расходится число замечаний для ручной проверки")
    if not valid_links(row.get("rule_sources", []), indexed) or any(
        indexed[ref]["verdict"] != "context" for ref in row.get("rule_sources", [])
    ):
        raise ValueError(f"{key}: неверные ссылки на решения правил")
    actual = coverage.get("semantic")
    if not isinstance(actual, dict):
        raise TypeError(f"{key}: нет семантического покрытия")
    counts = Counter(item["verdict"] for item in indexed.values())
    fields = {
        "required": len(expected),
        "processed": len(indexed),
        "manual": counts["manual"],
        "reviewed": len(indexed) - counts["manual"],
    }
    if "covered" in actual:
        fields["covered"] = counts["covered"]
    missing = actual.get("unreviewed")
    if (
        not isinstance(missing, list)
        or sorted(missing) != sorted(expected.keys() - indexed.keys())
        or any(
            not nonnegative(actual.get(k)) or actual[k] != v for k, v in fields.items()
        )
    ):
        raise ValueError(f"{key}: покрытие расходится со списком сравнений")
    return indexed


def completed_items(row, case, indexed, details):
    """Проверка сырых счётчиков уже выполнена. Теперь исключаем незавершённый поиск."""
    execution = row["result"]["execution"]
    report = fragments(case, ("report",))
    sources = fragments(case, SOURCES)
    coverage = execution.get("report_coverage", {})
    if not isinstance(coverage, dict):
        raise TypeError("Некорректное покрытие отчёта")
    for field, unprocessed in (("read", "unread"), ("checked", "unchecked")):
        if field in coverage and (
            not nonnegative(coverage[field]) or coverage[field] > len(report)
        ):
            raise ValueError(f"Некорректное число {field}")
        if field == "read" and unprocessed not in coverage:
            continue
        ids = coverage.get(unprocessed, [])
        if not valid_links(ids, report) or (
            field in coverage and coverage[field] != len(report) - len(ids)
        ):
            raise ValueError(f"Некорректные ссылки {unprocessed}")
    if "indexed" in coverage and (
        not nonnegative(coverage["indexed"]) or coverage["indexed"] != len(report)
    ):
        raise ValueError("Размер отчёта расходится с покрытием")
    unchecked = coverage.get("unchecked", [])
    pending = set()
    explicit = False
    for event in execution.get("trace", []):
        action = event["action"]
        refs = event.get("sources", [])
        if action == "compare":
            pending.difference_update(refs)
            if "provisional" in event:
                explicit = True
                items = event["provisional"]
                if not isinstance(items, list) or not all(
                    isinstance(item, dict) for item in items
                ):
                    raise ValueError("Некорректный список предварительных решений")
                waiting = [item.get("source") for item in items]
                if (
                    not valid_links(waiting, refs)
                    or not valid_links(waiting, sources)
                    or not nonnegative(event.get("remaining_pages", len(waiting)))
                    or event.get("remaining_pages", len(waiting)) != len(waiting)
                    or any(
                        "checked" in item
                        and (
                            not nonnegative(item["checked"])
                            or item["checked"] >= len(report)
                        )
                        for item in items
                    )
                ):
                    raise ValueError("Предварительные решения расходятся с compare")
                pending.update(waiting)
        if action == "read" and event["status"] == "next":
            if not valid_links(refs, sources):
                raise ValueError(
                    "Неизвестный источник при переходе к следующей странице"
                )
            pending.update(refs)
    complete = execution["status"] == "complete"
    if pending and (
        complete
        or ((explicit or row["protocol"] in SCOPED) and pending.intersection(indexed))
    ):
        raise ValueError("Ожидающий продолжения источник объявлен окончательным")
    if (
        unchecked
        and complete
        and any(item["verdict"] != "context" for item in indexed.values())
    ):
        raise ValueError("Неполная проверка отчёта объявлена завершённой")
    if unchecked and not complete:
        details["unchecked"] = unchecked
        if not pending and not explicit:
            # Старые журналы без привязки страниц к источникам не доказывают
            # окончательность ни одного решения о выполнении работы.
            pending.update(
                ref for ref, item in indexed.items() if item["verdict"] != "context"
            )
    if pending:
        details["pending_sources"] = sorted(pending)
    return {ref: item for ref, item in indexed.items() if ref not in pending}
