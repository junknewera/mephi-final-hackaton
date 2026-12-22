"""Наблюдения plan и checklist для semantic-v5. Без свободного текста модели."""

import json
import re
from collections import Counter

from .common import SOURCES, digest, is_rule, unique_keys
from .reverse import MAX_REFS, one_vote, report_alias

PHASES = ("plan", "checklist")
PLAN_ISSUES = (
    "binding",
    "condition",
    "gap",
    "incomplete",
    "object",
    "outcome",
    "quantity",
    "substitution",
)
REQUEST = {
    "stage",
    "schema_name",
    "http_attempts",
    "http_formats",
    "schema_requested",
    "scope_sha256",
    "questions",
}


def questions(values):
    return {f"q{i}": digest(q) for i, q in enumerate(values, 1)}


def observe(request, docs, messages, message):
    """Проверяем фактический запрос и ответ до удаления текстовых полей."""
    from auditor import qwen_cycle
    from auditor.qwen_checklist import validate_reply
    from auditor.qwen_cycle import ReviewRequest

    phase = getattr(messages, "stage", None)
    request.update(invalid_scope=True)
    if phase not in PHASES:
        return
    request["stage"] = phase
    if (
        len(messages) != 2
        or [m.get("role") for m in messages] != ["system", "user"]
        or any(
            m.keys() != {"role", "content"} or not isinstance(m["content"], str)
            for m in messages
        )
        or messages.max_tokens != 440
    ):
        return
    data = json.loads(messages[1]["content"], object_pairs_hook=unique_keys)
    if not isinstance(data, dict):
        return
    if phase == "plan":
        if data.keys() != {"source"}:
            return
        refs = [
            p.id
            for role in SOURCES
            for p in docs[role].fragments
            if p.text == data["source"]
        ]
        if not refs:
            return
        request.update(sources=refs, questions=None, scope_sha256=digest(data))
    else:
        qs, rows = data.get("questions"), data.get("report")
        if (
            data.keys() != {"questions", "report"}
            or not isinstance(qs, dict)
            or not 1 <= len(qs) <= 6
            or not isinstance(rows, dict)
            or not rows
            or not all(isinstance(q, str) and q and q == q.strip() for q in qs.values())
        ):
            return
        hashed = {k: digest(q) for k, q in qs.items()}
        report = [
            p.id
            for p in docs["report"].fragments
            if rows.get(report_alias(p.id)) == p.text
        ]
        if not valid_questions(hashed) or len(report) != len(rows):
            return
        request.update(
            questions=hashed,
            report=report,
            answers=None,
            scope_sha256=digest({"questions": hashed, "report": rows}),
        )
    expected = ReviewRequest("", data, stage=phase)
    if digest(messages.response_format) != digest(expected.response_format):
        return
    request.pop("invalid_scope")
    request["schema_name"] = phase
    try:
        reply = validate_reply(messages, message)
    except getattr(qwen_cycle, "InvalidResponse", ValueError):
        return
    if phase == "plan":
        request["questions"] = questions(reply["questions"])
    else:
        request["answers"] = {
            k: {
                "answer": row["answer"],
                "evidence": [
                    r for r in request["report"] if report_alias(r) in row["evidence"]
                ],
            }
            for k, row in reply.items()
        }


def valid_questions(qs):
    return (
        isinstance(qs, dict)
        and 1 <= len(qs) <= 6
        and qs.keys() == {f"q{i}" for i in range(1, len(qs) + 1)}
        and all(
            isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) for v in qs.values()
        )
        and len(set(qs.values())) == len(qs)
    )


def valid_selection(ids, scope):
    return (
        isinstance(ids, list)
        and len(ids) <= MAX_REFS
        and ids == [ref for ref in scope if ref in ids]
    )


