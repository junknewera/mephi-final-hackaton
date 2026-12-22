"""Сверка телеметрии с шагами агента и границами показанных фрагментов."""

from typing import TypeGuard

from . import checklist, reverse
from .common import CHECKLIST, LEGACY, OBSERVED, PROTOCOL, SCOPED, SOURCES, is_rule
from .metrics import VERDICT
from .telemetry import NATIVE_VOTES, classification_steps, rejection_events, valid_vote
from .validation import fragments, nonnegative, valid_links


def valid_step(step, last) -> TypeGuard[int]:
    return type(step) is int and 1 <= step <= last


def ordered_steps(steps, calls):
    return (
        isinstance(steps, list)
        and all(valid_step(step, calls) for step in steps)
        and steps == sorted(set(steps))
    )


def call_failures(row):
    calls = row["calls"]
    errors = row.get("call_errors", [])
    undecoded = row.get("undecoded_calls", [])
    if not isinstance(errors, list) or not all(
        isinstance(e, dict) and isinstance(e.get("error"), str) and e["error"].strip()
        for e in errors
    ):
        raise ValueError("Некорректный список ошибок вызовов")
    failed = [e.get("call") for e in errors]
    if (
        not ordered_steps(failed, calls)
        or not ordered_steps(undecoded, calls)
        or set(failed).intersection(undecoded)
    ):
        raise ValueError("Некорректные или противоречивые номера вызовов")
    failures = {}
    for event in errors:
        name = event["error"]
        if row["protocol"] == LEGACY:
            name = name.partition(":")[0]
        if not name.isidentifier():
            raise ValueError("Некорректный класс ошибки вызова")
        failures[event["call"]] = name
    return failures


def handler_failure(row, trace, index):
    """Сбой обработчика завершает цикл и оставляет только ручную сверку."""
    event = trace[index]
    refs = event.get("sources")
    fields = {"step", "action", "status", "sources", "evidence", "blocks"}
    if "phase" in event:
        fields.add("phase")
    execution = row["result"]["execution"]
    if (
        row["protocol"] not in OBSERVED
        or not row.get("verify_per_source")
        or event.keys() != fields
        or event["status"] != "error"
        or event["action"] not in ("classify", "compare", "verify")
        or not refs
        or event["evidence"] != []
        or not reverse.one_vote(event["blocks"], "internal_error")
        or index != len(trace) - 2
        or execution["status"] != "partial"
        or event["step"] != row["calls"]
        or execution["steps"] != row["calls"]
        or any(
            e["step"] == event["step"] and e["action"] not in ("read", "search")
            for e in trace[:index]
        )
    ):
        raise ValueError("Некорректное событие внутренней ошибки аудитора")
    items = {c.get("source"): c for c in row["result"]["comparisons"] if not is_rule(c)}
    for ref in refs:
        item = items.get(ref, {})
        if item.get("verdict") != "manual" or item.get("assessment") != "insufficient":
            raise ValueError("При внутренней ошибке требуется ручная сверка")
    return {
        "step": event["step"],
        "stage": event.get("phase", event["action"]),
        "sources": refs,
    }


