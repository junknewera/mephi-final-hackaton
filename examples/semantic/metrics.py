"""Метрики по всем эталонным абзацам, включая оставшиеся без ответа."""

from statistics import mean

from .common import OBSERVED

VERDICT = {
    "supported": "covered",
    "contradicted": "manual",
    "insufficient": "manual",
    "context": "context",
}
CLASSES = ("covered", "manual", "context")
INITIAL_STATUS = {
    "covered": "supported",
    "conflict": "contradicted",
    "context": "context",
    "missing": "insufficient",
    "manual": "insufficient",
}


def first_vote(item, cycle):
    if not item:
        return {}
    vote = item["verdict"]
    result = {
        "verdict": vote if vote in CLASSES else "manual",
        "evidence": item["evidence"],
        "invalid_evidence": item.get("invalid_evidence", 0),
    }
    if cycle and vote in INITIAL_STATUS:
        result["assessment"] = INITIAL_STATUS[vote]
    return result


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def scores(tp, fp, fn):
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": ratio(tp, tp + fp),
        "recall": ratio(tp, tp + fn),
        "f1": ratio(2 * tp, 2 * tp + fp + fn),
    }


def classification(pairs, classes):
    matrix = {c: dict.fromkeys([*classes, "unanswered"], 0) for c in classes}
    for expected, actual in pairs:
        matrix[expected][actual or "unanswered"] += 1
    by_class = {}
    for c, row in matrix.items():
        tp = row[c]
        fp = sum(other[c] for label, other in matrix.items() if label != c)
        by_class[c] = scores(tp, fp, sum(row.values()) - tp)
    return {
        "confusion": matrix,
        "by_class": by_class,
        "macro_f1": mean(by_class[c]["f1"] for c in classes if sum(matrix[c].values())),
    }


def evidence_sets(pairs, minimum):
    required = [(gold, refs, bad) for gold, refs, bad in pairs if len(gold) >= minimum]
    complete = sum(gold <= refs for gold, refs, _ in required)
    return {
        "required": len(required),
        "complete": complete,
        "exact": sum(gold == refs and not bad for gold, refs, bad in required),
        "completeness": ratio(complete, len(required)),
    }


def evidence_scores(pairs):
    tp = sum(len(gold & refs) for gold, refs, _ in pairs)
    fp = sum(len(refs - gold) + bad for gold, refs, bad in pairs)
    fn = sum(len(gold - refs) for gold, refs, _ in pairs)
    return {
        **scores(tp, fp, fn),
        **evidence_sets(pairs, 1),
        "multiple": evidence_sets(pairs, 2),
    }


def measure(rows, mode, cycle):
    verdicts, assessments, evidence, mistakes = [], [], [], []
    false_covered = dict.fromkeys(("contradicted", "insufficient", "context"), 0)
    predicted = sum(bool(item) for _, _, item in rows)
    assessed = sum("assessment" in item for _, _, item in rows)
    for key, label, item in rows:
        status = label["status"]
        expected = VERDICT[status]
        actual = item.get("verdict")
        assessment = item.get("assessment")
        verdicts.append((expected, actual))
        assessments.append((status, assessment))
        required, cited = set(label["evidence"]), set(item.get("evidence", []))
        invalid = item.get("invalid_evidence", 0)
        evidence.append((required, cited, invalid))
        if actual == "covered" and status != "supported":
            false_covered[status] += 1
        if (
            actual != expected
            or required != cited
            or invalid
            or (cycle and assessment != status)
        ):
            mistakes.append(
                {
                    "id": key,
                    "source": label["source"],
                    "status": status,
                    "expected_verdict": expected,
                    "verdict": actual,
                    "assessment": assessment,
                    "missing_evidence": sorted(required - cited),
                    "extra_evidence": sorted(cited - required),
                    "invalid_evidence": invalid,
                }
            )

    applicable = mode == "qwen" or predicted > 0
    verdict = classification(verdicts, CLASSES) if applicable else None
    return {
        "coverage": {
            "expected": len(rows),
            "predicted": predicted,
            "assessed": assessed,
            "unanswered": len(rows) - predicted,
        },
        "covered": verdict["by_class"]["covered"] if verdict is not None else None,
        "false_covered": false_covered if applicable else None,
        "verdict": verdict,
        "assessment": classification(assessments, VERDICT) if cycle else None,
        "evidence": evidence_scores(evidence) if applicable else None,
        "mistakes": mistakes if applicable else [],
    }


def paired_quality(initial, final, cycle):
    pairs = [
        (first, last)
        for first, last in zip(initial, final, strict=True)
        if first[2] and last[2]
    ]
    return {
        "count": len(pairs),
        "initial": measure([first for first, _ in pairs], "qwen", cycle)
        if pairs
        else None,
        "final": measure([last for _, last in pairs], "qwen", cycle) if pairs else None,
    }


def correction_stage(row, ref, verdict):
    if ref in row.get("rule_sources", []):
        return "rules"
    trace = row["result"]["execution"].get("trace", [])
    for event in reversed(trace):
        if ref not in event.get("sources", []):
            continue
        # Успешный первичный verify перед отказом plan, checklist или
        # reverse не объясняет итоговую передачу на ручную проверку.
        if (
            row["protocol"] in OBSERVED
            and row.get("verify_per_source")
            and event["action"] in ("compare", "verify")
            and (
                event["status"] in ("error", "rejected")
                or event.get("phase") == "plan"
                or event.get("blocks") == {"budget": 1}
            )
        ):
            return "manual_fallback" if verdict == "manual" else "unknown"
        if event["action"] == "verify" and event["status"] in ("accepted", "partial"):
            return "after_recheck"
    return "unknown"


def corrections(initial, final, records):
    corrected: dict[str, int] = dict.fromkeys(("rules", "after_recheck", "unknown"), 0)
    if any(
        row["protocol"] in OBSERVED and row.get("verify_per_source")
        for row in records.values()
    ):
        corrected["manual_fallback"] = 0
    counts = dict.fromkeys(
        (
            "paired",
            "changed",
            "corrected",
            "regressed",
            "evidence_changed",
            *corrected,
        ),
        0,
    )
    changes = []
    for (key, label, first), (_, _, last) in zip(initial, final, strict=True):
        if not first or not last:
            continue
        counts["paired"] += 1
        counts["evidence_changed"] += bool(first.get("invalid_evidence")) or set(
            first["evidence"]
        ) != set(last["evidence"])
        if first["verdict"] == last["verdict"]:
            continue
        ref = label["source"]
        cause = correction_stage(records[key], ref, last["verdict"])
        counts[cause] += 1
        counts["changed"] += 1
        expected = VERDICT[label["status"]]
        counts["corrected"] += last["verdict"] == expected
        corrected[cause] += last["verdict"] == expected
        counts["regressed"] += first["verdict"] == expected
        changes.append(
            {
                "id": key,
                "source": ref,
                "before": first["verdict"],
                "after": last["verdict"],
                "expected": expected,
                "stage": cause,
            }
        )
    return {**counts, "corrected_by_stage": corrected, "changes": changes}