def validate_request(request, sources, report):
    phase = request["stage"]
    plan = phase == "plan"
    fields = {"sources"} if plan else {"report", "answers"}
    if request.keys() != REQUEST | fields or request["schema_name"] != phase:
        raise ValueError("Неполное или недопустимое наблюдение фазы checklist")
    qs = request["questions"]
    if not (plan and qs is None) and not valid_questions(qs):
        raise ValueError("Повреждён список вопросов")
    if plan:
        refs = request["sources"]
        if (
            not isinstance(refs, list)
            or not refs
            or not isinstance(refs[0], str)
            or refs[0] not in sources
        ):
            raise ValueError("План без источника")
        original = sources[refs[0]]
        if refs != [r for r, text in sources.items() if text == original]:
            raise ValueError("План не соответствует исходному требованию")
        scope = {"source": original}
    else:
        ids = request["report"]
        if not ids or not valid_selection(ids, report):
            raise ValueError("Недопустимый набор свидетельств checklist")
        scope = {"questions": qs, "report": {report_alias(r): report[r] for r in ids}}
        answers = request["answers"]
        if answers is not None and (
            not isinstance(qs, dict)
            or not isinstance(answers, dict)
            or answers.keys() != qs.keys()
            or any(
                not isinstance(a, dict)
                or a.keys() != {"answer", "evidence"}
                or a["answer"] not in ("yes", "no", "unknown")
                or not valid_selection(a["evidence"], ids)
                or (not a["evidence"] and a["answer"] != "unknown")
                for a in answers.values()
            )
        ):
            raise ValueError("Ответы расходятся с вопросами или источниками checklist")
    if request["scope_sha256"] != digest(scope):
        raise ValueError("Подменён вход фазы checklist")


def primary(requests, step, report):
    """Проверяем переход и при аварии, когда итогового trace нет."""
    plan = requests[step - 1]["stage"] == "plan"
    index = step - (2 if plan else 3)
    if (
        index < 0
        or requests[index]["stage"] != "verify"
        or requests[index + 1]["stage"] != "plan"
    ):
        raise ValueError("Нарушена последовательность verify, plan, checklist")
    proof, planning = requests[index : index + 2]
    vote = proof.get("verification_answer")
    if (
        not proof["http_attempts"]
        or proof["sources"] != planning["sources"]
        or not isinstance(vote, dict)
        or vote.get("status") != "supported"
        or vote.get("has_gap") is not False
        or not isinstance(vote.get("evidence"), list)
    ):
        raise ValueError("Нет первичного подтверждения для плана")
    links = [r for r in report if r in vote["evidence"]]
    if (
        not links
        or len(links) != len(vote["evidence"])
        or len(links) > MAX_REFS
        or not set(links) <= set(proof["report"])
        or set(links).intersection(proof["slices"])
    ):
        raise ValueError("Неполные, неизвестные или повторные ссылки первичной сверки")
    if not plan:
        request = requests[step - 1]
        if planning["questions"] != request["questions"] or links != request["report"]:
            raise ValueError("Изменены вопросы или выбранные первичной сверкой ссылки")
    return index + 1, links


# Контракт semantic-v5. Только для итоговых решений, без чтения кода аудитора.
# Пустой код означает подтверждение без блока. Текст сверяется целиком.
V5_EXPLANATIONS = {
    "": "В приведённых фрагментах отчёта подтверждены результаты по условию.",
    "action": "Указанное действие может отличаться от требуемого.",
    "binding": "По описанию результата нельзя однозначно установить участников или условия выполнения.",
    "budget": "Для проверки по вопросам недостаточно шагов или места в контексте.",
    "condition": "Проверьте, что соблюдены все ограничения требования.",
    "conflict": "Обнаружено возможное противоречие между условием и отчётом.",
    "context": "Не удалось исключить наличие проверяемого условия.",
    "denied": "В отчёте найден отказ или противоположный результат.",
    "gap": "В приведённом описании результата подтверждены не все условия задания.",
    "incomplete": "Не все перечисленные работы или объекты подтверждены в отчёте.",
    "injection": "Фрагмент содержит инструкции для модели. Сверьте оригинал.",
    "internal_error": "Внутренняя ошибка смысловой сверки. Проверьте незавершённые требования вручную.",
    "invalid_checklist": "Получены неверные ответы или ссылки при проверке по вопросам.",
    "invalid_plan": "Не удалось получить корректный список вопросов.",
    "invalid_proof": "При проверке получены неверные поля или ссылки на отчёт.",
    "missing": "В проверенном отчёте не найдено основания, по которому можно установить выполнение задания.",
    "object": "Проверьте, о том ли объекте и его свойствах говорится в отчёте.",
    "outcome": "Из описания неясно, выполнена ли работа или только назван ожидаемый результат.",
    "quantity": "Проверьте значения, единицы и принадлежность чисел нужному объекту.",
    "request": "Не удалось завершить проверку по вопросам.",
    "result": "Нет явного результата работы в выбранных фрагментах.",
    "role": "Проверьте исполнителя, адресата и направление действия.",
    "rules": "Локальная проверка выявила расхождение. Сверьте текст, реквизиты и значения в документах.",
    "scope": "Сопоставьте формальные условия требования с результатами локальных проверок.",
    "slice": "Сверке доступна лишь часть указанного абзаца отчёта.",
    "status": "В отчёте есть ограничение, отрицание или незавершённое действие.",
    "substitution": "В отчёте указаны другие свойства объекта либо действие относится к другому предмету.",
    "unlinked": "Заявлено противоречие без ссылки на отчёт. Проверьте вручную.",
}


