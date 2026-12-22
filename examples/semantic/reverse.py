"""Контракт 29. В журнале остаются только ссылки и признаки решения."""

import re

from .common import SOURCES, digest, is_rule

FIELDS = ("fact", "topic", "gap", "verdict", "evidence")
VERDICTS = ("supported", "insufficient", "contradicted")
MAX_REFS = 32


def report_alias(ref):
    return "r" + ref.split(":")[1]


def request_scope(docs, data, schema):
    invalid = {"stage": "reverse", "invalid_scope": True}
    declaration = (schema or {}).get("json_schema", {})
    shape = declaration.get("schema", {})
    choices, rows = data.get("choices"), data.get("report")
    if (
        not schema
        or schema.get("type") != "json_schema"
        or declaration.get("name") != "reverse"
        or tuple(shape.get("properties", ())) != FIELDS
        or shape.get("required") != list(FIELDS)
        or shape.get("additionalProperties") is not False
        or data.keys() - {"choices", "report", "choice_fields", "report_fields"}
        or not isinstance(choices, dict)
        or not choices
        or not isinstance(rows, dict)
        or not rows
        or not all(re.fullmatch(r"t[1-9][0-9]*", key) for key in choices)
    ):
        return invalid
    for field, aliases in (("choice_fields", choices), ("report_fields", rows)):
        if field in data and (
            not isinstance(data[field], dict)
            or not data[field].keys() <= aliases.keys()
        ):
            return invalid
    fragments = [p for role in SOURCES for p in docs[role].fragments]
    matches = {
        key: [p.id for p in fragments if p.text == text]
        for key, text in choices.items()
    }
    report = [
        p.id for p in docs["report"].fragments if rows.get(report_alias(p.id)) == p.text
    ]
    if not all(matches.values()) or len(report) != len(rows):
        return invalid
    return {
        "stage": "reverse",
        "schema_name": "reverse",
        "choices": matches,
        "report": report,
        "scope_sha256": digest({"choices": choices, "report": rows}),
    }


def valid_selection(topic, verdict, links, choices, report):
    return (
        isinstance(topic, str)
        and (topic == "none" or topic in choices)
        and verdict in VERDICTS
        and isinstance(links, list)
        and len(links) <= MAX_REFS
        and all(isinstance(ref, str) and ref in report for ref in links)
        and len(set(links)) == len(links)
        and (topic != "none" or not links)
        and (verdict == "insufficient" or bool(links))
    )


def answer(data, scope):
    if not isinstance(data, dict) or data.keys() != set(FIELDS):
        return None
    aliases = {report_alias(ref): ref for ref in scope["report"]}
    topic, vote, links = data["topic"], data["verdict"], data["evidence"]
    if (
        not valid_selection(topic, vote, links, scope["choices"], aliases)
        or not all(
            isinstance(data[k], str) and len(data[k]) <= 1200 for k in ("fact", "gap")
        )
        or (vote == "supported" and not data["fact"].strip())
    ):
        return None
    return {
        "topic": topic,
        "verdict": vote,
        "gap": bool(data["gap"].strip()),
        "evidence": [aliases[k] for k in links],
    }


def duplicate_evidence(data, scope):
    links = data.get("evidence") if isinstance(data, dict) else None
    if (
        not isinstance(links, list)
        or len(links) > MAX_REFS
        or not all(isinstance(k, str) for k in links)
    ):
        return False
    unique = list(dict.fromkeys(links))
    return (
        len(unique) < len(links)
        and answer(dict(data, evidence=unique), scope) is not None
    )


def validate_request(request, sources, report):
    """Восстановить вход из оригиналов. tN не задаёт порядковый номер абзаца."""
    choices, rows = request.get("choices"), request.get("report")
    if (
        request.keys()
        != {
            "stage",
            "schema_name",
            "http_attempts",
            "http_formats",
            "schema_requested",
            "scope_sha256",
            "choices",
            "report",
            "answer",
            "duplicate_evidence",
        }
        or request["schema_name"] != "reverse"
        or type(request["duplicate_evidence"]) is not bool
        or (request["duplicate_evidence"] and request["answer"] is not None)
        or not isinstance(choices, dict)
        or not choices
        or not isinstance(rows, list)
        or not rows
        or rows != [ref for ref in report if ref in rows]
    ):
        raise ValueError("Нет проверяемых границ запроса reverse")
    texts = {}
    for alias, refs in choices.items():
        if (
            not re.fullmatch(r"t[1-9][0-9]*", alias)
            or not isinstance(refs, list)
            or not refs
            or not isinstance(refs[0], str)
            or refs[0] not in sources
        ):
            raise ValueError("Некорректный вариант выбора reverse")
        text = sources[refs[0]]
        if text in texts.values() or refs != [r for r in sources if sources[r] == text]:
            raise ValueError("Неоднозначная привязка текста reverse")
        texts[alias] = text
    expected = {"choices": texts, "report": {report_alias(r): report[r] for r in rows}}
    if digest(expected) != request["scope_sha256"]:
        raise ValueError("Исходные тексты или псевдонимы reverse расходятся с запросом")
    value = request["answer"]
    if value is not None and (
        not isinstance(value, dict)
        or value.keys() != {"topic", "verdict", "gap", "evidence"}
        or type(value["gap"]) is not bool
        or not valid_selection(
            value["topic"], value["verdict"], value["evidence"], choices, rows
        )
    ):
        raise ValueError("Некорректный выбор или ссылки reverse")


