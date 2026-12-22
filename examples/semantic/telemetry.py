"""Наблюдения на границе клиента Qwen. Тексты сообщений в журнал не попадают."""

import json

from . import checklist, reverse
from .common import CHECKLIST, SOURCES, is_rule, unique_keys

COMPARE_VOTES = ("covered", "context", "manual", "missing", "conflict")
NATIVE_VOTES = (*COMPARE_VOTES, "duplicate")


def valid_vote(vote, stage):
    return vote in (NATIVE_VOTES if stage == "native" else COMPARE_VOTES)


def classification_steps(trace):
    return {
        event.get("step")
        for event in trace
        if isinstance(event, dict) and event.get("action") == "classify"
    }


def rejection_events(trace, preliminary_steps=(), *, classification=False):
    """Событие finish описывает весь аудит, а не ещё один отказ."""
    events = []
    trace = list(trace)
    excluded = set(preliminary_steps) | classification_steps(trace)
    for event in trace:
        if (
            not isinstance(event, dict)
            or type(event.get("step")) is not int
            or "status" not in event
        ):
            raise ValueError("Повреждено событие trace")
        action = event.get("action", event.get("name"))
        status = event["status"]
        if (event["step"] in excluded) != classification:
            continue
        if status == "rejected" or (status == "partial" and action != "finish"):
            count = event.get("rejected")
            if isinstance(count, list):
                count = len(count)
            if count is not None and (type(count) is not int or count < 0):
                raise ValueError("Некорректное число отказов в trace")
            if action == "read" and status == "partial" and count == 0:
                continue  # Показана часть длинного абзаца.
            events.append(
                {
                    "step": event["step"],
                    "action": action,
                    "status": status,
                    "rejected": count,
                    **(
                        {"phase": event["phase"]}
                        if event.get("phase") in ("reverse", *checklist.PHASES)
                        else {}
                    ),
                }
            )
    return events


def decode(text):
    return json.loads(text, object_pairs_hook=unique_keys)


def matching_sources(docs, text):
    return [p.id for role in SOURCES for p in docs[role].fragments if p.text == text]


def request_scope(docs, messages, cycle, *, candidate=False):
    """Только показанные ID. В старом диалоге доступны и прежние ответы инструментов."""
    last = messages[-1] if messages else {}
    text = last.get("content") if last.get("role") == "user" else None
    data = (
        decode(text)
        if cycle and isinstance(text, str) and text.lstrip().startswith("{")
        else {}
    )
    schema = getattr(messages, "response_format", None)
    name = schema.get("json_schema", {}).get("name") if cycle and schema else None
    if name == "reverse" or "choices" in data:
        return reverse.request_scope(docs, data, schema), []
    if name == "classification" or ("sources" in data and "report" not in data):
        scope: dict = {"stage": "classify"}
        if name == "classification":
            from auditor import qwen_cycle

            prompt = messages[0]["content"]
            for label, confirm in (("CLASSIFY", False), ("CONFIRM", True)):
                prefix = getattr(qwen_cycle, label, None)
                if prefix and prompt.startswith(prefix):
                    scope["confirm"] = confirm
                    scope["source_candidates"] = [
                        matching_sources(docs, text) for text in data.values()
                    ]
                    break
        return scope, list(data)
    if name == "verification" or "parts" in data:
        if isinstance(data.get("source"), str) and isinstance(data.get("report"), dict):
            # В одиночной сверке есть текст без ID. При совпадении абзацев
            # сохраняем всех кандидатов, конкретный ID сообщает trace.
            scope = {
                "stage": "verify",
                "sources": matching_sources(docs, data["source"]),
                "report": [
                    p.id
                    for n, p in enumerate(docs["report"].fragments, 1)
                    if f"r{n}" in data["report"]
                ],
            }
            if candidate:
                scope["slices"] = [
                    p.id
                    for p in docs["report"].fragments
                    if (key := reverse.report_alias(p.id)) in data["report"]
                    and data["report"][key] != p.text
                ]
            return scope, []
        return {"stage": "verify"}, []
    if "sources" in data and "report" in data:
        return {
            "stage": "compare",
            "sources": [entry["id"] for entry in data["sources"]],
            "report": [entry["id"] for entry in data["report"]],
        }, []
    visible = set()
    for message in messages:
        if message.get("role") == "tool" and message.get("name") == "read_document":
            reply = decode(message["content"])
            visible.update(part["id"] for part in reply.get("content", []))
    return {
        "stage": "native",
        "sources": [
            p.id for role in SOURCES for p in docs[role].fragments if p.id in visible
        ],
        "report": [p.id for p in docs["report"].fragments if p.id in visible],
    }, []