def decision(item, status, links, block):
    if item.get("assessment") != status or item.get("evidence") != links:
        raise ValueError("Итог аудитора расходится с ответами или ссылками checklist")
    if (
        block not in V5_EXPLANATIONS
        or item.get("explanation") != V5_EXPLANATIONS[block]
    ):
        raise ValueError("Код причины расходится с объяснением итогового сравнения v5")


LOCAL_ISSUES = {
    "denied",
    "status",
    "quantity",
    "result",
    "action",
    "role",
    "object",
    "outcome",
    "condition",
    "incomplete",
    "substitution",
}


def primary_blocks(vote, proof, conflict, slices):
    """Допустимые ветви check до плана. Повторно правила над текстом не запускаем."""
    label = vote["status"]
    if label == "supported" and not vote["has_gap"]:
        if conflict is not None and (not conflict or not set(conflict) <= set(proof)):
            return {"conflict"}
        if set(proof).intersection(slices):
            return {"injection", "rules", "slice"}
        blocks = LOCAL_ISSUES | {"rules", "scope", "injection", "budget"}
        if conflict is None:
            blocks.add("")
        return blocks
    if label == "contradicted":
        return {"injection", "conflict" if proof else "unlinked"}
    if conflict is not None and label != "supported":
        return {"injection", "conflict"}
    if label == "context":
        return {"injection", "context"}
    if not proof:
        return {"injection", "missing"}
    blocks = LOCAL_ISSUES | {"injection", "gap", "binding"}
    if label == "supported":
        blocks.update(("rules", "scope"))
    return blocks


def primary_links(block, proof, conflict, evidence):
    # Только локальная проверка встречных фактов может дополнить исходные ID
    # до объединения с расхождениями из compare.
    if block in ("injection", "context"):
        proof = []
    elif block in ("denied", "status", "quantity", "binding"):
        if not isinstance(evidence, list) or evidence[: len(proof)] != proof:
            raise ValueError("Встречные факты подменяют основания verify")
        proof = evidence
    return list(dict.fromkeys([*proof, *(conflict or ())]))


def validate_proof(request, event, item, following, conflict, partial):
    """План допустим только после положительной, ещё не окончательной сверки."""
    status = event["status"]
    outcomes = event.keys() & {"supported", "insufficient", "contradicted", "context"}
    evidence = event.get("evidence")
    if status == "rejected":
        if (
            not partial
            or outcomes
            or not one_vote(event.get("blocks"), "invalid_proof")
            or event.get("votes") != {}
            or type(event.get("rejected")) is not int
            or event.get("rejected") != 1
            or evidence != list(conflict or ())
        ):
            raise ValueError("Неверный отказ первичной сверки")
        decision(item, "insufficient", evidence, "invalid_proof")
        return
    if status != "accepted" or type(event.get("rejected")) is not int:
        raise ValueError("Неизвестный исход первичной сверки")
    vote = request["verification_answer"]
    proof = event["proof_evidence"]
    if following == "plan":
        if event.get("blocks") != {} or outcomes or evidence != proof:
            raise ValueError("План после окончательного решения verify")
        return
    blocks = event.get("blocks")
    if not isinstance(blocks, dict) or len(blocks) > 1:
        raise ValueError("Неоднозначное основание решения verify")
    block = next(iter(blocks), "")
    if (
        blocks
        and (not block or type(blocks[block]) is not int or blocks[block] != 1)
        or block not in primary_blocks(vote, proof, conflict, request["slices"])
        or evidence != primary_links(block, proof, conflict, evidence)
    ):
        raise ValueError(
            "Итоговый блок или ссылки verify расходятся с исходным голосом"
        )
    if not block:
        outcome = "supported"
    elif block == "denied" or block == "conflict" and vote["status"] == "contradicted":
        outcome = "contradicted"
    else:
        outcome = "insufficient"
    if outcomes != {outcome} or type(event[outcome]) is not int or event[outcome] != 1:
        raise ValueError("Нет плана или итогового решения verify")
    decision(item, outcome, evidence, block)