def validate_trace(row, trace, failures, sources, report, details):
    execution = row.get("result", {}).get("execution", {})
    calls = row["calls"]
    steps = execution.get("steps", calls)
    if any(
        error != "InvalidReply"
        and (step != calls or execution.get("status") == "complete")
        for step, error in failures.items()
    ):
        raise ValueError("Аудит продолжается после ошибки запроса")
    # В нативной ветке Cycle обновляет step только после возврата модели.
    # При обрыве запроса завершающие события сохраняют прежний step.
    tail = [("finish", "partial", calls - 1)]
    if failures.get(calls) != "InvalidReply":
        tail.insert(0, ("request", "error", calls - 1))
    shifted = (
        len(trace) > len(tail)
        and steps == calls
        and calls in failures
        and execution.get("status") == "partial"
        and "report_coverage" not in execution
        and all(isinstance(e, dict) for e in trace)
        and any(
            e.get("step") == 1 and e.get("action") == "read_document" for e in trace
        )
        and [
            (e.get("action"), e.get("status"), e.get("step"))
            for e in trace[-len(tail) :]
        ]
        == tail
    )
    if shifted:
        details["native_error_trace_step"] = calls - 1
    previous = 0
    for i, event in enumerate(trace):
        if not isinstance(event, dict):
            raise TypeError("Некорректное событие trace")
        step, action, status = (
            event.get("step"),
            event.get("action"),
            event.get("status"),
        )
        if shifted and i >= len(trace) - len(tail) and valid_step(step, calls):
            step = calls
        final = action == "finish" and status in ("complete", "partial")
        if "phase" in event and not (
            action == "verify"
            and row.get("verify_per_source")
            and (
                row["protocol"] == PROTOCOL
                and event["phase"] == "reverse"
                or row["protocol"] == CHECKLIST
                and event["phase"] in checklist.PHASES
            )
        ):
            raise ValueError("Недопустимая фаза сверки")
        if (
            not valid_step(step, steps if final else calls)
            or step < previous
            or not isinstance(action, str)
            or not isinstance(status, str)
            or (action == "finish" and not final and status != "rejected")
            or (
                "rejected" in event
                and not nonnegative(event["rejected"])
                and not isinstance(event["rejected"], list)
            )
        ):
            raise ValueError("Некорректный номер шага или действие trace")
        previous = step
        if final and (
            step != steps or i != len(trace) - 1 or status != execution["status"]
        ):
            raise ValueError("Итоговый finish противоречит состоянию аудита")
        if action == "request" and status == "error":
            if execution["status"] != "partial" or (
                row["protocol"] != LEGACY and step not in failures
            ):
                raise ValueError("Ошибка запроса расходится с журналом")
        elif (
            step in failures
            and not final
            and failures[step] != "InvalidReply"
            and not (
                row["protocol"] == CHECKLIST
                and event.get("phase") in checklist.PHASES
                and status == "rejected"
                and event.get("blocks") == {"request": 1}
            )
        ):
            raise ValueError("Действие на шаге с ошибкой запроса")
        if action in ("classify", "compare", "verify", "search") and (
            not valid_links(event.get("sources", []), sources)
            or not valid_links(event.get("evidence", []), report)
        ):
            raise ValueError("Некорректные ссылки в trace")
        if row["protocol"] in OBSERVED:
            ordinary = (
                action == "verify" and "phase" not in event and status == "accepted"
            )
            if (
                "bindings" in event
                and (
                    action not in ("classify", "compare")
                    or status not in ("accepted", "partial")
                )
                or "proof_evidence" in event
                and not ordinary
                or "conflict_evidence" in event
                and (not ordinary or row["protocol"] != CHECKLIST)
            ):
                raise ValueError("Привязки решений на неподходящем шаге")
        if (
            row["protocol"] in OBSERVED
            and row.get("verify_per_source")
            and (
                (action in ("classify", "compare", "verify") and status == "error")
                or isinstance(event.get("blocks"), dict)
                and "internal_error" in event["blocks"]
            )
        ):
            details["internal_error"] = handler_failure(row, trace, i)
    if (
        row["protocol"] in SCOPED
        and row["agent_protocol"] == "cycle"
        and execution
        and (
            not trace
            or trace[-1]["action"] != "finish"
            or trace[-1]["status"] != execution["status"]
        )
    ):
        raise ValueError("Нет итогового finish")


