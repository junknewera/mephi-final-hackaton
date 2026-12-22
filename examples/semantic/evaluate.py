"""Проверка журналов и сводка после слепых прогонов."""

import argparse
import json
import math
from pathlib import Path

from . import checklist
from .common import (
    CHECKLIST,
    LEGACY,
    OBSERVED,
    PROTOCOL,
    SCOPED,
    code_hash,
    digest,
    is_rule,
    read_inputs,
    read_rows,
)
from .journal import observations
from .metrics import (
    VERDICT,
    classification,
    corrections,
    first_vote,
    measure,
    paired_quality,
)
from .validation import CONFIG, completed_items, configuration, final_items, read_gold

VERSION = "semantic-evaluator-v4"


def percentiles(values):
    ordered = sorted(values)
    return {f"p{p}": ordered[math.ceil(len(ordered) * p / 100) - 1] for p in (50, 95)}


def counter_stats(values):
    known = [n for n in values if n is not None]
    if not known:
        return None
    return {"count": len(known), "total": sum(known), **percentiles(known)}


def counters(records, unavailable, rejections, class_rejections):
    steps, tools, attempts = [], [], []
    for row in records.values():
        execution = row.get("result", {}).get("execution", {})
        steps.append(row.get("steps", execution.get("steps")))
        tools.append(execution.get("tool_calls"))
        attempts.append(row.get("http_attempts") if row["protocol"] != LEGACY else None)
    stats = {
        "steps": steps,
        "tool_calls": tools,
        "http_attempts": attempts,
        "classification_calls": [
            len(row["preliminary_steps"]) if "preliminary_steps" in row else None
            for row in records.values()
        ],
    }
    for prefix, groups in (("", rejections), ("classification_", class_rejections)):
        stats[prefix + "rejections"] = [
            len(g) if g is not None else None for g in groups
        ]
        stats[prefix + "rejected_responses"] = [
            len({e["step"] for e in g}) if g is not None else None for g in groups
        ]
        stats[prefix + "rejected_items"] = [
            sum(e["rejected"] for e in g)
            if g is not None and all(e["rejected"] is not None for e in g)
            else None
            for g in groups
        ]
    for name, values in stats.items():
        absent = values.count(None)
        if absent:
            unavailable[name] = (
                f"Нет надёжных наблюдений в {absent} из {len(values)} записей"
            )
    return {name: counter_stats(values) for name, values in stats.items()}


def verification_votes(record):
    """Первый принятый голос обычного verify по каждому пункту."""
    votes = {}
    trace = record.get("result", {}).get("execution", {}).get("trace", [])
    for event in trace:
        if (
            event["action"] != "verify"
            or "phase" in event
            or event["status"] != "accepted"
        ):
            continue
        vote = record["requests"][event["step"] - 1]["verification_answer"]["status"]
        votes.setdefault(event["sources"][0], vote)
    return votes


def binding_limitations(record, unavailable):
    """Исторические v4 дают наблюдения, но не всегда позволяют их перепроверить."""
    trace = record.get("result", {}).get("execution", {}).get("trace", [])
    for event in trace:
        if event["status"] not in ("accepted", "partial"):
            continue
        action = event["action"]
        if action in ("classify", "compare") and (
            "bindings" not in event
            or action == "classify"
            and "confirm" not in record["requests"][event["step"] - 1]
        ):
            unavailable["source_bindings"] = (
                "Нет независимой привязки части голосов classify или compare. "
                "Первичные метрики отражают только записанные наблюдения."
            )
        if (
            action == "verify"
            and "phase" not in event
            and "proof_evidence" not in event
        ):
            unavailable["proof_evidence"] = (
                "Нет снимка части ссылок до локальных поправок. "
                "Для прямого противоречия требуется совпадение с исходным ответом verify."
            )