def comparison(vote):
    return {key: vote[key] for key in ("source", "verdict", "evidence")}


def compare_conflicts(proposals, trace, *, requests=None):
    """Учитываем только принятые источники, в том числе с предыдущих страниц."""
    accepted = {}
    attempts = {}
    for vote in proposals:
        accepted.setdefault((vote["call"], vote["source"]), []).append(vote)
        attempts.setdefault(vote["call"], []).append(vote)
    conflicts = {}
    seen = set()
    for event in trace:
        if event["action"] != "compare":
            continue
        if event["step"] in seen:
            raise ValueError("Повтор события compare на одном шаге")
        seen.add(event["step"])
        if event["status"] == "error":
            continue
        if "sources" not in event or event["status"] not in ("accepted", "partial"):
            raise ValueError("Нет источников или неизвестный исход compare")
        if requests is not None:
            batch = attempts.get(event["step"], [])
            counts = requests[event["step"] - 1].get("evidence_counts")
            if (
                event.get("raw_bindings") != [comparison(v) for v in batch]
                or not isinstance(counts, list)
                or not all(type(n) is int for n in counts)
                or counts
                != [len(v["evidence"]) + v.get("invalid_evidence", 0) for v in batch]
            ):
                raise ValueError("Пропущено или подменено исходное предложение compare")
        votes = []
        for ref in event["sources"]:
            group = accepted.get((event["step"], ref), [])
            if len(group) != 1 or group[0].get("invalid_evidence"):
                raise ValueError("Нет однозначного принятого голоса compare")
            vote = group[0]
            if requests is not None and (
                len(vote["evidence"]) > MAX_REFS
                or vote["verdict"] == "covered"
                and not vote["evidence"]
            ):
                raise ValueError("Недопустимый набор принятых ссылок compare")
            votes.append(vote)
            if vote["verdict"] == "conflict":
                conflicts.setdefault(ref, {}).update(dict.fromkeys(vote["evidence"]))
        if event.get("bindings") != [comparison(vote) for vote in votes]:
            raise ValueError("Подменён источник, вердикт или ссылки compare")
        verdicts = {v["source"]: v["verdict"] for v in votes}
        for item in event.get("provisional", []):
            if not isinstance(item, dict) or item.get("verdict") != verdicts.get(
                item.get("source")
            ):
                raise ValueError("Подменён предварительный голос compare")
        if digest(event.get("proposals")) != digest(
            Counter(v["verdict"] for v in votes)
        ) or event.get("evidence") != list(
            dict.fromkeys(r for v in votes for r in v["evidence"])
        ):
            raise ValueError("Принятые голоса compare расходятся с trace")
    if trace and any(vote["call"] not in seen for vote in proposals):
        raise ValueError("Предложение без события compare")
    return conflicts


def retained_conflicts(request, event, conflicts):
    """До объединения с verify аудитор может исключить другой экземпляр объекта."""
    if event["status"] != "accepted":
        return
    ref = event["sources"][0]
    original = list(conflicts.get(ref, ()))
    kept = event.get("conflict_evidence")
    vote = request["verification_answer"]
    if (
        not isinstance(kept, list)
        or kept != [r for r in original if r in kept]
        or kept != original
        and (vote["status"] != "supported" or vote["has_gap"])
    ):
        raise ValueError("Подменены ссылки на расхождение из compare")
    if kept != original:
        if kept:
            conflicts[ref] = dict.fromkeys(kept)
        else:
            del conflicts[ref]