def validate_http_attempts(row, step, request, disabled):
    stage, count = request.get("stage"), request.get("http_attempts")
    native = row["agent_protocol"] == "native"
    if (
        stage
        not in (
            "compare",
            "verify",
            "reverse",
            "classify",
            "native",
            "unknown",
            *checklist.PHASES,
        )
        or (stage in checklist.PHASES and row["protocol"] != CHECKLIST)
        or (row["protocol"] == CHECKLIST and stage in ("native", "unknown", "reverse"))
        or not nonnegative(count)
        or count > 2
        or (native and stage not in ("native", "unknown"))
    ):
        raise ValueError("Некорректный этап или число попыток запроса")

    # Первый ответ может переключить классификацию в нативный диалог.
    transition = (
        step == 1
        and stage == "native"
        and not native
        and row["classify_sources"] is True
    )
    expected = None
    if stage in ("classify", "verify", "reverse", *checklist.PHASES) or transition:
        expected = "json_schema"
    elif stage == "compare":
        expected = "json_object"

    if "http_formats" in request:
        formats = request["http_formats"]
        if not isinstance(formats, list) or len(formats) != count:
            raise ValueError("Форматы расходятся с числом HTTP-попыток")
        first = formats[0] if formats else None
        if request.get("schema_requested") is not (first == "json_schema"):
            raise ValueError("Противоречивый признак JSON Schema")
        if (
            (stage == "reverse" or row["protocol"] == CHECKLIST)
            and count
            and first is None
            and expected not in disabled
        ):
            raise ValueError(f"Запрос {stage} без формата и без подтверждённого отката")
    else:
        if row["protocol"] in OBSERVED:
            raise ValueError("Обязательны форматы HTTP-попыток")
        # В ранних v3 без форматов только classify и verify предполагали схему.
        if transition and count == 2 and "schema_requested" not in request:
            raise ValueError(
                "При переходе в native повтор HTTP не подтверждён полями "
                "schema_requested или http_formats. Для раннего v3 см. README."
            )
        inferred = stage in ("classify", "verify") and "json_schema" not in disabled
        schema = request.get("schema_requested", inferred)
        if type(schema) is not bool:
            raise ValueError("Некорректный признак JSON Schema")
        first = "json_schema" if schema else None
        formats = [first, None]
    if first is not None and (first != expected or first in disabled):
        raise ValueError("Формат недоступен на этом этапе")
    if count == 2:
        if not first or formats[1] is not None:
            raise ValueError("Недопустимый повтор запроса без формата")
        disabled.add(first)


def bound_trace(row, trace):
    """В первых v4 ещё не было независимых привязок к решениям аудитора."""
    return row["protocol"] == CHECKLIST or (
        row["protocol"] == PROTOCOL
        and any(
            e.keys() & {"bindings", "proof_evidence", "conflict_evidence"}
            for e in trace
        )
    )


def source_candidates(group, sources):
    return (
        bool(group)
        and valid_links(group, sources)
        and group == [ref for ref, text in sources.items() if text == sources[group[0]]]
    )


def classification_scope(request, sources, required):
    if not required and not request.keys() & {"confirm", "source_candidates"}:
        return
    groups = request.get("source_candidates")
    if (
        type(request.get("confirm")) is not bool
        or not isinstance(groups, list)
        or not groups
        or len(groups) != len(request["kinds"])
        or not all(source_candidates(group, sources) for group in groups)
    ):
        raise ValueError("Нет границ запроса классификации")