def one_vote(counts, value):
    return counts == {value: 1} and type(counts[value]) is int


def check_origin(row, request, step, previous, retries, failed):
    focus = retries[0].get("focus") if len(retries) == 1 else None
    primary = row["requests"][step - 2] if step > 1 else {}
    if (
        not previous
        or previous["step"] != step - 1
        or primary.get("stage") != "verify"
        or not primary["http_attempts"]
        or step - 1 in failed
        or step - 1 in row.get("undecoded_calls", ())
        or previous["status"] != "accepted"
        or previous.get("rejected") != 0
        or not one_vote(previous.get("votes"), "supported")
        or not previous.get("evidence")
        or previous.keys() & set(VERDICTS)
        or not isinstance(focus, str)
        or focus in ("", "gap", "conflict")
        or not one_vote(previous.get("blocks"), focus)
        or retries[0].get("sources") != previous["sources"]
        or retries[0]["status"] != "requested"
    ):
        raise ValueError("Reverse без первичной сверки supported и запроса повтора")
    ref = previous["sources"][0]
    # При переходе к reverse из ответа исключаются заголовки таблиц.
    # Все оставшиеся строки должны попасть в повторный запрос целиком.
    raw = primary["verification_answer"]["evidence"]
    if previous["evidence"] != [r for r in request["report"] if r in raw] or (
        "proof_evidence" in previous
        and previous["proof_evidence"] != previous["evidence"]
    ):
        raise ValueError("Подменены первичные свидетельства перед reverse")
    if not any(ref in refs for refs in request["choices"].values()):
        raise ValueError("Проверяемого пункта нет в choices")
    return ref, focus


def check_selected(value, chosen, status, blocks, links):
    """Точное совпадение ID. Локальные отрицания могут дополнять ссылки модели."""
    vote = value["verdict"]
    if status == "supported":
        return (
            vote == "supported" and not value["gap"] and not blocks and links == chosen
        )
    if vote == "contradicted":
        return (
            status == "contradicted" and blocks == {"conflict": 1} and links == chosen
        )
    if status == "contradicted":
        return (
            bool(chosen) and blocks == {"denied": 1} and links[: len(chosen)] == chosen
        )
    if len(blocks) != 1 or blocks.keys() & {
        "invalid_reverse",
        "duplicate_evidence",
        "denied",
    }:
        return False
    if blocks.keys() & {"status", "conflict"}:
        return links[: len(chosen)] == chosen
    return links == chosen


def check_result(request, previous, event, item, selected_trace):
    value = request["answer"]
    links = item.get("evidence")
    blocks = event.get("blocks")
    status = item.get("assessment")
    chosen = [r for r in request["report"] if value and r in value["evidence"]]
    if (
        not isinstance(links, list)
        or event.get("evidence") != (chosen if selected_trace else links)
        or not isinstance(blocks, dict)
        or any(type(n) is not int or n != 1 for n in blocks.values())
    ):
        raise ValueError("Итог reverse расходится с запросом или ссылками trace")
    if value is None:
        if blocks != {"invalid_reverse": 1} or status != "insufficient":
            raise ValueError("После отказа reverse допустим только insufficient")
        outcome = "rejected"
    else:
        if status not in VERDICTS or not one_vote(
            {k: event[k] for k in (*VERDICTS, "context") if k in event}, status
        ):
            raise ValueError("Статус reverse расходится с trace")
        topic = value["topic"]
        if item["source"] in request["choices"].get(topic, []):
            if not check_selected(value, chosen, status, blocks, links):
                raise ValueError(
                    "Выбранные свидетельства или итог reverse не подтверждены"
                )
            return "matched"
        if status != "insufficient" or blocks != {"binding": 1}:
            raise ValueError(
                "При несовпадении выбора reverse допустим только insufficient"
            )
        outcome = "none" if topic == "none" else "mismatch"
    # При отказе и промахе остаются основания первичной сверки и контрпримеры.
    original = previous["evidence"]
    if links[: len(original)] != original:
        raise ValueError("После отказа или промаха reverse подменены первичные ссылки")
    return outcome