def answer_outcome(answers, links, event, item, conflicts):
    votes = Counter(a["answer"] for a in answers.values())
    used = {r for a in answers.values() for r in a["evidence"]}
    selected = [r for r in links if r in used]
    if votes["no"]:
        status, block = "contradicted", "conflict"
    elif votes["unknown"]:
        status, block = "insufficient", "gap"
    elif not conflicts <= used:
        status, block = "insufficient", "conflict"
    else:
        # Даже при всех yes аудитор сверяет выбранные оригиналы и встречные факты.
        blocks = event.get("blocks")
        if not isinstance(blocks, dict) or len(blocks) > 1:
            raise ValueError("Некорректный результат проверки оригиналов")
        block = next(iter(blocks), "")
        # При том же наборе ссылок к уже пройденным локальным проверкам
        # добавляется только проверка условий плана (plan_issue).
        same = selected == links
        if same and block and block not in PLAN_ISSUES:
            raise ValueError("Необоснованная смена решения по тем же оригиналам")
        links = selected
        if not block:
            status = "supported"
        elif not same and block in ("denied", "status", "quantity"):
            status = "contradicted" if block == "denied" else "insufficient"
            links = item.get("evidence")
            if not isinstance(links, list) or links[: len(selected)] != selected:
                raise ValueError("Потеряны свидетельства при проверке оригиналов")
        elif block in PLAN_ISSUES or block in (
            "rules",
            "slice",
            "scope",
            "result",
            "action",
            "role",
        ):
            status = "insufficient"
        else:
            raise ValueError("Неизвестное основание решения checklist")
    decision(item, status, links, block)
    return {
        "votes": dict(votes),
        "evidence": selected,
        "blocks": {block: 1} if block else {},
        status: 1,
    }


def compare_actions(request, events, retry):
    """Запрос compare может вместо решения вызвать инструмент или получить отказ."""
    refs = request["sources"]
    reply = request["reply_kind"]
    if not events:
        raise ValueError("Нет результата вызова compare")
    first = events[0]
    if first["action"] == "retry":
        if (
            reply not in ("invalid", "error", "read", "search")
            or first["status"] != "rejected"
            or first.get("sources") != refs
            or len(events) != 1
        ):
            raise ValueError("Некорректный отказ compare")
        return retry, False
    if reply in ("read", "search"):
        if (
            len(events) != 1
            or first["action"] != reply
            or first["status"] != ("requested" if reply == "read" else "accepted")
            or first.get("sources") != refs
            or "scanned" in first
            or type(first.get("count")) is not int
            or not 1 <= first["count"] <= 6
        ):
            raise ValueError("Не подтверждён запрос инструмента")
        return retry, True
    if (
        reply != "compare"
        or first["action"] != "search"
        or first["status"] != "accepted"
        or "scanned" not in first
        or len(events) < 2
        or events[1]["action"] != "compare"
    ):
        raise ValueError("Нет обязательного поиска и сравнения")
    compare = events[1]
    rejected = [r for r in refs if r not in compare["sources"]]
    if not isinstance(compare.get("provisional"), list):
        raise TypeError("Нет перечня предварительных решений compare")
    waiting = [p.get("source") for p in compare["provisional"]]
    expected = []
    if rejected and not retry:
        expected.append(("retry", "requested", rejected))
    else:
        rejected = []
    if waiting:
        expected.append(("read", "next", waiting))
    if [(e["action"], e["status"], e.get("sources")) for e in events[2:]] != expected:
        raise ValueError("Переход после compare расходится с результатом")
    return bool(rejected or retry and waiting), True