def summarize(path, cases, gold):
    hashes = {}
    records = read_rows(path, hashes)
    config = configuration(records, cases)
    qwen = config["mode"] == "qwen"
    cycle = config["agent_protocol"] == "cycle"
    has_initial = qwen and config["protocol"] in SCOPED
    separate = config["protocol"] in OBSERVED and config["verify_per_source"] is True
    verification = []
    reverse = dict.fromkeys(
        (
            "calls",
            "matched",
            "mismatch",
            "none",
            "rejected",
            "failed",
            "unobserved",
            "duplicate_retries",
        ),
        0,
    )
    counts = dict.fromkeys(("complete", "partial", "error", "missing"), 0)
    rows, initial, issues = [], [], []
    unavailable = {}
    rejections, class_rejections, kinds, without_compare = [], [], [], []
    rule_comparisons = 0
    for key, case in cases.items():
        record = records.get(key)
        predictions, proposals, classes, details = {}, {}, {}, {}
        if record:
            proposals, classes, events, preliminary, rounds = observations(
                record, case, details
            )
            if separate and config["protocol"] == PROTOCOL:
                binding_limitations(record, unavailable)
            for entry in rounds:
                reverse["calls"] += 1
                reverse[entry["outcome"]] += 1
                reverse["duplicate_retries"] += int(entry.get("retry", False))
            rejections.append(events)
            class_rejections.append(preliminary)
        if record is None:
            state, reason = "missing", "Комплект отсутствует в журнале"
        elif "error" in record:
            state, reason = "error", record["error"]
        else:
            result = record["result"]
            predictions = final_items(record, case, config["agent_protocol"])
            rule_comparisons += sum(is_rule(item) for item in result["comparisons"])
            if cycle:
                predictions = completed_items(record, case, predictions, details)
            execution = result["execution"]
            state = execution.get("status", "complete")
            reason = execution.get("reason")
        missing = sorted(gold[key].keys() - predictions.keys())
        if missing and qwen:
            details["missing_sources"] = missing
        counts[state] += 1
        if state != "complete" or details:
            issues.append({"id": key, "state": state, "reason": reason, **details})
        requests = record["requests"] if record and has_initial else []
        scoped = cycle and all(
            r["stage"] not in ("native", "unknown") for r in requests
        )
        requested = {
            ref for r in requests if r["stage"] == "compare" for ref in r["sources"]
        }
        votes = verification_votes(record) if separate and record else {}
        for ref, label in gold[key].items():
            rows.append((key, label, predictions.get(ref, {})))
            if separate:
                verification.append((label["status"], votes.get(ref)))
            if has_initial:
                initial.append((key, label, first_vote(proposals.get(ref), cycle)))
                if ref not in proposals:
                    without_compare.append(
                        {
                            "id": key,
                            "source": ref,
                            "requested": ref in requested if scoped else None,
                        }
                    )
                kinds.append(
                    (
                        "context" if label["status"] == "context" else "task",
                        classes.get(ref),
                    )
                )

    if not separate:
        unavailable["verification"] = "Нет отдельного наблюдения фаз сверки v4"
    if not config["reverse_protocol"]:
        unavailable["reverse"] = "Обратная проверка не наблюдается в этой версии"
    elif config["reverse_protocol"] == "review_refs":
        unavailable["reverse_selected_evidence"] = (
            "В промежуточном trace сохранены итоговые ссылки аудитора. "
            "Независимая сверка выбранных моделью ID недоступна."
        )
    if not has_initial:
        for name in ("initial", "corrections", "paired", "without_compare"):
            unavailable[name] = (
                "Нет проверяемых границ запроса и полной истории исходных голосов"
            )
    if not cycle:
        unavailable["assessment"] = "Нет подтверждённого протокола с четырьмя классами"
    if not qwen:
        unavailable["verdict"] = "Правила не возвращают поабзацные решения Qwen"
    classified = has_initial and config["classify_sources"]
    if not classified:
        unavailable["classification"] = "Нет наблюдений предварительной классификации"
    stats = counters(records, unavailable, rejections, class_rejections)
    return {
        "file": str(path),
        "raw_sha256": hashes[path],
        "records_order_sha256": digest(list(records)),
        "in_input_order": list(records) == [key for key in cases if key in records],
        **config,
        "cases": {"expected": len(cases), "recorded": len(records), **counts},
        "rule_comparisons": rule_comparisons,
        "elapsed_s": percentiles([r["elapsed_s"] for r in records.values()]),
        "calls": counter_stats([r["calls"] for r in records.values()]),
        **stats,
        "issues": issues,
        "unavailable": unavailable,
        "verification": classification(verification, VERDICT) if separate else None,
        "reverse": reverse if config["reverse_protocol"] else None,
        **(
            {"checklist": checklist.counts(records.values())}
            if config["protocol"] == CHECKLIST
            else {}
        ),
        "classification": classification(kinds, ("task", "context"))
        if classified
        else None,
        "without_compare": {
            "count": len(without_compare),
            "rate": len(without_compare) / len(rows),
            "sources": without_compare,
        }
        if has_initial
        else None,
        "initial": measure(initial, config["mode"], cycle) if has_initial else None,
        "paired": paired_quality(initial, rows, cycle) if has_initial else None,
        "corrections": corrections(initial, rows, records) if has_initial else None,
        **measure(rows, config["mode"], cycle),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--gold", type=Path, required=True)
    parser.add_argument("--inputs-sha256")
    parser.add_argument("--gold-sha256")
    parser.add_argument("--runs", type=Path, required=True, nargs="+")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        hashes = {}
        cases = read_inputs(args.inputs, hashes)
        gold, bound = read_gold(args.gold, cases, hashes)
        pinned = args.inputs_sha256 is not None or args.gold_sha256 is not None
        if pinned and (
            args.inputs_sha256 != hashes[args.inputs]
            or args.gold_sha256 != hashes[args.gold]
        ):
            raise ValueError(
                "Укажите оба верных SHA-256 исходных файлов входа и эталона"
            )
        runs = [summarize(path, cases, gold) for path in args.runs]
        candidate = any(run["protocol"] == CHECKLIST for run in runs)
        fields = (*CONFIG, "records_order_sha256")
        if candidate:
            fields += ("strategy",)
            for run in runs:
                run.setdefault(
                    "strategy",
                    "reverse"
                    if run["protocol"] == PROTOCOL and run["mode"] == "qwen"
                    else None,
                )
        summary = {
            "evaluator_version": "semantic-evaluator-v5" if candidate else VERSION,
            "evaluator_sha256": code_hash(
                "checklist",
                "common",
                "evaluate",
                "journal",
                "metrics",
                "reverse",
                "telemetry",
                "validation",
            ),
            "inputs_sha256": digest(cases),
            "gold_sha256": digest(gold),
            "inputs_order_sha256": digest(list(cases)),
            "binding": {
                "inputs_raw_sha256": hashes[args.inputs],
                "gold_raw_sha256": hashes[args.gold],
                "raw_pair_verified": pinned,
                "bound_cases": bound,
                "verified": pinned or bound == len(cases),
            },
            "configuration_differences": {
                name: [run[name] for run in runs]
                for name in fields
                if any(run[name] != runs[0][name] for run in runs[1:])
            },
            "runs": runs,
        }
        data = json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False)
        if args.output:
            with args.output.open("x", encoding="utf-8") as file:
                file.write(data + "\n")
        else:
            print(data)
    except (TypeError, ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