def check_event(row, request, event, failed):
    value, step = request["answer"], event["step"]
    if not request["http_attempts"]:
        raise ValueError("Событие reverse без попытки HTTP")
    if value is None:
        if (
            event["status"] != "rejected"
            or event.get("rejected") != 1
            or event.get("votes") != {}
            or event.keys() & {*VERDICTS, "context"}
        ):
            raise ValueError("Отказ reverse не даёт голоса или подтверждения")
    elif (
        step in failed
        or step in row.get("undecoded_calls", ())
        or event["status"] != "accepted"
        or event.get("rejected") != 0
        or not one_vote(event.get("votes"), value["verdict"])
    ):
        raise ValueError("Голос reverse расходится с trace")


def validate_rounds(row, trace, failed):
    requests = row["requests"]
    steps = [i for i, r in enumerate(requests, 1) if r["stage"] == "reverse"]
    if not steps:
        return []
    if "result" not in row:
        return [{"step": i, "outcome": "unobserved"} for i in steps]
    selected = row["reverse_protocol"] == "selected"
    result = row["result"]
    partial = result["execution"]["status"] == "partial"
    decisions = {c.get("source"): c for c in result["comparisons"] if not is_rule(c)}
    proofs = {e["step"]: e for e in trace if e["action"] == "verify"}
    retries = {}
    for e in trace:
        if e["action"] == "retry":
            retries.setdefault(e["step"], []).append(e)
    rounds = []
    finished = set()
    retry = None
    for step, request in enumerate(requests, 1):
        event = proofs.get(step)
        if event and event["sources"][0] in finished:
            raise ValueError("Повторная сверка пункта после reverse")
        if request["stage"] != "reverse":
            continue
        if retry:
            previous, ref, focus = retry
        else:
            previous = proofs.get(step - 1)
            ref, focus = check_origin(
                row, request, step, previous, retries.get(step - 1, []), failed
            )
        item = decisions.get(ref)
        entry = {"step": step, "source": ref}
        rounds.append(entry)
        if not event:
            if (
                step not in failed
                or item
                or request["answer"] is not None
                or not partial
            ):
                raise ValueError("Нет события reverse для запроса")
            entry["outcome"] = "failed"
        elif event["status"] == "error":
            links = item.get("evidence") if item else None
            original = previous["evidence"] if previous else []
            if (
                not original
                or not selected
                or event["sources"] != [ref]
                or not isinstance(links, list)
                or links[: len(original)] != original
                or not set(links) <= set(request["report"])
                or step in retries
            ):
                raise ValueError(
                    "При сбое reverse потеряны или подменены исходные ссылки"
                )
            entry["outcome"] = "failed"
        else:
            if event["sources"] != [ref] or event.get("focus") != focus:
                raise ValueError(
                    "Пункт или причина reverse расходятся с первичной сверкой"
                )
            check_event(row, request, event, failed)
            if one_vote(event.get("blocks"), "duplicate_evidence"):
                again = retries.get(step, [])
                if (
                    not selected
                    or retry
                    or not request.get("duplicate_evidence")
                    or step in failed
                    or event.get("evidence") != []
                    or len(again) != 1
                    or again[0].get("sources") != [ref]
                    or again[0]["status"] != "requested"
                    or again[0].get("focus") != "duplicate_evidence"
                    or step == len(requests)
                    or requests[step].get("scope_sha256") != request["scope_sha256"]
                ):
                    raise ValueError(
                        "Недопустимый повтор reverse после дубликата ссылок"
                    )
                entry.update(outcome="rejected", retry=True)
                retry = previous, ref, focus
                continue
            if not item or step in retries:
                raise ValueError(
                    "Нет окончательного решения reverse по исходному пункту"
                )
            if (
                selected
                and request.get("duplicate_evidence")
                and not retry
                and step < len(requests)
            ):
                raise ValueError("Пропущен повтор reverse после дубликата ссылок")
            outcome = check_result(request, previous, event, item, selected)
            if outcome == "rejected" and not partial:
                raise ValueError(
                    "После окончательного отказа reverse требуется partial"
                )
            entry["outcome"] = outcome
        finished.add(ref)
        retry = None
    return rounds