def validate_actions(row, trace, failures):
    """Сверяем каждый логический вызов, в том числе не увеличивший tool_calls."""
    steps = {}
    for event in trace:
        if event["action"] != "finish" or event["status"] == "rejected":
            steps.setdefault(event["step"], []).append(event)
    if "result" not in row:
        return
    actions = uncertain = 0
    retry_class = retry_compare = read = False
    for step, request in enumerate(row["requests"], 1):
        stage = request["stage"]
        events = steps.get(step, [])
        failure = failures.get(step)
        interrupted = failure is not None and failure != "InvalidReply"
        if interrupted:
            if not events or (events[-1]["action"], events[-1]["status"]) != (
                "request",
                "error",
            ):
                raise ValueError("Нет события прерванного запроса")
            events = events[:-1]
        if any(e["action"] == "request" for e in events):
            raise ValueError("Ошибка запроса расходится с классом исключения")
        if stage in PHASES:
            # Порядок, ответ и итог фазы дополнительно проверяются в validate_rounds.
            if len(events) != 1 or events[0].get("phase") != stage:
                raise ValueError("Нет единственного события фазы checklist")
            actions += events[0]["status"] == "accepted"
            # Обработчик мог упасть до или после увеличения счётчика.
            uncertain += events[0]["status"] == "error" and not failure
            continue
        reply = request.get("reply_kind")
        if (
            (reply == "error") != bool(failure)
            or step in row.get("undecoded_calls", ())
            and reply != "invalid"
            or not request["http_attempts"]
            and not interrupted
        ):
            raise ValueError("Наблюдение ответа расходится с ошибкой запроса")
        if interrupted:
            if events:
                raise ValueError("Решение на прерванном запросе")
            continue
        if not events:
            raise ValueError("Нет события для вызова модели")
        first = events[0]
        if first["status"] == "error":
            if len(events) != 1 or first["action"] != stage:
                raise ValueError("Постороннее действие при сбое обработчика")
            continue
        if stage == "classify":
            rejected = [
                b["source"] for b in first.get("bindings", []) if b["kind"] is None
            ]
            again = bool(rejected) and not retry_class
            if (
                first["action"] != "classify"
                or reply not in ("classify", "invalid", "error")
                or reply != "classify"
                and any(request["kinds"])
                or len(events) != 1 + again
                or again
                and (
                    events[1]["action"] != "retry"
                    or events[1]["status"] != "requested"
                    or events[1].get("sources") != rejected
                )
            ):
                raise ValueError("Пропущена классификация или её повтор")
            retry_class = again
            actions += reply == "classify"
        elif stage == "verify":
            if (
                len(events) != 1
                or first["action"] != "verify"
                or reply not in ("verify", "invalid_proof", "invalid", "error")
                or first["status"] != ("accepted" if reply == "verify" else "rejected")
            ):
                raise ValueError("Отсутствует или подменён результат verify")
            actions += reply in ("verify", "invalid_proof")
        elif stage == "compare":
            if read and not failure:
                if (
                    first["action"] != "read"
                    or first["status"] not in ("accepted", "partial")
                    or first.get("sources") != request["sources"]
                ):
                    raise ValueError("Нет выдачи запрошенных строк")
                events = events[1:]
                read = False
            retry_compare, executed = compare_actions(request, events, retry_compare)
            actions += executed
            if executed and reply == "read":
                read = True
    if not actions <= row["result"]["execution"]["tool_calls"] <= actions + uncertain:
        raise ValueError("Число действий расходится с вызовами и отказами checklist")