def validate_requests(row, trace, sources, report, failed):
    requests = row.get("requests")
    if not isinstance(requests, list) or len(requests) != row["calls"]:
        raise ValueError("Требуется наблюдение для каждого вызова")
    preliminary = []
    attempts = 0
    disabled = set()
    bound = bound_trace(row, trace)
    for step, request in enumerate(requests, 1):
        if not isinstance(request, dict):
            raise TypeError("Некорректная запись запроса")
        validate_http_attempts(row, step, request, disabled)
        stage, count = request["stage"], request["http_attempts"]
        attempts += count
        if stage in checklist.PHASES:
            checklist.validate_request(request, sources, report)
        elif stage == "reverse":
            if not row.get("reverse_protocol"):
                raise ValueError("Reverse требует протокола v4 с отдельной сверкой")
            reverse.validate_request(request, sources, report)
        elif request.keys() & {
            "schema_name",
            "choices",
            "scope_sha256",
            "answer",
            "duplicate_evidence",
            "questions",
            "answers",
        }:
            raise ValueError("Признаки дополнительной сверки на другом этапе")
        if stage == "classify":
            preliminary.append(step)
            kinds = request.get("kinds")
            if (
                not isinstance(kinds, list)
                or any(k not in (None, "task", "context") for k in kinds)
                or (any(kinds) and (step in failed or not count))
            ):
                raise ValueError("Некорректная предварительная классификация")
            classification_scope(request, sources, row["protocol"] == CHECKLIST)
            if step == 1 and request.get("confirm"):
                raise ValueError("Первый запрос не может подтверждать классификацию")
        elif request.keys() & {"source_candidates", "confirm"}:
            raise ValueError("Привязка классификации на другом этапе")
        elif (
            stage in ("compare", "native")
            or (
                stage == "verify"
                and (
                    request.keys() & {"sources", "report"}
                    or row["protocol"] in OBSERVED
                    and row.get("verify_per_source")
                )
            )
        ) and (
            not valid_links(request.get("sources"), sources)
            or not valid_links(request.get("report"), report)
        ):
            raise ValueError("Некорректные границы запроса")
        if (
            row["protocol"] == CHECKLIST
            and stage == "verify"
            and not valid_links(request.get("slices"), request["report"])
        ):
            raise ValueError("Неизвестные неполные строки verify")
        if (
            bound
            and stage == "verify"
            and (
                not source_candidates(request.get("sources"), sources)
                or request["report"]
                != [ref for ref in report if ref in request["report"]]
            )
        ):
            raise ValueError("Нарушена привязка источника или порядок ссылок verify")
    if len(disabled) > 1 and any(
        "http_formats" not in request
        for request in requests
        if request["http_attempts"] == 2
    ):
        raise ValueError("Для двух откатов нужны явные форматы обеих пар HTTP-попыток")
    if attempts != row["http_attempts"] or preliminary != row.get("preliminary_steps"):
        raise ValueError("Счётчики расходятся с запросами")
    classes = {}
    seen = set()
    for event in trace:
        step, action = event["step"], event["action"]
        if action not in ("classify", "compare", "verify", "search"):
            continue
        request = requests[step - 1]
        stage = request["stage"]
        if (
            stage == "native"
            and action == "compare"
            and not (
                event["status"] == "error"
                and row["protocol"] in OBSERVED
                and row.get("verify_per_source")
            )
        ):
            continue
        expected = "compare" if action == "search" else action
        if "phase" in event:
            expected = event["phase"]
        if stage != expected:
            raise ValueError("Этап запроса расходится с действием агента")
        refs = event.get("sources", [])
        if action == "classify" and "source_candidates" in request:
            groups = request["source_candidates"]
            if (
                len(groups) != len(refs)
                or any(
                    ref not in group for ref, group in zip(refs, groups, strict=True)
                )
                or not request["confirm"]
                and refs != [r for r in sources if r in refs]
            ):
                raise ValueError("Источники classify расходятся с запросом")
        if (
            event["status"] == "error"
            and row["protocol"] in OBSERVED
            and row.get("verify_per_source")
        ):
            if (
                not request["http_attempts"]
                or (action == "classify" and len(request["kinds"]) != len(refs))
                or (action == "compare" and request["sources"] != refs)
            ):
                raise ValueError("Внутренняя ошибка не соответствует запросу")
            continue
        if action == "classify":
            kinds = request["kinds"]
            if (
                step in seen
                or len(kinds) != len(refs)
                or type(event.get("confirm", False)) is not bool
                or ("rejected" in event and event["rejected"] != kinds.count(None))
                or (event["status"] == "accepted") != (None not in kinds)
            ):
                raise ValueError("Неоднозначная классификация источников")
            seen.add(step)
            if "confirm" in request and event.get("confirm") is not request["confirm"]:
                raise ValueError("Подменён этап подтверждения классификации")
            if bound and (
                type(event.get("confirm")) is not bool
                or event["status"] not in ("accepted", "partial")
                or not nonnegative(event.get("rejected"))
                or event.get("bindings")
                != [
                    {"source": ref, "kind": kind}
                    for ref, kind in zip(refs, kinds, strict=True)
                ]
            ):
                raise ValueError("Привязки classify расходятся с голосами")
            if not event.get("confirm"):
                for ref, kind in zip(refs, kinds, strict=True):
                    if kind:
                        classes.setdefault(ref, kind)
        if action == "compare":
            if not set(refs) <= set(request["sources"]) or not set(
                event.get("evidence", [])
            ) <= set(request["report"]):
                raise ValueError("Решение за границами запроса compare")
            if bound:
                rejected = len(request["sources"]) - len(refs)
                if (
                    not request["http_attempts"]
                    or step in failed
                    or step in row.get("undecoded_calls", ())
                    or refs != [r for r in request["sources"] if r in refs]
                    or not nonnegative(event.get("rejected"))
                    or event["rejected"] != rejected
                    or event["status"] != ("partial" if rejected else "accepted")
                ):
                    raise ValueError("Неверные источники или отказы compare")
        if (
            action == "search"
            and "scanned" in event
            and (
                set(refs) != set(request["sources"])
                or set(event.get("evidence", [])) != set(request["report"])
            )
        ):
            raise ValueError("Границы compare расходятся с trace")
    if row.get("verify_per_source") and "result" in row:
        validate_single_proofs(row, requests, trace, failed, bound)
    return classes


