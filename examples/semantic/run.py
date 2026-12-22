"""Слепой прогон без доступа к эталонной разметке."""

import argparse
import hashlib
import inspect
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter, sleep

from auditor import documents as source
from auditor.rules import run_rules

from .common import CHECKLIST, PROTOCOL, ROLES, code_hash, digest, is_rule, read_inputs
from .telemetry import audit_qwen


def documents(case):
    return {
        role: source.Document(
            role,
            source.ROLES[role][0],
            [
                source.Fragment(f"{role}:{n}", f"Абзац {n}", text)
                for n, text in enumerate(case[role], 1)
            ],
        )
        for role in ROLES
    }


def auditor_hash():
    root = Path(source.__file__).parent
    return digest(
        {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.glob("[a-z]*.py")
        }
    )


def preflight(args):
    if args.mode == "rules":
        return "rules", None, None, None
    from auditor.agent import Qwen, run_audit

    args.model.encode("utf-8")
    if not args.url.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in args.url):
        raise ValueError("Некорректный адрес Qwen")
    # Конструктор проверяет адрес и лимиты без подключения к серверу.
    model = Qwen(
        args.url, args.model, timeout=args.request_timeout, audit_timeout=args.timeout
    )
    if not callable(run_audit):
        raise TypeError("Недоступен run_audit")
    from auditor import agent

    cycle = getattr(agent, "Cycle", None)
    if args.strategy == "checklist":
        from auditor.qwen_checklist import validate_reply

        inspect.signature(run_audit).bind(
            None, None, progress=None, strategy="checklist"
        )
        if not callable(validate_reply):
            raise TypeError("Недоступен валидатор checklist")
        return "cycle", True, True, None
    if cycle is None:
        return "native", False, False, None
    # В цикле с отдельным доказательством классификация обязательна даже
    # в версиях без маркера на клиенте Qwen.
    single = callable(getattr(cycle, "proof_request", None))
    classify = single or getattr(model, "classify_sources", False) is True
    reverse = None
    if callable(getattr(cycle, "reverse_request", None)):
        reverse = (
            "selected"
            if callable(getattr(cycle, "reverse_error", None))
            else "review_refs"
        )
    return "cycle", classify, single, reverse


def run_line(case, config, url):
    record = {
        **config,
        "id": case["id"],
        "input_sha256": digest(case),
        "started_at": datetime.now(timezone.utc).isoformat(),
        "calls": 0,
        "steps": 0,
        "http_attempts": 0,
    }
    start = perf_counter()
    try:
        docs = documents(case)
        if config["mode"] == "rules":
            result = run_rules(docs)
            useful = True
        else:
            record.update(
                proposals=[],
                requests=[],
                out_of_scope=[],
                format_repairs=[],
                invalid_proposals=0,
                undecoded_calls=[],
                rejections=[],
                preliminary_steps=[],
            )
            result = audit_qwen(docs, record, url)
            useful = record["http_attempts"] > 0 and any(
                not is_rule(item) for item in result["comparisons"]
            )
        record["steps"] = result["execution"].get("steps", record["steps"])
        record["elapsed_s"] = perf_counter() - start
        return json.dumps(
            {**record, "result": result}, ensure_ascii=False, allow_nan=False
        ), useful
    except Exception as exc:  # noqa: BLE001
        # Отказ одного комплекта не должен уничтожить остальные наблюдения.
        record["elapsed_s"] = perf_counter() - start
        record["error"] = type(exc).__name__
        return json.dumps(record, ensure_ascii=False, allow_nan=False), False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mode", choices=("qwen", "rules"), default="qwen")
    parser.add_argument(
        "--strategy", choices=("reverse", "checklist"), default="reverse"
    )
    parser.add_argument("--url")
    parser.add_argument("--model")
    parser.add_argument(
        "--timeout", type=float, default=1500, help="Секунд на аудит Qwen"
    )
    parser.add_argument(
        "--request-timeout", type=float, default=360, help="Секунд на запрос"
    )
    parser.add_argument(
        "--pause-between",
        metavar="SECONDS",
        type=float,
        default=0.0,
        help="Пауза между комплектами в секундах (по умолчанию 0)",
    )
    args = parser.parse_args(argv)
    if not math.isfinite(args.pause_between) or args.pause_between < 0:
        parser.error(
            "Для --pause-between укажите конечное неотрицательное число секунд"
        )
    qwen = args.mode == "qwen"
    candidate = args.strategy == "checklist"
    if candidate and not qwen:
        parser.error("Стратегия checklist доступна только в режиме qwen")
    if qwen and (not args.url or not args.model or not args.model.strip()):
        parser.error("Для Qwen укажите --url и --model")
    if not all(
        math.isfinite(t) and t > 0 for t in (args.timeout, args.request_timeout)
    ):
        parser.error("Таймауты должны быть конечными и положительными")
    try:
        agent_protocol, classify_sources, verify_per_source, reverse_protocol = (
            preflight(args)
        )
        cases = read_inputs(args.inputs)
        config = {
            "protocol": CHECKLIST if candidate else PROTOCOL,
            **({"strategy": args.strategy} if candidate else {}),
            "agent_protocol": agent_protocol,
            "classify_sources": classify_sources,
            "verify_per_source": verify_per_source,
            "reverse_protocol": reverse_protocol,
            "runner_sha256": code_hash(
                "checklist", "common", "reverse", "run", "telemetry"
            ),
            "endpoint_sha256": digest(args.url.rstrip("/")) if qwen else None,
            "auditor_sha256": auditor_hash(),
            "mode": args.mode,
            "model": args.model if qwen else None,
            "timeout": args.timeout if qwen else None,
            "request_timeout": min(args.timeout, args.request_timeout)
            if qwen
            else None,
        }
        completed = 0
        with args.output.open("x", encoding="utf-8", errors="backslashreplace") as file:
            for index, case in enumerate(cases.values()):
                if index and args.pause_between > 0:
                    sleep(args.pause_between)
                line, useful = run_line(case, config, args.url)
                file.write(line + "\n")
                file.flush()
                completed += useful
        if not completed:
            parser.exit(
                1, "Ни один комплект не дал результата. Подробности в журнале.\n"
            )
    except (TypeError, ValueError, OSError, ImportError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