def content(message):
    if calls := message.get("tool_calls"):
        if not isinstance(calls, list) or len(calls) != 1:
            raise ValueError
        args = calls[0]["function"]["arguments"]
        return decode(args) if isinstance(args, str) else args
    text = message["content"].strip()
    if text.startswith("```") and text.endswith("```"):
        text = text[3:-3].removeprefix("json").strip()
    return decode(text)


def unpack(value, field, record):
    if isinstance(value, str):
        value = decode(value)
        record["format_repairs"].append({"call": record["calls"], "field": field})
    return value


def cycle_reply(message, record):
    if record.get("verify_per_source"):
        from auditor import qwen_cycle

        decoder = getattr(qwen_cycle, "decode", None)
        if callable(decoder):
            return decoder(message)
    return content(message)


def compare_batches(message, scope, record):
    single_proof = scope["stage"] == "compare" and record.get("verify_per_source")
    calls = message.get("tool_calls")
    if calls and not single_proof:
        for call in calls:
            try:
                fn = call["function"]
                if fn.get("name") == "compare":
                    args = fn["arguments"]
                    if isinstance(args, str):
                        args = decode(args)
                    yield unpack(args, "arguments", record)["items"]
            except (ValueError, KeyError, TypeError, AttributeError):
                record["invalid_proposals"] += 1
    elif scope["stage"] == "compare":
        from auditor import qwen_cycle

        data = cycle_reply(message, record)
        if isinstance(data, list):
            data = {"items": data}
        if not isinstance(data, dict):
            raise ValueError
        # При отдельном verify этап известен из запроса. Постороннее
        # поле checks не отменяет items. Групповые форматы сохраняют старый разбор.
        default = "verify" if not single_proof and "checks" in data else "compare"
        action = data.get("action", default)
        if action != "compare":
            if record.get("protocol") == CHECKLIST and action in ("read", "search"):
                scope["reply_kind"] = action
            return
        if "items" in data:
            items = data["items"]
            if single_proof:
                if (
                    not isinstance(items, list)
                    or not 1 <= len(items) <= 2 * qwen_cycle.GROUP
                ):
                    record["invalid_proposals"] += 1
                    return
                # Строки, включая сериализованные копии, Cycle не рассматривает.
                items = [item for item in items if isinstance(item, dict)]
            yield items
            return
        # У раннего cycle одиночный объект без items вызывал повтор.
        single = getattr(qwen_cycle, "single_comparison", None)
        if (
            "tool_calls" in message
            or len(message["content"]) > 24000
            or not callable(single)
            or not single(data, scope["sources"])
        ):
            raise ValueError
        yield [data]


def observe_item(record, scope, known, raw):
    call = record["calls"]
    item = unpack(raw, "item", record)
    if not isinstance(item, dict):
        raise TypeError
    ref, vote = item.get("source"), item.get("verdict")
    if not isinstance(ref, str) or ref not in scope["sources"]:
        record["out_of_scope"].append(
            {
                "call": call,
                "source": ref if isinstance(ref, str) and ref in known else None,
            }
        )
        return
    if not valid_vote(vote, scope["stage"]):
        raise ValueError
    # Ошибка в ссылке не даёт следующей попытке подменить первый вердикт.
    try:
        links = item.get("evidence", [])
        if scope["stage"] != "compare" or not record.get("verify_per_source"):
            links = unpack(links, "evidence", record)
    except (ValueError, RecursionError):
        links = None
    if record.get("protocol") == CHECKLIST:
        # В raw_bindings остаются только уникальные ID страницы. Снимаем
        # размер до фильтрации, чтобы проверить и число потерянных ссылок.
        scope["evidence_counts"].append(len(links) if isinstance(links, list) else 1)
    valid = []
    invalid = 0
    if isinstance(links, list):
        for link in links:
            if isinstance(link, str) and link in scope["report"] and link not in valid:
                valid.append(link)
            else:
                invalid += 1
    else:
        invalid = 1
    proposal = {"call": call, "source": ref, "verdict": vote, "evidence": valid}
    if invalid:
        proposal["invalid_evidence"] = invalid
        record["invalid_proposals"] += 1
    record["proposals"].append(proposal)