def matches_proof(item, proof, request):
    """Итог сверки может отличаться от голоса модели из-за проверки отрицаний."""
    status = item["assessment"]
    links = proof.get("evidence")
    votes, blocks = proof.get("votes"), proof.get("blocks", {})
    if (
        proof["status"] != "accepted"
        or proof.get("rejected") != 0
        or not isinstance(votes, dict)
        or not isinstance(blocks, dict)
        or not all(nonnegative(n) for n in (*votes.values(), *blocks.values()))
        or not nonnegative(proof.get(status))
        or proof.get(status) != 1
        or any(proof.get(k) for k in VERDICT if k != status)
        or not links
        or links != item.get("evidence")
    ):
        return False
    if status == "contradicted" and blocks == {"denied": 1}:
        # Аудитор добавляет к ссылкам модели отрицания из всего отчёта.
        # Только первая ссылка заведомо принадлежит ответу на этот запрос.
        return votes in ({"supported": 1}, {"insufficient": 1}) and (
            "report" not in request or links[0] in request["report"]
        )
    if "report" in request and not set(links) <= set(request["report"]):
        return False
    expected_blocks = {"conflict": 1} if status == "contradicted" else {}
    return votes == {status: 1} and blocks == expected_blocks


def validate_proof_links(event, vote, report, candidate, bound):
    # Цикл обходит псевдонимы в порядке отчёта. В обычной сверке он
    # отбрасывает табличные заголовки до локальных проверок и дополнений.
    original = [ref for ref in report if ref in vote["evidence"]]
    proof = event.get("proof_evidence") if bound else original
    if (
        not valid_links(proof, original)
        or proof != [ref for ref in original if ref in proof]
        or candidate
        and vote["status"] == "supported"
        and not vote["has_gap"]
        and proof != original
    ):
        raise ValueError("Изменены исходные ссылки verify")
    if bound and event.get("supported") and event.get("evidence") != proof:
        raise ValueError("Подтверждение расходится с отфильтрованными ссылками verify")
    if (
        bound
        and event.get("blocks") == {"denied": 1}
        and (not proof or event.get("evidence", [])[: len(proof)] != proof)
    ):
        raise ValueError("Встречные факты подменяют ссылки verify")
    if vote["status"] == "contradicted" and event.get("blocks") == {"conflict": 1}:
        # Дополнения из compare допустимы только в checklist. Их происхождение
        # проверяется по каждому принятому голосу в validate_rounds.
        extra = event.get("conflict_evidence") if candidate else []
        if (
            not proof
            or not valid_links(extra, report)
            or event.get("evidence") != list(dict.fromkeys([*proof, *extra]))
        ):
            raise ValueError("Прямое противоречие не подтверждено ссылками verify")