def validate_rounds(row, trace, failures, report):
    requests = row["requests"]
    undecoded = row.get("undecoded_calls", ())
    result = row.get("result")
    conflicts = compare_conflicts(row["proposals"], trace, requests=requests)
    validate_actions(row, trace, failures)
    proofs = {e["step"]: e for e in trace if e["action"] == "verify"}
    items = (
        {c.get("source"): c for c in result["comparisons"] if not is_rule(c)}
        if result
        else {}
    )
    for event in trace:
        if (
            event["status"] == "error"
            and event["action"] in ("classify", "compare", "verify")
            and "phase" not in event
        ):
            for ref in event["sources"]:
                decision(
                    items[ref],
                    "insufficient",
                    list(conflicts.get(ref, ())),
                    "internal_error",
                )
    partial = result and result["execution"]["status"] == "partial"
    seen = set()
    records = []
    for step, request in enumerate(requests, 1):
        stage = request["stage"]
        event = proofs.get(step)
        following = requests[step]["stage"] if step < len(requests) else None
        if stage == "verify" and event:
            ref = event["sources"][0]
            if ref in seen:
                raise ValueError("Повтор первичной сверки checklist")
            seen.add(ref)
            if event["status"] == "error":
                continue
            retained_conflicts(request, event, conflicts)
            if ref in conflicts:
                if not set(conflicts[ref]) <= set(event.get("evidence", [])):
                    raise ValueError("В verify потеряно исходное расхождение")
                if event.get("supported") or (
                    following == "plan" and not conflicts[ref]
                ):
                    raise ValueError("Не проверено расхождение из compare")
            validate_proof(
                request,
                event,
                items.get(ref, {}),
                following,
                conflicts.get(ref),
                partial,
            )
        if stage not in PHASES:
            continue
        base, links = primary(requests, step, report)
        plan = stage == "plan"
        reply = request["questions" if plan else "answers"]
        failed = step in failures
        internal = event is not None and event["status"] == "error"
        # При исключении общего валидатора наблюдатель также мог не разобрать
        # последний ответ. Это не даёт ни отказа модели, ни принятого голоса.
        undecodable = internal or (not result and step == row["calls"])
        if (
            base in failures
            or base in undecoded
            or (step in undecoded and (not undecodable or reply is not None))
            or (failed and reply is not None)
            or not request["http_attempts"]
            and not failed
        ):
            raise ValueError("Невозможный результат вызова checklist")
        if not result:
            continue
        proof = proofs.get(base)
        if (
            not event
            or not proof
            or proof["status"] != "accepted"
            or proof.get("evidence") != links
        ):
            raise ValueError("Нет согласованной первичной сверки")
        ref = proof["sources"][0]
        item = items.get(ref, {})
        rejected = reply is None
        interrupted = failed and failures[step] != "InvalidReply"
        expected = {
            "step": step,
            "action": "verify",
            "phase": stage,
            "sources": [ref],
            "status": "rejected" if rejected else "accepted",
            "rejected": int(rejected),
            "votes": {},
            "blocks": {},
            "evidence": [],
        }
        if internal:
            if event["sources"] != [ref]:
                raise ValueError("Подменён источник при сбое checklist")
            decision(item, "insufficient", links, "internal_error")
            continue
        if rejected:
            if not partial:
                raise ValueError("Отклонённый ответ требует partial")
            block = "request" if interrupted else "invalid_" + stage
            expected["blocks"] = {block: 1}
            decision(item, "insufficient", links, block)
        elif plan:
            if following != "checklist":
                # После составления плана следующий запрос может не поместиться в контекст.
                decision(item, "insufficient", links, "budget")
        else:
            expected.update(
                answer_outcome(reply, links, event, item, set(conflicts.get(ref, ())))
            )
            records.append({"step": step, "source": ref, "answers": reply})
        # В JSON true и 1 различны даже при равенстве объектов в Python.
        if digest(event) != digest(expected):
            raise ValueError("Событие checklist расходится с запросом и ответом")
    if result and digest(result["execution"]["checklist"]) != digest(records):
        raise ValueError("Список принятых checklist не соответствует наблюдениям")


def counts(records):
    totals: dict[str, int] = dict.fromkeys(
        (
            "plan_calls",
            "checklist_calls",
            "accepted_plans",
            "accepted_checklists",
            "plan_rejected",
            "checklist_rejected",
            "unobserved",
            "internal_errors",
            "questions",
            "yes",
            "no",
            "unknown",
            "unanswered",
        ),
        0,
    )
    for row in records:
        faults = {
            e["step"]
            for e in row.get("result", {}).get("execution", {}).get("trace", [])
            if e.get("phase") in PHASES and e["status"] == "error"
        }
        for step, request in enumerate(row["requests"], 1):
            stage = request["stage"]
            if stage not in PHASES:
                continue
            totals[stage + "_calls"] += 1
            if "result" not in row:
                totals["unobserved"] += 1
            elif step in faults:
                totals["internal_errors"] += 1
            elif stage == "plan" and request["questions"]:
                totals["accepted_plans"] += 1
                totals["questions"] += len(request["questions"])
            elif stage == "checklist" and request["answers"]:
                totals["accepted_checklists"] += 1
                for answer in request["answers"].values():
                    totals[answer["answer"]] += 1
            else:
                totals[stage + "_rejected"] += 1
    totals["unanswered"] = totals["questions"] - sum(
        totals[k] for k in ("yes", "no", "unknown")
    )
    return totals