def valid_primary(data, aliases):
    """Формат отдельного ответа v5 до локальной проверки оригиналов."""
    if not isinstance(data, dict) or data.keys() != {
        "actual",
        "status",
        "gap",
        "evidence",
    }:
        return False
    status, links = data["status"], data["evidence"]
    return (
        status in (*reverse.VERDICTS, "context")
        and all(
            isinstance(s, str) and len(s) <= 1200 for s in (data["actual"], data["gap"])
        )
        and (status != "supported" or bool(data["actual"].strip()))
        and isinstance(links, list)
        and len(links) <= reverse.MAX_REFS
        and all(isinstance(link, str) and link in aliases for link in links)
        and len(set(links)) == len(links)
        and (bool(links) or status not in ("supported", "contradicted"))
    )


def observe_reply(record, docs, messages, message, http_formats=()):
    """Разбор для журнала не меняет сообщение и решение агента о повторе."""
    call = record["calls"]
    request = {
        "stage": "unknown",
        "http_attempts": len(http_formats),
        "http_formats": list(http_formats),
        "schema_requested": bool(http_formats and http_formats[0] == "json_schema"),
    }
    record.setdefault("requests", []).append(request)
    try:
        cycle = record["agent_protocol"] == "cycle"
        candidate = record.get("protocol") == CHECKLIST
        if candidate:
            schema = getattr(messages, "response_format", None) or {}
            name = schema.get("json_schema", {}).get("name")
            if (
                getattr(messages, "stage", None) in checklist.PHASES
                or name in checklist.PHASES
            ):
                checklist.observe(request, docs, messages, message)
                return
        if (
            cycle
            and not candidate
            and call == 1
            and message
            and isinstance(message.get("tool_calls"), list)
        ):
            cycle = not any(
                isinstance(c, dict)
                and isinstance(c.get("function"), dict)
                and c["function"].get("name") == "read_document"
                for c in message["tool_calls"]
            )
        scope, keys = request_scope(docs, messages, cycle, candidate=candidate)
        request.update(scope)
        stage = scope["stage"]
        if candidate:
            request["reply_kind"] = "error" if message is None else "invalid"
        if stage == "reverse":
            request.update(answer=None, duplicate_evidence=False)
            if (
                message
                and not message.get("tool_calls")
                and len(message["content"]) <= 24000
                and "choices" in scope
            ):
                data = content(message)
                request["answer"] = reverse.answer(data, scope)
                if request["answer"] is None:
                    request["duplicate_evidence"] = reverse.duplicate_evidence(
                        data, scope
                    )
            return
        if stage == "classify":
            record["preliminary_steps"].append(call)
            # Порядок ключей самого запроса, включая повторы с непоследовательными tN.
            kinds: list[str | None] = [None] * len(keys)
            request["kinds"] = kinds
            if message:
                try:
                    if (
                        not message.get("tool_calls")
                        and len(message["content"]) > 24000
                    ):
                        return
                    data = cycle_reply(message, record)
                except (
                    ValueError,
                    TypeError,
                    KeyError,
                    AttributeError,
                    RecursionError,
                ):
                    return
                if isinstance(data, dict):
                    if candidate:
                        request["reply_kind"] = "classify"
                    for i, key in enumerate(keys):
                        item = data.get(key)
                        if (
                            isinstance(item, dict)
                            and item.keys() == {"kind", "obligation"}
                            and item["kind"] in ("task", "context")
                            and isinstance(item["obligation"], str)
                        ):
                            kinds[i] = item["kind"]
            return
        if stage == "verify":
            if record.get("verify_per_source") and message and "report" in scope:
                data = cycle_reply(message, record)
                aliases = {reverse.report_alias(r): r for r in scope["report"]}
                if candidate:
                    request["reply_kind"] = (
                        "verify" if valid_primary(data, aliases) else "invalid_proof"
                    )
                if isinstance(data, dict) and data.get("status") in (
                    *reverse.VERDICTS,
                    "context",
                ):
                    links = data.get("evidence")
                    if isinstance(links, list) and all(
                        isinstance(k, str) and k in aliases for k in links
                    ):
                        request["verification_answer"] = {
                            "status": data["status"],
                            "evidence": [aliases[k] for k in links],
                        }
                        if candidate and isinstance(data.get("gap"), str):
                            request["verification_answer"]["has_gap"] = bool(
                                data["gap"].strip()
                            )
            return
        if message is None:
            return
        known = {p.id for role in SOURCES for p in docs[role].fragments}
        for batch in compare_batches(message, request, record):
            if candidate:
                request["reply_kind"] = "compare"
                request["evidence_counts"] = []
            try:
                items = unpack(batch, "items", record)
            except (ValueError, RecursionError):
                record["invalid_proposals"] += 1
                continue
            if not isinstance(items, list):
                record["invalid_proposals"] += 1
                continue
            for item in items:
                try:
                    observe_item(record, request, known, item)
                except (ValueError, TypeError, RecursionError):
                    record["invalid_proposals"] += 1
    except Exception:  # noqa: BLE001
        if message is not None and not any(
            p["call"] == call for p in record["proposals"]
        ):
            record["undecoded_calls"].append(call)