def validate_single_proofs(row, requests, trace, failed, bound):
    """В новом цикле одно требование проходит отдельный verify, иногда повторно."""
    if not requests or all(r["stage"] == "native" for r in requests):
        return
    if requests[0]["stage"] != "classify":
        raise ValueError("Нет обязательной предварительной классификации")
    ready, confirmed = set(), set()
    classified = set()
    candidate = row["protocol"] == CHECKLIST
    interrupted = set()
    last_proof = {}
    observed = set()
    for event in trace:
        action, step = event["action"], event["step"]
        refs = event.get("sources", [])
        if candidate and (
            "context_sources" in event
            and action != "classify"
            or "raw_bindings" in event
            and action != "compare"
        ):
            raise ValueError("Привязки исходных голосов на постороннем шаге")
        if (
            row["protocol"] in OBSERVED
            and event["status"] == "error"
            and action in ("classify", "compare")
        ):
            observed.add(step)
            interrupted.update(refs)
            continue
        if action == "classify":
            observed.add(step)
            if candidate:
                context = event.get("context_sources")
                accepted = [
                    b["source"] for b in event["bindings"] if b["kind"] is not None
                ]
                if (
                    not valid_links(context, accepted)
                    or context != [r for r in accepted if r in context]
                    or not nonnegative(event.get("context"))
                    or event["context"] != len(context)
                    or context
                    and not event["confirm"]
                    or event["confirm"]
                    and not set(refs) <= classified
                    or confirmed.intersection(refs)
                ):
                    raise ValueError("Не подтверждены конкретные источники контекста")
                if not event["confirm"]:
                    classified.update(accepted)
                confirmed.update(context)
            elif row["protocol"] == PROTOCOL and event.get("confirm"):
                # В v4 точных ID нет, но нулевой счётчик или отказ строки
                # однозначно исключает подтверждение этого источника.
                if event.get("context") != 0:
                    confirmed.update(
                        ref
                        for ref, kind in zip(
                            refs, requests[step - 1]["kinds"], strict=True
                        )
                        if kind is not None
                    )
            elif event.get("confirm"):
                confirmed.update(refs)
        if action == "compare":
            ready.update(refs)
            ready.difference_update(
                item.get("source")
                for item in event.get("provisional", [])
                if isinstance(item, dict)
            )
        if action == "verify":
            request = requests[step - 1]
            if (
                len(refs) != 1
                or refs[0] not in ready
                or step in observed
                or ("sources" in request and refs[0] not in request["sources"])
            ):
                raise ValueError("На шаге verify требуется один источник после compare")
            observed.add(step)
            last_proof[refs[0]] = event
            if (
                row["protocol"] in OBSERVED
                and request["stage"] == "verify"
                and event["status"] == "accepted"
            ):
                vote = request.get("verification_answer")
                if (
                    not request["http_attempts"]
                    or step in failed
                    or step in row.get("undecoded_calls", ())
                    or event.get("rejected") != 0
                    or not isinstance(vote, dict)
                    or vote.keys()
                    != (
                        {"status", "evidence", "has_gap"}
                        if row["protocol"] == CHECKLIST
                        else {"status", "evidence"}
                    )
                    or row["protocol"] == CHECKLIST
                    and type(vote["has_gap"]) is not bool
                    or not isinstance(vote["status"], str)
                    or vote["status"] not in VERDICT
                    or not reverse.one_vote(event.get("votes"), vote["status"])
                    or not valid_links(vote["evidence"], request["report"])
                    or candidate
                    and len(vote["evidence"]) > reverse.MAX_REFS
                    or (
                        vote["status"] in ("supported", "contradicted")
                        and not vote["evidence"]
                    )
                ):
                    raise ValueError("Голос verify расходится с запросом или trace")
                validate_proof_links(
                    event, vote, request["report"], row["protocol"] == CHECKLIST, bound
                )
            if (
                row.get("reverse_protocol")
                and event["status"] == "accepted"
                and event.get("votes") == {"supported": 1}
                and not (event.keys() & VERDICT.keys())
                and event.get("blocks") not in ({"gap": 1}, {"conflict": 1})
                and step < len(requests)
                and requests[step]["stage"] == "verify"
                and refs[0] in requests[step]["sources"]
            ):
                raise ValueError("Обычная сверка подменяет требуемый reverse")
    for step, request in enumerate(requests, 1):
        if (
            request["stage"] in checklist.PHASES
            or (
                request["stage"] in ("classify", "verify", "reverse")
                and step not in failed
            )
        ) and step not in observed:
            raise ValueError(f"Нет события {request['stage']} для вызова модели")
    if candidate:
        actual = {
            c.get("source")
            for c in row["result"]["comparisons"]
            if not is_rule(c) and c.get("verdict") == "context"
        }
        if actual != confirmed or any(
            r["stage"] == "compare" and confirmed.intersection(r["sources"])
            for r in requests
        ):
            raise ValueError("Итоговый контекст расходится с подтверждениями classify")
    for item in row["result"]["comparisons"]:
        if is_rule(item):
            continue
        ref = item.get("source")
        if ref in interrupted:
            # handler_failure уже проверил manual/insufficient и завершение на этом шаге.
            continue
        if item.get("verdict") == "context" and ref in confirmed:
            if candidate and item.get("evidence") != []:
                raise ValueError(
                    "У подтверждённого контекста не бывает ссылок на отчёт"
                )
            continue
        proof = last_proof.get(ref)
        if proof is None:
            raise ValueError("Итоговое решение без отдельной сверки")
        if "phase" in proof:
            # В дополнительных фазах проверяем выбранные ссылки и итог отдельно.
            continue
        status = item.get("assessment")
        if (
            row["protocol"] == PROTOCOL
            and proof["status"] == "accepted"
            and proof.get("votes") == {"contradicted": 1}
            and proof.get("blocks") == {"conflict": 1}
            and status != "contradicted"
        ):
            raise ValueError("Подменён итог прямого противоречия verify")
        if proof.get("blocks") == {"unlinked": 1} and (
            status != "insufficient" or proof.get("evidence") != item.get("evidence")
        ):
            raise ValueError(
                f"{ref}: при unlinked допустим только итог insufficient со ссылками из verify"
            )
        if status in ("supported", "contradicted"):
            step = proof["step"]
            request = requests[step - 1]
            if (
                not request["http_attempts"]
                or step in failed
                or step in row.get("undecoded_calls", [])
                or not matches_proof(item, proof, request)
            ):
                raise ValueError(
                    f"{ref}: {status} без успешного подтверждения в verify"
                )