def track_connections(model, record):
    # Снимаем только тип формата до того, как клиент изменит payload при повторе.
    # У старого клиента без _request все обращения идут без response_format.
    connection = model.connection
    send = getattr(model, "_request", None)
    formats = []
    current = None

    if send is not None:

        def send_request(payload, *args, **kwargs):
            nonlocal current
            option = payload.get("response_format")
            current = option.get("type") if isinstance(option, dict) else None
            return send(payload, *args, **kwargs)

        model._request = send_request

    def open_connection(*args, **kwargs):
        formats.append(current)
        record["http_attempts"] += 1
        return connection(*args, **kwargs)

    model.connection = open_connection
    return formats


def audit_qwen(docs, record, url):
    from auditor.agent import Qwen, run_audit

    class CountedQwen(Qwen):
        def __call__(self, messages):
            record["calls"] += 1
            before = record["http_attempts"]
            reply = None
            try:
                reply = super().__call__(messages)
                return reply
            except Exception as exc:
                record.setdefault("call_errors", []).append(
                    {"call": record["calls"], "error": type(exc).__name__}
                )
                raise
            finally:
                observe_reply(record, docs, messages, reply, formats[before:])

    def progress(state):
        record["steps"] = state["step"]
        if state["step"] - 1 in record["preliminary_steps"]:
            return
        record["rejections"].extend(
            rejection_events(
                {**event, "step": state["step"] - 1}
                for event in state.get("last_tools", [])
            )
        )

    model = CountedQwen(
        url,
        record["model"],
        timeout=record["request_timeout"],
        audit_timeout=record["timeout"],
    )
    formats = track_connections(model, record)
    if record["protocol"] == CHECKLIST:
        result = run_audit(docs, model, progress=progress, strategy="checklist")
    else:
        result = run_audit(docs, model, progress=progress)
    if record["agent_protocol"] == "cycle":
        from auditor import qwen_evidence

        marker = getattr(qwen_evidence, "FORMAL_CONTEXT", None)
        if marker:
            record["rule_sources"] = [
                item["source"]
                for item in result["comparisons"]
                if not is_rule(item) and item.get("explanation") == marker
            ]
    if "trace" in result["execution"]:
        record["rejections"] = rejection_events(
            result["execution"]["trace"], record["preliminary_steps"]
        )
    return result