def initial_items(row, sources, report, excluded):
    proposals = row.get("proposals")
    if not isinstance(proposals, list) or not nonnegative(
        row.get("invalid_proposals", 0)
    ):
        raise ValueError("Некорректный список исходных решений")
    if proposals and not row["http_attempts"]:
        raise ValueError("Исходные голоса без попыток HTTP")
    current = row["protocol"] in SCOPED
    indexed = {}
    previous = 1
    invalid = 0
    for item in proposals:
        if not isinstance(item, dict):
            raise TypeError("Некорректный исходный голос")
        step = item.get("call")
        ref = item.get("source")
        bad = item.get("invalid_evidence", 0)
        if (
            not valid_step(step, row["calls"])
            or step < previous
            or step in excluded
            or not isinstance(ref, str)
            or ref not in sources
            or item.get("verdict") not in NATIVE_VOTES
            or not valid_links(item.get("evidence"), report)
            or not nonnegative(bad)
            or set(item) - {"call", "source", "verdict", "evidence", "invalid_evidence"}
        ):
            raise ValueError("Некорректный исходный голос")
        if current:
            request = row["requests"][step - 1]
            if not valid_vote(item["verdict"], request["stage"]):
                raise ValueError(
                    f"Недопустимый голос {item['verdict']} на этапе {request['stage']}. "
                    "Для раннего v3 см. README."
                )
            if (
                request["stage"] not in ("compare", "native")
                or not request["http_attempts"]
                or ref not in request["sources"]
                or not set(item["evidence"]) <= set(request["report"])
            ):
                raise ValueError("Исходный голос за границами запроса")
        invalid += bool(bad)
        previous = step
        if ref not in indexed:
            indexed[ref] = item
        elif indexed[ref].get("call") == step:
            indexed[ref] = {}  # Повторный ответ не разрешает неоднозначность первого.
    if invalid > row.get("invalid_proposals", 0):
        raise ValueError("Занижено число ошибочных предложений")
    return indexed


def validate_diagnostics(row, sources, excluded):
    for field in ("format_repairs", "out_of_scope"):
        events = row.get(field)
        if not isinstance(events, list):
            raise TypeError(f"Нет списка {field}")
        for event in events:
            step = event.get("call") if isinstance(event, dict) else None
            if not valid_step(step, row["calls"]) or step in excluded:
                raise ValueError(f"Некорректный шаг {field}")
            request = row["requests"][step - 1]
            if (
                request["stage"] not in ("compare", "native")
                or not request["http_attempts"]
            ):
                raise ValueError(f"Некорректный этап {field}")
            if field == "out_of_scope":
                ref = event.get("source")
                if ref is not None and (
                    not isinstance(ref, str)
                    or ref not in sources
                    or ref in request["sources"]
                ):
                    raise ValueError("Противоречивое предложение вне запроса")
            elif event.get("field") not in ("arguments", "items", "item", "evidence"):
                raise ValueError("Неизвестный вид восстановления формата")


def observations(row, case, details):
    sources = fragments(case, SOURCES)
    report = fragments(case, ("report",))
    failures = call_failures(row)
    trace = row.get("result", {}).get("execution", {}).get("trace")
    validate_trace(row, trace or [], failures, sources, report, details)
    preliminary = row.get("preliminary_steps", [])
    if not ordered_steps(preliminary, row["calls"]):
        raise ValueError("Некорректные номера предварительных шагов")
    classified = classification_steps(trace or [])
    if (classified or preliminary) and row.get("classify_sources") is False:
        raise ValueError("Классификация выключена в конфигурации")
    if any(
        e["action"] in ("compare", "verify", "search") and e["step"] in preliminary
        for e in trace or []
    ):
        raise ValueError("Сверка на шаге предварительной классификации")
    rejected = row.get("rejections", [])
    if not isinstance(rejected, list) or not all(isinstance(e, dict) for e in rejected):
        raise ValueError("Некорректный список отказов")
    if row["protocol"] == LEGACY:
        # Наблюдения из last_tools в v1 не привязаны к вызовам модели.
        rejected = [{k: v for k, v in e.items() if k != "step"} for e in rejected]
    elif any(
        not valid_step(e.get("step"), row["calls"])
        or (e.get("rejected") is not None and not nonnegative(e["rejected"]))
        or (
            e["step"] in failures
            and failures[e["step"]] != "InvalidReply"
            and not (
                row["protocol"] == CHECKLIST
                and e.get("phase") in checklist.PHASES
                and e.get("action") == "verify"
                and e.get("status") == "rejected"
            )
        )
        for e in rejected
    ):
        raise ValueError("Некорректные номера шагов отказов")
    events = classes = None
    if trace is not None:
        events = rejection_events(trace, preliminary)
        classes = rejection_events(trace, preliminary, classification=True)
        if row["protocol"] in SCOPED and rejected != events:
            raise ValueError("Список отказов расходится с итоговой трассировкой")
        if events:
            details["rejections"] = events
        if classes:
            details["classification_rejections"] = classes
    elif rejected:
        details["progress_rejections"] = rejected
    if failures:
        details["call_errors"] = [
            {"call": step, "error": name} for step, name in failures.items()
        ]
    for name in (
        "invalid_proposals",
        "undecoded_calls",
        "out_of_scope",
        "format_repairs",
    ):
        if row.get(name):
            details[name] = row[name]

    kinds, proposals, rounds = {}, {}, []
    if row["mode"] == "qwen" and row["protocol"] != LEGACY:
        excluded = (
            set(preliminary)
            | classified
            | set(failures)
            | set(row.get("undecoded_calls", []))
        )
        excluded.update(e["step"] for e in trace or [] if e["action"] == "verify")
        if row["protocol"] in SCOPED:
            kinds = validate_requests(row, trace or [], sources, report, failures)
            validate_diagnostics(row, sources, excluded)
            rounds = reverse.validate_rounds(row, trace or [], failures)
            problems = [r for r in rounds if r["outcome"] != "matched"]
            if problems:
                details["reverse"] = problems
        proposals = initial_items(row, sources, report, excluded)
        if row["protocol"] == CHECKLIST:
            checklist.validate_rounds(row, trace or [], failures, report)
            # При сбое обработчика compare или утрате всего trace ответ мог
            # дойти до наблюдателя, но первичный голос независимо не привязан.
            linked = {
                vote["source"]
                for event in trace or []
                if event["action"] == "compare" and event["status"] != "error"
                for vote in event["raw_bindings"]
            }
            if unbound := proposals.keys() - linked:
                details["unbound_proposals"] = sorted(unbound)
                for ref in unbound:
                    del proposals[ref]
        elif bound_trace(row, trace or []):
            checklist.compare_conflicts(row["proposals"], trace)
        if ambiguous := sorted(ref for ref, item in proposals.items() if not item):
            details["ambiguous_sources"] = ambiguous
        if bad := sum(p.get("invalid_evidence", 0) for p in row["proposals"]):
            details["invalid_evidence"] = bad
    return proposals, kinds, events, classes, rounds
