import hashlib
import inspect
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from examples.semantic import evaluate, run, telemetry

CASE = {
    "id": "слепой-01",
    "application": ["Заявка на разработку."],
    "specification": ["Создать сайт и каталог.", "Передать макет.", "Подготовить акт."],
    "budget": ["На разработку выделено сто рублей."],
    "report": ["Сайт готов.", "Каталог готов.", "Макет не передан."],
}
LABELS = [
    {"source": "application:1", "status": "context", "evidence": []},
    {
        "source": "specification:1",
        "status": "supported",
        "evidence": ["report:1", "report:2"],
    },
    {"source": "specification:2", "status": "contradicted", "evidence": ["report:3"]},
    {"source": "specification:3", "status": "insufficient", "evidence": []},
]


def write(path, *rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def response(status, content, **fields):
    connection = MagicMock()
    answer = connection.getresponse.return_value.__enter__.return_value
    answer.status = status
    message = {
        "content": json.dumps(content),
        "reasoning_content": "не публиковать",
        **fields,
    }
    answer.read.return_value = json.dumps({"choices": [{"message": message}]}).encode()
    return connection


def has_classifier(agent):
    return hasattr(getattr(agent, "Cycle", None), "classification_request")


def tool_call(name, **args):
    return {"id": name, "function": {"name": name, "arguments": json.dumps(args)}}


def verify_answers(*rows):
    from auditor import agent

    if hasattr(getattr(agent, "Cycle", None), "proof_request"):
        return [
            {
                **row,
                "actual": "не публиковать",
                "evidence": [ref.replace("report:", "r") for ref in row["evidence"]],
            }
            for row in rows
        ]
    return [{f"t{i}": row for i, row in enumerate(rows, 1)}]


def reverse_answer(topic="t2", verdict="supported", links=("r1",), gap=""):
    return {
        "fact": "закрытый текст результата",
        "topic": topic,
        "gap": gap,
        "verdict": verdict,
        "evidence": list(links),
    }


def decisions(*verdicts, assessed=False):
    items = []
    for label, verdict in zip(LABELS, verdicts):
        item = {
            "source": label["source"],
            "verdict": verdict,
            "evidence": label["evidence"],
        }
        if assessed:
            item["assessment"] = {"covered": "supported", "context": "context"}.get(
                verdict, label["status"]
            )
        elif verdict == "covered":
            item["evidence_quote"] = "готов."
        items.append(item)
    return items


class BenchmarkTest(unittest.TestCase):
    def setUp(self):
        block = patch("http.client.HTTPConnection.connect", side_effect=AssertionError)
        block.start()
        self.addCleanup(block.stop)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.inputs, self.runs, self.gold = (
            root / name for name in ("вход", "прогон", "метки")
        )
        write(self.inputs, CASE)
        self.args = ["--inputs", str(self.inputs), "--output", str(self.runs)]
        self.qwen = [
            "--model",
            "модель",
            "--url",
            "http://127.0.0.1/v1",
            "--timeout",
            "7",
        ]

    def rows(self):
        return [
            json.loads(line)
            for line in self.runs.read_text(encoding="utf-8").splitlines()
        ]

    def simulate(self, comparisons):
        # Формат сохранённых журналов до появления телеметрии исходного голоса.
        items = [c for c in comparisons if "code" not in c]
        for item in items:
            if "assessment" in item:
                role, n = item["source"].split(":")
                item["source_quote"] = CASE[role][int(n) - 1]
                quotes = [
                    CASE["report"][int(r.split(":")[1]) - 1] for r in item["evidence"]
                ]
                item["evidence_quotes"] = quotes
                item["evidence_quote"] = quotes[0] if quotes else ""
        missing = sorted({x["source"] for x in LABELS} - {x["source"] for x in items})
        manual = sum(x["verdict"] == "manual" for x in items)
        execution = {
            "source": "qwen",
            "status": "partial" if missing else "complete",
            "model": "модель",
            "steps": 2,
            "tool_calls": 1,
        }
        coverage = {
            "semantic": {
                "required": len(LABELS),
                "processed": len(items),
                "manual": manual,
                "reviewed": len(items) - manual,
                "unreviewed": missing,
            }
        }
        write(
            self.runs,
            {
                "id": CASE["id"],
                "input_sha256": run.digest(CASE),
                "protocol": "semantic-v1",
                "auditor_sha256": "a" * 64,
                "mode": "qwen",
                "model": "модель",
                "timeout": 7,
                "request_timeout": 7,
                "calls": 2,
                "elapsed_s": 1,
                "result": {
                    "comparisons": comparisons,
                    "execution": execution,
                    "coverage": coverage,
                },
            },
        )
        write(self.gold, {"id": CASE["id"], "labels": LABELS})
        return self.rows()[0]

    def failed_run(self):
        with self.assertRaises(SystemExit) as failure, redirect_stderr(io.StringIO()):
            run.main(self.args + self.qwen)
        self.assertEqual(failure.exception.code, 1)

    def report(self, *extra):
        with redirect_stdout(io.StringIO()) as output:
            evaluate.main(
                [
                    "--inputs",
                    str(self.inputs),
                    "--gold",
                    str(self.gold),
                    "--runs",
                    str(self.runs),
                    *extra,
                ]
            )
        return json.loads(output.getvalue())

    def summary(self):
        return self.report()["runs"][0]

    def reject_record(self, row):
        write(self.runs, row)
        with (
            self.assertRaises(SystemExit) as failure,
            redirect_stderr(io.StringIO()) as errors,
        ):
            self.summary()
        self.assertEqual(failure.exception.code, 2)
        return errors.getvalue()

    def cycle(self, *answers, pages=False):
        from auditor import agent

        if not has_classifier(agent):
            self.skipTest("У старого агента нет классификации")
        case = dict(CASE, application=["Заявка"], specification=["Передать макет."])
        write(self.inputs, case)
        write(
            self.gold,
            {
                "id": case["id"],
                "labels": [LABELS[0], dict(LABELS[2], source="specification:1")],
            },
        )
        context = {"kind": "context", "obligation": ""}
        steps = [
            {"t1": context, "t2": {"kind": "task", "obligation": "Передать макет"}},
            {"t1": context},
            *answers,
        ]
        attempts = [
            a if isinstance(a, (Exception, MagicMock)) else response(200, a)
            for a in steps
        ]
        if pages:
            from auditor.qwen_reader import ReportReader

            pack = ReportReader.pack

            def small_page(reader, sources, queries, required, verify, fits):
                return pack(
                    reader,
                    sources,
                    queries,
                    required,
                    verify,
                    lambda rows: len(rows) <= 1 and fits(rows),
                )

            limit = patch.object(ReportReader, "pack", small_page)
            limit.start()
            self.addCleanup(limit.stop)
        with patch.object(agent, "HTTPConnection", side_effect=attempts):
            run.main(self.args + self.qwen)
        return self.rows()[0]

    def test_scoped_first_vote_survives_bad_evidence_and_retry(self):
        first = {
            "source": "specification:1",
            "verdict": "covered",
            "evidence": ["report:99"],
        }
        other = dict(first, source="application:1", evidence=["report:1"])
        retry = dict(first, verdict="conflict", evidence=["report:3"])
        row = self.cycle(
            {"items": [first, other]},
            {"items": [retry]},
            *verify_answers(
                {
                    "status": "contradicted",
                    "gap": "нет макета",
                    "evidence": ["report:3"],
                }
            ),
        )
        self.assertEqual(row["protocol"], "semantic-v4")
        self.assertEqual(row["out_of_scope"], [{"call": 3, "source": "application:1"}])
        self.assertEqual(
            row["proposals"][0], dict(first, call=3, evidence=[], invalid_evidence=1)
        )
        summary = self.summary()
        self.assertEqual(summary["initial"]["false_covered"]["contradicted"], 1)
        self.assertEqual(summary["initial"]["evidence"]["fp"], 1)
        self.assertEqual(summary["corrections"]["corrected"], 1)
        self.assertEqual(summary["paired"]["count"], 1)
        self.assertEqual(summary["paired"]["initial"]["verdict"]["macro_f1"], 0)
        self.assertEqual(summary["paired"]["final"]["verdict"]["macro_f1"], 1)
        self.assertEqual(summary["without_compare"]["rate"], 0.5)
        self.assertIs(summary["without_compare"]["sources"][0]["requested"], False)
        self.assertEqual(summary["classification"]["macro_f1"], 1)
        self.assertEqual(summary["issues"][0]["out_of_scope"], row["out_of_scope"])
        for field, value in [("source", "application:1"), ("call", 1), ("call", 5)]:
            altered = json.loads(json.dumps(row))
            altered["proposals"][0][field] = value
            write(self.runs, altered)
            with (
                self.subTest(field=field, value=value),
                self.assertRaises(SystemExit),
                redirect_stderr(io.StringIO()),
            ):
                self.summary()

    def test_compare_duplicate_cannot_hide_false_covered(self):
        item = {
            "source": "specification:1",
            "verdict": "duplicate",
            "evidence": ["report:3"],
        }
        retry = dict(item, verdict="covered")
        proof = {
            "status": "contradicted",
            "gap": "нет макета",
            "evidence": ["report:3"],
        }
        row = self.cycle({"items": [item]}, {"items": [retry]}, *verify_answers(proof))
        summary = self.summary()
        self.assertEqual(summary["initial"]["false_covered"]["contradicted"], 1)
        self.assertEqual(summary["paired"]["initial"]["verdict"]["macro_f1"], 0)
        self.assertEqual(summary["corrections"]["corrected"], 1)
        self.assertEqual(row["proposals"], [dict(retry, call=4)])
        self.assertEqual(row["invalid_proposals"], 1)
        row["proposals"].insert(0, dict(item, call=3))
        self.assertIn("duplicate", self.reject_record(row))
        row["protocol"] = "semantic-v3"
        row.pop("reverse_protocol")
        for request in row["requests"]:
            request.pop("schema_requested")
            request.pop("http_formats")
        row["invalid_proposals"] = 0
        self.assertIn("duplicate", self.reject_record(row))

    def test_reverse_scope_and_private_reply(self):
        class Request(list):
            def __init__(self, messages):
                super().__init__(messages)
                self.response_format = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "reverse",
                        "schema": {
                            "properties": {k: {} for k in reverse_answer()},
                            "required": list(reverse_answer()),
                            "additionalProperties": False,
                        },
                    },
                }

        data = {
            "report": {"r1": CASE["report"][0], "r3": CASE["report"][2]},
            "choices": {"t1": CASE["specification"][2], "t2": CASE["specification"][0]},
            "choice_fields": {"t1": ["скрыто"]},
        }
        messages = Request([{"role": "user", "content": json.dumps(data)}])
        record = {"agent_protocol": "cycle", "proposals": [], "undecoded_calls": []}

        def observe(answer):
            record["calls"] = len(record.get("requests", [])) + 1
            message = {"content": json.dumps(answer), "reasoning_content": "скрыто"}
            before = json.dumps(message)
            telemetry.observe_reply(
                record, run.documents(CASE), messages, message, ["json_schema"]
            )
            self.assertEqual(json.dumps(message), before)
            return record["requests"][-1]

        request = observe(reverse_answer(links=("r3", "r1")))
        self.assertEqual(request["stage"], "reverse")
        self.assertEqual(
            request["choices"], {"t1": ["specification:3"], "t2": ["specification:1"]}
        )
        self.assertEqual(request["report"], ["report:1", "report:3"])
        self.assertEqual(
            request["answer"],
            {
                "topic": "t2",
                "verdict": "supported",
                "gap": False,
                "evidence": ["report:3", "report:1"],
            },
        )
        self.assertTrue(observe(reverse_answer(gap="не публиковать"))["answer"]["gap"])
        shuffled = dict(reversed(list(reverse_answer().items())))
        self.assertEqual(
            observe(shuffled)["answer"], observe(reverse_answer())["answer"]
        )
        for invalid in (
            {"status": "supported", "actual": "есть", "gap": "", "evidence": ["r1"]},
            dict(reverse_answer(), extra=True),
            dict(reverse_answer(), fact=" "),
            dict(reverse_answer(), fact="я" * 1201),
            reverse_answer(gap="я" * 1201),
            reverse_answer("t3"),
            reverse_answer("none"),
            reverse_answer("none", "insufficient"),
            reverse_answer(links=("r2",)),
            reverse_answer(links=("r1", "r1")),
            reverse_answer(verdict="context"),
            reverse_answer(verdict="contradicted", links=()),
        ):
            with self.subTest(fields=list(invalid)):
                self.assertIsNone(observe(invalid)["answer"])
        for change in (
            {"choices": {"t2": "Нет такого исходного условия."}},
            {"report": {"r1": CASE["report"][1]}},
            {"source": CASE["specification"][0]},
            {"report_fields": {"r2": []}},
        ):
            with (
                self.subTest(change=change),
                patch.dict(messages[0], content=json.dumps({**data, **change})),
            ):
                self.assertTrue(observe(reverse_answer())["invalid_scope"])
        shape = messages.response_format["json_schema"]["schema"]
        with patch.dict(shape, properties={k: {} for k in shuffled}):
            self.assertTrue(observe(reverse_answer())["invalid_scope"])
        self.assertEqual(record["proposals"], [])
        for text in ("скрыто", "закрытый текст", "не публиковать", CASE["report"][0]):
            self.assertNotIn(text, str(record))

    def reverse_cycle(self, outcome, *, fallback=False):
        from auditor import agent

        if not hasattr(getattr(agent, "Cycle", None), "reverse_request"):
            self.skipTest("У старого агента нет обратной проверки")
        case = dict(
            CASE,
            application=["Передать макет."],
            specification=["Установить датчик."],
            report=["Макет оформлен.", "Макет передан."],
        )
        refs = ["application:1", "specification:1"]
        write(self.inputs, case)
        write(
            self.gold,
            {
                "id": case["id"],
                "labels": [
                    {
                        "source": refs[0],
                        "status": "supported",
                        "evidence": ["report:2"],
                    },
                    {"source": refs[1], "status": "insufficient", "evidence": []},
                ],
            },
        )
        tasks = {
            f"t{i}": {"kind": "task", "obligation": case[role][0]}
            for i, role in enumerate(("application", "specification"), 1)
        }
        items = [
            {"source": r, "verdict": "manual", "evidence": ["report:1", "report:2"]}
            for r in refs
        ]
        primary = response(
            200,
            {"actual": "макет", "status": "supported", "gap": "", "evidence": ["r1"]},
        )
        reverse = response(200, {})

        def payload(client):
            return json.loads(
                json.loads(client.request.call_args.args[2])["messages"][-1]["content"]
            )

        def reply(_limit):
            target = payload(primary)["source"]
            options = payload(reverse)["choices"]
            key = next(
                k for k, v in options.items() if (v == target) != (outcome == "other")
            )
            answer = reverse_answer(key, links=("r2",))
            if outcome == "none":
                answer = reverse_answer("none", "insufficient", ())
            elif outcome == "gap":
                answer["gap"] = "частный пробел"
            elif outcome == "contradicted":
                answer["verdict"] = "contradicted"
            elif outcome.startswith("duplicate_id") and (
                outcome == "duplicate_id" or reverse.request.call_count == 1
            ):
                answer["evidence"] = ["r2", "r2"]
            elif outcome == "invalid":
                answer = {
                    "actual": "лишнее",
                    "gap": "",
                    "status": "supported",
                    "evidence": ["r2"],
                }
            content = json.dumps(dict(reversed(list(answer.items()))))
            if outcome == "duplicate_key":
                content = '{"evidence":["r2"],' + content[1:]
            return json.dumps({"choices": [{"message": {"content": content}}]}).encode()

        reverse.getresponse.return_value.__enter__.return_value.read.side_effect = reply
        attempts = [response(200, tasks), response(200, {"items": items}), primary]
        if fallback:
            attempts.append(response(415, {}))
        attempts.extend(
            [
                TimeoutError() if outcome == "timeout" else reverse,
                response(
                    200,
                    {
                        "actual": "",
                        "status": "insufficient",
                        "gap": "нет",
                        "evidence": [],
                    },
                ),
            ]
        )
        if outcome.startswith("duplicate_id") and hasattr(agent.Cycle, "reverse_error"):
            attempts.insert(
                -1, TimeoutError() if outcome == "duplicate_id_timeout" else reverse
            )
        self.runs = self.runs.with_name(outcome)
        self.args[-1] = str(self.runs)
        with patch.object(agent, "HTTPConnection", side_effect=attempts):
            if outcome in ("timeout", "duplicate_id_timeout"):
                self.failed_run()
            else:
                run.main(self.args + self.qwen)
        row = self.rows()[0]
        self.assertEqual(row["requests"][3]["stage"], "reverse")
        self.assertTrue(row["reverse_protocol"])
        self.assertEqual(len(row["proposals"]), 2)
        self.assertNotIn("закрытый текст", str(row))
        self.assertNotIn("частный пробел", str(row))
        return row

    def test_reverse_supported_and_schema_fallback(self):
        row = self.reverse_cycle("target", fallback=True)
        self.assertEqual(row["requests"][3]["http_formats"], ["json_schema", None])
        summary = self.summary()
        self.assertEqual(summary["covered"]["tp"], 1)
        self.assertEqual(summary["initial"]["covered"]["tp"], 0)
        self.assertEqual(
            summary["verification"]["confusion"]["supported"]["supported"], 1
        )
        self.assertEqual(summary["reverse"]["matched"], 1)
        self.assertEqual(summary["calls"]["total"], 5)
        self.assertEqual(summary["http_attempts"]["total"], 6)
        self.assertEqual(summary["rejections"]["total"], 0)
        self.assertEqual(summary["corrections"]["after_recheck"], 1)
        self.assertEqual(summary["issues"], [])

    def test_reverse_mismatch_rejection_and_interruption(self):
        from auditor import agent

        if not hasattr(getattr(agent, "Cycle", None), "reverse_request"):
            self.skipTest("У старого агента нет обратной проверки")
        for outcome, counter in (
            ("other", "mismatch"),
            ("none", "none"),
            ("gap", "matched"),
            ("contradicted", "matched"),
            ("invalid", "rejected"),
            ("duplicate_key", "rejected"),
            ("timeout", "failed"),
        ):
            with self.subTest(outcome=outcome):
                row = self.reverse_cycle(outcome)
                summary = self.summary()
                self.assertEqual(summary["reverse"]["calls"], 1)
                self.assertEqual(summary["reverse"][counter], 1)
                self.assertEqual(
                    summary["rejections"]["total"], int(counter == "rejected")
                )
                self.assertEqual(summary["covered"]["tp"], 0)
                self.assertEqual(
                    summary["verification"]["confusion"]["supported"]["supported"], 1
                )
                if counter == "rejected":
                    self.assertIsNone(row["requests"][3]["answer"])
                    self.assertEqual(summary["cases"]["partial"], 1)
                    self.assertEqual(summary["rejected_responses"]["total"], 1)
                    self.assertEqual(summary["rejected_items"]["total"], 1)
                    self.assertEqual(summary["classification_rejections"]["total"], 0)
                    self.assertEqual(
                        row["rejections"],
                        [
                            {
                                "step": 4,
                                "action": "verify",
                                "phase": "reverse",
                                "status": "rejected",
                                "rejected": 1,
                            }
                        ],
                    )
                    self.assertNotIn("закрытый текст", str(summary))
                    event = next(
                        e
                        for e in row["result"]["execution"]["trace"]
                        if e.get("phase") == "reverse"
                    )
                    self.assertEqual(event["votes"], {})
                    with patch.dict(event, votes={"supported": 1}):
                        self.reject_record(row)
                    self.reject_record(dict(row, rejections=[]))
                    execution = row["result"]["execution"]
                    with (
                        patch.dict(execution, status="complete"),
                        patch.dict(execution["trace"][-1], status="complete"),
                    ):
                        self.reject_record(row)
                    self.assertEqual(
                        summary["issues"][0]["rejections"][0]["phase"], "reverse"
                    )
                if outcome == "other":
                    self.assertEqual(
                        row["requests"][3]["answer"]["evidence"], ["report:2"]
                    )
                    self.assertEqual(
                        summary["issues"][0]["reverse"][0]["outcome"], "mismatch"
                    )
                    trace = row["result"]["execution"]["trace"]
                    event = next(e for e in trace if e.get("phase") == "reverse")
                    if row["reverse_protocol"] == "selected":
                        self.assertEqual(event["evidence"], ["report:2"])
                        with patch.dict(event, evidence=["report:1"]):
                            self.reject_record(row)
                        with patch.dict(
                            row["requests"][3]["answer"], evidence=["report:1"]
                        ):
                            self.reject_record(row)
                    with patch.dict(event, blocks={}):
                        self.reject_record(row)

    def test_reverse_duplicate_evidence_retry(self):
        from auditor import agent

        repeated = self.reverse_cycle("duplicate_id")
        retries = int(hasattr(agent.Cycle, "reverse_error"))
        summary = self.summary()
        self.assertEqual(summary["cases"]["partial"], 1)
        self.assertEqual(summary["reverse"]["rejected"], 1 + retries)
        self.assertEqual(summary["reverse"]["duplicate_retries"], retries)
        self.assertEqual(summary["rejected_responses"]["total"], 1 + retries)
        self.assertEqual(summary["rejected_items"]["total"], 1 + retries)
        self.assertEqual(summary["rejections"]["total"], 1 + retries)
        self.assertEqual(summary["covered"]["tp"], 0)
        self.assertNotIn("закрытый текст", str(summary))
        for request in repeated["requests"][3 : 4 + retries]:
            self.assertIsNone(request["answer"])
            self.assertTrue(request["duplicate_evidence"])
        repeated["requests"][3 + retries].pop("duplicate_evidence")
        self.reject_record(repeated)
        if not retries:
            return
        recovered = self.reverse_cycle("duplicate_id_ok")
        summary = self.summary()
        self.assertEqual(summary["covered"]["tp"], 1)
        self.assertEqual(summary["cases"]["complete"], 1)
        self.assertEqual(summary["reverse"]["matched"], 1)
        self.assertEqual(summary["reverse"]["rejected"], 1)
        self.assertEqual(summary["reverse"]["duplicate_retries"], 1)
        self.assertEqual(summary["reverse"]["calls"], 2)
        self.assertEqual(summary["rejections"]["total"], 1)
        self.assertEqual(summary["calls"]["total"], 6)
        self.assertEqual(summary["http_attempts"]["total"], 6)
        first = recovered["requests"][3]
        self.assertEqual(
            first["scope_sha256"], recovered["requests"][4]["scope_sha256"]
        )
        trace = recovered["result"]["execution"]["trace"]
        retry = next(e for e in trace if e["step"] == 4 and e["action"] == "retry")
        with patch.dict(retry, focus="invalid_reverse"):
            self.reject_record(recovered)
        with patch.dict(first, duplicate_evidence=False):
            self.reject_record(recovered)
        recovered["requests"][3].pop("duplicate_evidence")
        self.reject_record(recovered)
        self.reverse_cycle("duplicate_id_timeout")
        summary = self.summary()
        self.assertEqual(summary["reverse"]["failed"], 1)
        self.assertEqual(summary["reverse"]["rejected"], 1)
        self.assertEqual(summary["coverage"]["predicted"], 0)

    def test_reverse_intermediate_trace_is_explicit(self):
        row = self.reverse_cycle("invalid")
        self.assertEqual(self.summary()["reverse"]["rejected"], 1)
        event = next(
            e
            for e in row["result"]["execution"]["trace"]
            if e.get("phase") == "reverse"
        )
        if row["reverse_protocol"] == "selected":
            self.assertEqual(event["evidence"], [])
            event["evidence"] = ["report:1"]
            self.reject_record(row)
            row["reverse_protocol"] = "review_refs"
            write(self.runs, row)
        summary = self.summary()
        self.assertEqual(summary["reverse"]["rejected"], 1)
        self.assertIn("reverse_selected_evidence", summary["unavailable"])

    def test_reverse_corrupt_request_proof_or_selection(self):
        row = self.reverse_cycle("target")
        self.assertEqual(self.summary()["covered"]["tp"], 1)
        request = row["requests"][3]
        answer = request["answer"]
        trace = row["result"]["execution"]["trace"]
        primary, event = [e for e in trace if e["action"] == "verify"][:2]
        other = next(k for k in request["choices"] if k != answer["topic"])
        for obj, change in (
            (row, {"protocol": "semantic-v3"}),
            (row, {"verify_per_source": False}),
            (row, {"reverse_protocol": False}),
            (request, {"stage": "verify"}),
            (request, {"schema_name": "verification"}),
            (request, {"scope_sha256": "0" * 64}),
            (request, {"choices": {other: ["specification:1"]}}),
            (request, {"report": ["report:2"]}),
            (request, {"answer": None}),
            (answer, {"topic": other}),
            (answer, {"topic": "none"}),
            (answer, {"gap": True}),
            (answer, {"evidence": ["report:1"]}),
            (answer, {"evidence": ["report:2", "report:1"]}),
            (answer, {"verdict": "insufficient"}),
            (event, {"phase": "verification"}),
            (event, {"sources": ["specification:1"]}),
            (event, {"focus": "другое"}),
            (primary, {"votes": {"insufficient": 1}}),
            (primary, {"evidence": ["report:2"]}),
            (row["requests"][2], {"sources": ["specification:1"]}),
            (row["requests"][2], {"report": ["report:2"]}),
            (request, {"http_formats": [None], "schema_requested": False}),
            (primary, {"supported": 1}),
            (row, {"call_errors": [{"call": 4, "error": "InvalidReply"}]}),
        ):
            with self.subTest(change=change), patch.dict(obj, change):
                self.reject_record(row)
        event.pop("phase")
        self.reject_record(row)
        row["requests"][3] = dict(row["requests"][2])
        self.reject_record(row)

    def test_single_comparison_first_vote_and_verification(self):
        from auditor import agent

        if not has_classifier(agent):
            self.skipTest("У старого агента нет классификации")
        from auditor import qwen_cycle

        item = {
            "source": "specification:1",
            "verdict": "covered",
            "evidence": ["report:3"],
        }
        proof = {
            "status": "contradicted",
            "gap": "нет макета",
            "evidence": ["report:3"],
        }
        supported = callable(getattr(qwen_cycle, "single_comparison", None))
        retry = dict(item, verdict="conflict")
        answers = [item] if supported else [item, {"items": [retry]}]
        row = self.cycle(*answers, *verify_answers(proof))
        self.assertEqual(
            row["proposals"], [dict(item, call=3) if supported else dict(retry, call=4)]
        )
        self.assertEqual(row["undecoded_calls"], [] if supported else [3])
        self.assertEqual(row["format_repairs"], [])
        self.assertEqual(row["invalid_proposals"], 0)
        summary = self.summary()
        self.assertEqual(summary["paired"]["count"], 1)
        self.assertEqual(
            summary["initial"]["false_covered"]["contradicted"], int(supported)
        )
        self.assertEqual(summary["corrections"]["corrected"], int(supported))
        self.assertEqual(summary["rejections"]["total"], int(not supported))

    def test_single_comparison_scope_and_legacy_cycle(self):
        from auditor import agent

        if not has_classifier(agent):
            self.skipTest("У старого агента нет классификации")
        from auditor import qwen_cycle

        docs = run.documents(CASE)
        item = {
            "source": "specification:1",
            "verdict": "covered",
            "evidence": ["report:1"],
        }
        sources = [{"id": item["source"]}]
        scope = {"sources": sources, "report": [{"id": "report:1"}]}

        def observe(data=item, request=scope, **fields):
            record = {
                "agent_protocol": "cycle",
                "calls": 1,
                "proposals": [],
                "invalid_proposals": 0,
                "undecoded_calls": [],
                "format_repairs": [],
                "preliminary_steps": [],
                "out_of_scope": [],
            }
            messages = [{"role": "user", "content": json.dumps(request)}]
            reply = {"content": json.dumps(data), **fields}
            original = json.dumps(reply)
            telemetry.observe_reply(record, docs, messages, reply)
            self.assertEqual(json.dumps(reply), original)
            return record

        with patch.dict(qwen_cycle.__dict__):
            qwen_cycle.__dict__.pop("single_comparison", None)
            legacy = observe()
            self.assertEqual(legacy["proposals"], [])
            self.assertEqual(legacy["undecoded_calls"], [1])
            self.assertEqual(
                observe({"items": [item]})["proposals"], [dict(item, call=1)]
            )

        for data in (
            dict(item, source="application:1"),
            dict(item, action="compare"),
            dict(item, verdict="duplicate"),
            dict(item, evidence=json.dumps(item["evidence"])),
            dict(item, evidence=[1]),
            {"source": item["source"], "verdict": "covered"},
        ):
            with self.subTest(data=data):
                self.assertEqual(observe(data)["proposals"], [])
        for calls in (None, [], [tool_call("compare", **item)]):
            with self.subTest(calls=calls):
                self.assertEqual(observe(tool_calls=calls)["proposals"], [])
        self.assertEqual(
            observe(content=" " * 24000 + json.dumps(item))["proposals"], []
        )
        for request in (
            dict(scope, sources=[*sources, {"id": "application:1"}]),
            {"sources": sources},
            {"parts": []},
            {},
        ):
            with self.subTest(request=request):
                self.assertEqual(observe(request=request)["proposals"], [])
        if callable(getattr(qwen_cycle, "single_comparison", None)):
            bad = dict(item, evidence=["report:1", "report:2"])
            self.assertEqual(
                observe(bad)["proposals"], [dict(item, call=1, invalid_evidence=1)]
            )

    def test_compare_json_object_fallback_preserves_stage_and_vote(self):
        from auditor import agent

        if (
            not hasattr(agent, "ReviewRequest")
            or "stage" not in inspect.signature(agent.ReviewRequest).parameters
        ):
            self.skipTest("У старого агента нет формата json_object для compare")
        item = {
            "source": "specification:1",
            "verdict": "covered",
            "evidence": ["report:3"],
        }
        compare = response(415, {})
        retry = response(200, {"items": [item]})
        verify = response(
            200,
            {
                "actual": "не передан",
                "gap": "нет макета",
                "status": "contradicted",
                "evidence": ["r3"],
            },
        )
        row = self.cycle(compare, retry, verify)
        payloads = [
            json.loads(c.request.call_args.args[2]) for c in (compare, retry, verify)
        ]
        self.assertEqual(payloads[0]["response_format"], {"type": "json_object"})
        self.assertNotIn("response_format", payloads[1])
        self.assertEqual(payloads[0]["messages"], payloads[1]["messages"])
        self.assertEqual(row["requests"][2]["stage"], "compare")
        self.assertEqual(row["proposals"], [dict(item, call=3)])
        summary = self.summary()
        self.assertEqual(summary["http_attempts"]["total"], 5)
        self.assertEqual(summary["calls"]["total"], 4)
        self.assertEqual(summary["classification_calls"]["total"], 2)
        self.assertEqual(summary["initial"]["false_covered"]["contradicted"], 1)
        self.assertEqual(summary["rejections"]["total"], 0)
        self.assertEqual(row["requests"][2]["http_formats"], ["json_object", None])
        self.assertEqual(
            row["requests"][3]["http_formats"],
            [payloads[2].get("response_format", {}).get("type")],
        )
        for invalid in (
            [None, None],
            ["json_schema", None],
            ["json_object", "json_object"],
        ):
            row["requests"][2]["http_formats"] = invalid
            with self.subTest(formats=invalid):
                self.reject_record(row)
        row["requests"][2].pop("http_formats")
        self.reject_record(row)

    def test_independent_format_fallbacks_per_case(self):
        from auditor import agent

        if (
            not hasattr(agent, "ReviewRequest")
            or "stage" not in inspect.signature(agent.ReviewRequest).parameters
        ):
            self.skipTest("У старого агента нет формата json_object для compare")
        case = dict(
            CASE, application=["Передать макет."], specification=["Подготовить акт."]
        )
        cases = [case, dict(case, id="второй")]
        labels = [
            dict(LABELS[2], source="application:1"),
            dict(LABELS[3], source="specification:1"),
        ]
        write(self.inputs, *cases)
        write(self.gold, *({"id": c["id"], "labels": labels} for c in cases))
        tasks = {
            k: {"kind": "task", "obligation": "проверить условие"} for k in ("t1", "t2")
        }
        answers: list[dict] = [tasks]
        for label in labels:
            item = {"source": label["source"], "verdict": "missing", "evidence": []}
            answers.append({"items": [item]})
            answers.append(
                {
                    "actual": "",
                    "gap": "нет результата",
                    "status": label["status"],
                    "evidence": ["r3"] if label["evidence"] else [],
                }
            )

        # По одному требованию на compare, чтобы повторно увидеть оба формата
        # после отключения. Во втором комплекте первой отклоняется другая схема.
        attempts = []
        for declined in ({0: 400, 1: 422}, {1: 415, 2: 501}):
            for step, answer in enumerate(answers):
                if step in declined:
                    attempts.append(response(declined[step], {}))
                attempts.append(response(200, answer))
        with patch.object(agent, "HTTPConnection", side_effect=attempts):
            run.main(self.args + self.qwen)
        rows = self.rows()
        self.assertEqual(
            [[req["http_formats"] for req in row["requests"]] for row in rows],
            [
                [["json_schema", None], ["json_object", None], [None], [None], [None]],
                [
                    ["json_schema"],
                    ["json_object", None],
                    ["json_schema", None],
                    [None],
                    [None],
                ],
            ],
        )
        summary = self.summary()
        self.assertEqual(summary["cases"]["complete"], 2)
        self.assertEqual(summary["steps"]["total"], 10)
        self.assertEqual(summary["calls"]["total"], 10)
        self.assertEqual(summary["http_attempts"]["total"], 14)
        self.assertEqual(summary["initial"]["coverage"]["predicted"], 4)

        # Оставляем ровно два повтора и те же суммарные счётчики.
        for keep, repeat in ((0, 2), (1, 3)):
            row = json.loads(json.dumps(rows[0]))
            requests = row["requests"]
            removed = requests[1 - keep]
            removed["http_formats"].pop()
            removed["http_attempts"] = 1
            requests[repeat].update(
                http_formats=requests[keep]["http_formats"],
                http_attempts=2,
                schema_requested=requests[keep]["schema_requested"],
            )
            with self.subTest(repeated=requests[keep]["http_formats"][0]):
                self.reject_record(row)
        for row in rows:
            for request in row["requests"]:
                if request["http_formats"] == ["json_schema", None]:
                    request.pop("http_formats")
            with self.subTest(missing_proof=row["id"]):
                self.reject_record(row)

    def test_two_rejected_duplicates_leave_initial_unanswered(self):
        duplicate = {
            "items": [
                {"source": "specification:1", "verdict": "duplicate", "evidence": []}
            ]
        }
        row = self.cycle(duplicate, duplicate)
        summary = self.summary()
        self.assertEqual(row["proposals"], [])
        self.assertEqual(row["invalid_proposals"], 2)
        self.assertEqual(
            summary["initial"]["verdict"]["confusion"]["manual"]["unanswered"], 1
        )
        self.assertEqual(summary["paired"]["count"], 0)
        self.assertEqual(summary["rejected_responses"]["total"], 2)

    def test_request_page_limits_links_and_ambiguous_first_vote(self):
        first = {
            "source": "specification:1",
            "verdict": "covered",
            "evidence": ["report:1"],
        }
        row = self.cycle(
            {"items": [first, first]}, {"items": [first]}, TimeoutError(), pages=True
        )
        self.assertEqual(row["proposals"][0]["invalid_evidence"], 1)
        summary = self.summary()
        self.assertEqual(summary["initial"]["coverage"]["predicted"], 0)
        self.assertEqual(summary["issues"][0]["ambiguous_sources"], ["specification:1"])
        self.assertEqual(summary["paired"]["count"], 0)
        self.assertIsNone(summary["paired"]["initial"])
        row["proposals"][0]["evidence"] = ["report:1"]
        write(self.runs, row)
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            self.summary()

    def test_timeout_on_next_page_is_provisional(self):
        item = {
            "source": "specification:1",
            "verdict": "covered",
            "evidence": ["report:3"],
        }
        row = self.cycle({"items": [item]}, TimeoutError(), pages=True)
        summary = self.summary()
        self.assertEqual(summary["initial"]["coverage"]["predicted"], 1)
        self.assertEqual(summary["coverage"]["predicted"], 1)
        self.assertEqual(summary["issues"][0]["pending_sources"], ["specification:1"])
        self.assertEqual(summary["issues"][0]["unchecked"], ["report:1", "report:2"])
        self.assertEqual(
            row["result"]["coverage"]["semantic"]["unreviewed"], ["specification:1"]
        )
        self.assertEqual(
            summary["rule_comparisons"],
            sum("code" in item for item in row["result"]["comparisons"]),
        )
        trace = row["result"]["execution"]["trace"]
        event = next(e for e in trace if e["action"] == "compare")
        event["provisional"][0]["source"] = "application:1"
        write(self.runs, row)
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            self.summary()

    def test_completed_paging_drops_pending_state(self):
        first = {
            "source": "specification:1",
            "verdict": "conflict",
            "evidence": ["report:3"],
        }
        missing = dict(first, verdict="missing", evidence=[])
        self.cycle(
            {"items": [first]},
            {"items": [missing]},
            {"items": [missing]},
            *verify_answers(
                {
                    "status": "contradicted",
                    "gap": "нет макета",
                    "evidence": ["report:3"],
                }
            ),
            pages=True,
        )
        summary = self.summary()
        self.assertEqual(summary["cases"]["complete"], 1)
        self.assertEqual(summary["coverage"]["unanswered"], 0)
        self.assertEqual(summary["paired"]["count"], 1)
        self.assertEqual(summary["issues"], [])

    def test_classification_rejections_survive_complete_audit(self):
        from auditor import agent

        if not has_classifier(agent):
            self.skipTest("У старого агента нет классификации")
        case = dict(CASE, application=["Заявка"], specification=["Общие положения"])
        write(self.inputs, case)
        refs = ["application:1", "specification:1"]
        write(
            self.gold,
            {"id": case["id"], "labels": [dict(LABELS[0], source=ref) for ref in refs]},
        )
        items = [{"source": ref, "verdict": "context", "evidence": []} for ref in refs]
        verify = {"evidence": [], "status": "context", "gap": ""}
        replies = [
            response(200, data)
            for data in ({}, {}, {"items": items}, *verify_answers(verify, verify))
        ]
        with patch.object(agent, "HTTPConnection", side_effect=replies):
            run.main(self.args + self.qwen)
        summary = self.summary()
        self.assertEqual(summary["cases"]["complete"], 1)
        self.assertEqual(summary["classification_calls"]["total"], 2)
        self.assertEqual(summary["classification_rejections"]["total"], 2)
        self.assertEqual(summary["classification_rejected_responses"]["total"], 2)
        self.assertEqual(summary["classification_rejected_items"]["total"], 4)
        self.assertEqual(
            summary["classification"]["confusion"]["context"]["unanswered"], 2
        )
        self.assertEqual(summary["rejections"]["total"], 0)
        self.assertEqual(
            [e["step"] for e in summary["issues"][0]["classification_rejections"]],
            [1, 2],
        )

    def test_single_source_verification_counts_steps_without_extra_votes(self):
        from auditor import agent

        if not hasattr(getattr(agent, "Cycle", None), "proof_request"):
            self.skipTest("У старого агента нет отдельных запросов verify")
        case = dict(
            CASE, application=["Передать макет."], specification=["Подготовить акт."]
        )
        write(self.inputs, case)
        refs = ["application:1", "specification:1"]
        write(
            self.gold,
            {
                "id": case["id"],
                "labels": [
                    dict(LABELS[2], source=refs[0]),
                    dict(LABELS[3], source=refs[1]),
                ],
            },
        )
        tasks = {
            k: {"kind": "task", "obligation": "проверить условие"} for k in ("t1", "t2")
        }
        items = [{"source": ref, "verdict": "missing", "evidence": []} for ref in refs]
        attempts = [
            response(200, tasks),
            response(200, {"items": items}),
            response(400, {}),
            response(
                200,
                {
                    "actual": "скрыто",
                    "gap": "нет макета",
                    "status": "contradicted",
                    "evidence": ["r3"],
                },
            ),
            response(
                200,
                {
                    "actual": "",
                    "gap": "нет акта",
                    "status": "insufficient",
                    "evidence": [],
                },
            ),
        ]
        with (
            patch.object(agent.Qwen, "classify_sources", None, create=True),
            patch.object(agent, "HTTPConnection", side_effect=attempts),
        ):
            run.main(self.args + self.qwen)
        row = self.rows()[0]
        payloads = [json.loads(c.request.call_args.args[2]) for c in attempts]
        schema = payloads[2]["response_format"]["json_schema"]["schema"]
        self.assertEqual(
            set(schema["required"]), {"actual", "gap", "status", "evidence"}
        )
        self.assertNotIn("response_format", payloads[3])
        self.assertEqual(payloads[2]["messages"], payloads[3]["messages"])
        self.assertTrue(row["classify_sources"])
        self.assertTrue(row["verify_per_source"])
        self.assertEqual(
            [r["stage"] for r in row["requests"]],
            ["classify", "compare", "verify", "verify"],
        )
        self.assertEqual(row["proposals"], [dict(item, call=2) for item in items])
        self.assertNotIn("скрыто", str(row))
        self.assertEqual(row["undecoded_calls"], [])
        summary = self.summary()
        self.assertEqual(summary["steps"]["total"], 4)
        self.assertEqual(summary["calls"]["total"], 4)
        self.assertEqual(summary["http_attempts"]["total"], 5)
        self.assertEqual(summary["classification_calls"]["total"], 1)
        self.assertEqual(summary["rejections"]["total"], 0)
        self.assertEqual(summary["initial"]["coverage"]["predicted"], 2)
        self.assertEqual(summary["assessment"]["macro_f1"], 1)
        self.assertEqual(summary["issues"], [])
        trace = row["result"]["execution"]["trace"]
        proofs = [e for e in trace if e["action"] == "verify"]
        self.assertEqual(
            [(e["step"], e["sources"]) for e in proofs], [(3, refs[:1]), (4, refs[1:])]
        )
        for invalid in [[], refs, refs[1:]]:
            proofs[0]["sources"] = invalid
            write(self.runs, row)
            with (
                self.subTest(sources=invalid),
                self.assertRaises(SystemExit),
                redirect_stderr(io.StringIO()),
            ):
                self.summary()

        proofs[0]["sources"] = refs[:1]
        for action in ("classify", "verify"):
            row["result"]["execution"]["trace"] = [
                event for event in trace if event["action"] != action
            ]
            write(self.runs, row)
            with (
                self.subTest(missing=action),
                self.assertRaises(SystemExit),
                redirect_stderr(io.StringIO()),
            ):
                self.summary()

    def test_verify_retry_keeps_first_compare_and_rejection_step(self):
        from auditor import agent

        if not hasattr(getattr(agent, "Cycle", None), "proof_request"):
            self.skipTest("У старого агента нет отдельных запросов verify")
        item = {"source": "specification:1", "verdict": "missing", "evidence": []}
        proof = {
            "actual": "не передан",
            "gap": "нет макета",
            "status": "contradicted",
            "evidence": ["r3"],
        }
        row = self.cycle({"items": [item]}, dict(proof, evidence=[]), proof)
        summary = self.summary()
        self.assertEqual(row["proposals"], [dict(item, call=3)])
        self.assertEqual(summary["steps"]["total"], 5)
        self.assertEqual(summary["rejected_responses"]["total"], 1)
        self.assertEqual(summary["issues"][0]["rejections"][0]["step"], 4)
        self.assertEqual(summary["paired"]["count"], 1)
        trace = row["result"]["execution"]["trace"]
        last = [e for e in trace if e["action"] == "verify"][-1]
        for change in (
            {"votes": {"supported": 1}},
            {"votes": {"contradicted": True}},
            {"blocks": {"unlinked": 1}},
            {"evidence": ["report:2"]},
            {"contradicted": 0},
            {"insufficient": 1},
            {"status": "rejected", "rejected": 1},
        ):
            with self.subTest(change=change), patch.dict(last, change):
                self.reject_record(
                    dict(row, rejections=telemetry.rejection_events(trace))
                )
        row["requests"][-1]["report"] = ["report:1"]
        self.reject_record(row)

    def test_unlinked_conflict_can_finish_manual_after_rejected_proofs(self):
        from auditor import agent

        if not hasattr(getattr(agent, "Cycle", None), "proof_request"):
            self.skipTest("У старого агента нет отдельных запросов verify")
        item = {
            "source": "specification:1",
            "verdict": "conflict",
            "evidence": ["report:3"],
        }
        unlinked = {
            "actual": "",
            "gap": "нет макета",
            "status": "contradicted",
            "evidence": [],
        }
        row = self.cycle({"items": [item]}, unlinked, unlinked)
        summary = self.summary()
        self.assertEqual(summary["cases"]["complete"], 1)
        self.assertEqual(summary["rejections"]["total"], 2)
        self.assertEqual(summary["verdict"]["confusion"]["manual"]["manual"], 1)
        self.assertEqual(
            summary["assessment"]["confusion"]["contradicted"]["insufficient"], 1
        )
        decision = next(
            c
            for c in row["result"]["comparisons"]
            if "code" not in c and c["source"] == item["source"]
        )
        self.assertEqual(decision["evidence"], item["evidence"])
        decision["assessment"] = "contradicted"
        self.reject_record(row)

    def test_denial_found_by_auditor_can_extend_verify_evidence(self):
        from auditor import agent

        if not hasattr(getattr(agent, "Cycle", None), "proof_request"):
            self.skipTest("У старого агента нет отдельных запросов verify")
        missing = {"source": "specification:1", "verdict": "missing", "evidence": []}
        candidate = dict(missing, verdict="covered", evidence=["report:1"])
        row = self.cycle(
            {"items": [missing]},
            {"items": [candidate]},
            {"items": [missing]},
            {"actual": "готово", "gap": "", "status": "supported", "evidence": ["r1"]},
            pages=True,
        )
        last = next(
            e for e in row["result"]["execution"]["trace"] if e["action"] == "verify"
        )
        self.assertEqual(last["votes"], {"supported": 1})
        self.assertEqual(last["blocks"], {"denied": 1})
        self.assertEqual(last["evidence"], ["report:1", "report:3"])
        self.assertEqual(row["requests"][-1]["report"], ["report:1"])
        self.assertEqual(self.summary()["assessment"]["macro_f1"], 1)
        row["requests"][-1]["report"] = ["report:3"]
        self.reject_record(row)

    def test_covered_requires_successful_final_proof_for_its_source(self):
        from auditor import agent

        if not hasattr(getattr(agent, "Cycle", None), "proof_request"):
            self.skipTest("У старого агента нет отдельных запросов verify")
        case = dict(
            CASE,
            application=["Передать макет."],
            specification=["Установить датчик."],
            report=["Макет передан.", "Датчик установлен."],
        )
        refs = ["application:1", "specification:1"]
        items = [
            {"source": ref, "verdict": "covered", "evidence": [f"report:{i}"]}
            for i, ref in enumerate(refs, 1)
        ]
        labels = [
            {
                "source": item["source"],
                "status": "supported",
                "evidence": item["evidence"],
            }
            for item in items
        ]
        write(self.inputs, case)
        write(self.gold, {"id": case["id"], "labels": labels})
        tasks = {
            k: {"kind": "task", "obligation": "проверить условие"} for k in ("t1", "t2")
        }
        proofs = [
            {"actual": text, "gap": "", "status": "supported", "evidence": [f"r{i}"]}
            for i, text in enumerate(case["report"], 1)
        ]
        replies = [response(200, data) for data in (tasks, {"items": items}, *proofs)]
        # При отказе на первом verify успешный повтор всё ещё подтверждает работу.
        bad_reply = response(200, {})
        bad_reply.getresponse.return_value.__enter__.return_value.read.return_value = (
            b"{}"
        )
        replies.insert(2, bad_reply)
        with patch.object(agent, "HTTPConnection", side_effect=replies):
            run.main(self.args + self.qwen)
        original = self.rows()[0]
        self.assertEqual(
            original["call_errors"], [{"call": 3, "error": "InvalidReply"}]
        )
        self.assertEqual(self.summary()["covered"]["tp"], 2)
        with patch.dict(original["call_errors"][0], error="InvalidReply: скрыто"):
            self.assertNotIn("скрыто", self.reject_record(original))
        previous = json.loads(json.dumps(original))
        previous["protocol"] = "semantic-v3"
        previous.pop("reverse_protocol")
        for request in previous["requests"]:
            request.pop("schema_requested")
            request.pop("http_formats", None)
            if request["stage"] == "verify":
                request.pop("sources")
                request.pop("report")
        write(self.runs, previous)
        old = self.summary()
        self.assertEqual(old["covered"]["tp"], 2)
        self.assertIsNone(old["reverse"])
        self.assertIsNone(old["verification"])
        self.assertIn("reverse", old["unavailable"])
        for defect in (
            "no_attempt",
            "error",
            "rejected",
            "wrong_evidence",
            "wrong_status",
            "undecoded",
            "wrong_vote",
            "conflicting_status",
            "swapped_requests",
            "hidden_evidence",
            "source",
        ):
            with self.subTest(defect=defect):
                row = json.loads(json.dumps(original))
                trace = row["result"]["execution"]["trace"]
                proof = [event for event in trace if event["action"] == "verify"][-1]
                step = proof["step"]
                if defect == "no_attempt":
                    row["requests"][step - 1]["http_attempts"] = 0
                    row["requests"][step - 1].update(
                        http_formats=[], schema_requested=False
                    )
                    row["http_attempts"] -= 1
                elif defect == "error":
                    row["call_errors"].append({"call": step, "error": "InvalidReply"})
                elif defect == "rejected":
                    proof.update(status="rejected", rejected=1)
                    row["rejections"] = telemetry.rejection_events(trace)
                elif defect == "wrong_evidence":
                    proof["evidence"] = ["report:1"]
                elif defect == "wrong_status":
                    proof.pop("supported")
                    proof["insufficient"] = 1
                elif defect == "undecoded":
                    row["undecoded_calls"] = [step]
                elif defect == "wrong_vote":
                    proof["votes"] = {"insufficient": 1}
                elif defect == "conflicting_status":
                    proof["contradicted"] = 1
                elif defect == "swapped_requests":
                    requests = row["requests"]
                    requests[-2], requests[-1] = requests[-1], requests[-2]
                elif defect == "hidden_evidence":
                    row["requests"][step - 1]["report"] = ["report:1"]
                else:
                    proof["sources"] = [refs[0]]
                self.reject_record(row)

    def test_native_decodes_serialized_item_end_to_end(self):
        from auditor import agent

        item = {
            "source": "specification:2",
            "verdict": "covered",
            "evidence": '["report:3"]',
        }
        reads = [
            tool_call("read_document", document=role)
            for role in ("specification", "report")
        ]
        compare = [tool_call("compare", items=[json.dumps(item)])]
        attempts = [
            response(200, {}, tool_calls=reads),
            response(200, {}, tool_calls=compare),
            response(503, {}),
        ]
        with patch.object(agent, "HTTPConnection", side_effect=attempts):
            run.main(self.args + self.qwen)
        write(self.gold, {"id": CASE["id"], "labels": LABELS})
        summary = self.summary()
        self.assertEqual(summary["initial"]["false_covered"]["contradicted"], 1)
        self.assertEqual(summary["initial"]["evidence"]["tp"], 1)
        self.assertEqual(summary["paired"]["count"], 1)
        self.assertEqual(summary["without_compare"]["count"], 3)
        self.assertEqual(len(summary["issues"][0]["format_repairs"]), 2)

    def test_schema_retry_to_native_then_http_failure(self):
        from auditor import agent

        if not has_classifier(agent):
            self.skipTest("У старого агента нет схемы классификации")
        reads = [tool_call("read_document", document="report")]
        attempts = [
            response(400, {}),
            response(200, {}, tool_calls=reads),
            response(503, {}),
        ]
        with patch.object(agent, "HTTPConnection", side_effect=attempts):
            self.failed_run()
        write(self.gold, {"id": CASE["id"], "labels": LABELS})
        summary = self.summary()
        self.assertEqual(summary["cases"]["partial"], 1)
        self.assertEqual(summary["calls"]["total"], 2)
        self.assertEqual(summary["http_attempts"]["total"], 3)
        self.assertEqual(summary["issues"][0]["call_errors"][0]["call"], 2)
        row = self.rows()[0]
        self.assertEqual(row["requests"][0]["stage"], "native")
        self.assertTrue(row["requests"][0]["schema_requested"])
        row["protocol"] = "semantic-v3"
        row.pop("reverse_protocol")
        for request in row["requests"]:
            request.pop("http_formats")
        write(self.runs, row)
        self.assertEqual(self.summary()["http_attempts"]["total"], 3)
        row["requests"][0].pop("schema_requested")
        self.assertIn("schema_requested", self.reject_record(row))
        for request in row["requests"][1:]:
            request.pop("schema_requested")
        self.assertIn("schema_requested", self.reject_record(row))

    def test_native_duplicate_after_reading_all_documents(self):
        from auditor import agent

        reads = [
            tool_call("read_document", document=role) for role in CASE if role != "id"
        ]
        items = [
            {"source": source["source"], "verdict": "duplicate", "evidence": []}
            for source in LABELS
        ]
        actions = [
            tool_call("search_document", document="report", queries=["макет"]),
            tool_call("compare", items=items),
        ]
        attempts = [
            response(200, {}, tool_calls=reads),
            response(200, {}, tool_calls=actions),
        ]
        if has_classifier(agent):
            attempts.insert(0, response(422, {}))
        with patch.object(agent, "HTTPConnection", side_effect=attempts):
            run.main(self.args + self.qwen)
        write(self.gold, {"id": CASE["id"], "labels": LABELS})
        summary = self.summary()
        self.assertEqual(summary["cases"]["complete"], 1)
        self.assertEqual(summary["http_attempts"]["total"], len(attempts))
        self.assertEqual(summary["initial"]["coverage"]["predicted"], len(items))
        row = self.rows()[0]
        self.assertEqual(row["proposals"], [dict(item, call=2) for item in items])
        row["requests"][1].update(http_attempts=2, schema_requested=True)
        row["http_attempts"] += 1
        self.reject_record(row)

    def test_old_incomplete_read_does_not_confirm_work(self):
        row = self.simulate(
            decisions("context", "covered", "manual", "manual", assessed=True)
        )
        execution = row["result"]["execution"]
        execution.update(
            status="partial",
            report_coverage={
                "indexed": 3,
                "read": 2,
                "checked": 2,
                "unchecked": ["report:3"],
            },
        )
        write(self.runs, row)
        summary = self.summary()
        self.assertEqual(summary["covered"]["tp"], 0)
        self.assertGreater(summary["coverage"]["unanswered"], 0)
        self.assertEqual(summary["rule_comparisons"], 0)
        self.assertEqual(summary["issues"][0]["unchecked"], ["report:3"])
        execution["trace"] = [
            {
                "step": 1,
                "action": "read",
                "status": "next",
                "sources": ["specification:1"],
            },
            {"step": 2, "action": "finish", "status": "partial"},
        ]
        write(self.runs, row)
        self.assertEqual(self.summary()["coverage"]["unanswered"], 1)
        execution["trace"].insert(
            0,
            {
                "step": 1,
                "action": "compare",
                "status": "accepted",
                "sources": ["specification:1"],
                "remaining_pages": 1,
                "provisional": [
                    {"source": "specification:1", "checked": 2, "verdict": "covered"}
                ],
            },
        )
        write(self.runs, row)
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            self.summary()

    def test_legacy_progress_rejections_do_not_require_step(self):
        rejection = {"name": "compare", "status": "partial"}
        for cycle in (False, True):
            with self.subTest(cycle=cycle):
                row = self.simulate(
                    decisions("context", "covered", "manual", "manual", assessed=cycle)
                )
                before = self.summary()
                write(self.runs, dict(row, rejections=[rejection]))
                after = self.summary()
                for key in (
                    "coverage",
                    "verdict",
                    "assessment",
                    "evidence",
                    "steps",
                    "calls",
                ):
                    self.assertEqual(after[key], before[key])
                self.assertEqual(after["issues"][0]["progress_rejections"], [rejection])
                self.assertIsNone(after["rejected_responses"])
                self.assertIn("rejections", after["unavailable"])
                write(self.runs, dict(row, rejections=[dict(rejection, step=-1)]))
                self.assertEqual(self.summary()["issues"], after["issues"])

        row["result"]["execution"]["trace"] = [
            {"step": 1, "action": "compare", "status": "partial", "rejected": 1},
            {"step": 2, "action": "finish", "status": "complete"},
        ]
        write(self.runs, dict(row, rejections=[rejection, rejection]))
        summary = self.summary()
        self.assertEqual(summary["rejections"]["total"], 1)
        self.assertEqual(summary["rejected_responses"]["total"], 1)
        self.assertNotIn("progress_rejections", summary["issues"][0])

    def test_legacy_invalid_reply_allows_retry_without_private_message(self):
        row = self.simulate(
            decisions("context", "covered", "manual", "manual", assessed=True)
        )
        execution = row["result"]["execution"]
        row["calls"] = execution["steps"] = 3
        execution["trace"] = [
            {"step": 2, "action": "retry", "status": "rejected"},
            {"step": 3, "action": "finish", "status": "complete"},
        ]
        detail = "Ответ обрезан: непубличный фрагмент."
        error = {"call": 2, "error": f"InvalidReply: {detail}"}
        row["call_errors"] = [error]
        write(self.runs, row)
        summary = self.summary()
        self.assertEqual(summary["covered"]["tp"], 1)
        self.assertEqual(summary["rejections"]["total"], 1)
        self.assertEqual(
            summary["issues"][0]["call_errors"], [{"call": 2, "error": "InvalidReply"}]
        )
        self.assertNotIn(detail, str(summary))
        for name in (
            "OtherInvalidReply",
            "InvalidReplyError",
            "TimeoutError: InvalidReply",
        ):
            with self.subTest(name=name):
                error["error"] = f"{name}: {detail}"
                self.assertNotIn(detail, self.reject_record(row))

    def test_legacy_missing_quote_with_scope(self):
        row = self.simulate(decisions("context", "manual", "manual", "manual"))
        item = row["result"]["comparisons"][1]
        item.update(
            scope={"document": "report", "fragments": 3, "pages": 0},
            evidence_quote="Сайт готов.",
        )
        for protocol in ("semantic-v1", "semantic-v2"):
            if protocol == "semantic-v2":
                row.update(
                    protocol=protocol,
                    agent_protocol="native",
                    classify_sources=False,
                    http_attempts=2,
                    steps=2,
                    proposals=[],
                    runner_sha256="b" * 64,
                    endpoint_sha256="c" * 64,
                )
            write(self.runs, row)
            self.assertEqual(self.summary()["coverage"]["predicted"], 4)
        item["evidence_quote"] = "Макет не передан."
        write(self.runs, row)
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            self.summary()

    def test_conflicting_call_telemetry_is_rejected(self):
        row = self.simulate(
            decisions("context", "covered", "manual", "manual", assessed=True)
        )
        row.update(
            protocol="semantic-v2",
            agent_protocol="cycle",
            classify_sources=False,
            http_attempts=2,
            steps=2,
            runner_sha256="b" * 64,
            endpoint_sha256="c" * 64,
            proposals=[dict(decisions("context")[0], call=1)],
        )
        execution = row["result"]["execution"]
        execution["trace"] = [
            {"step": 1, "action": "compare", "status": "accepted"},
            {"step": 2, "action": "finish", "status": "complete"},
        ]
        for patch_row in [
            {"classify_sources": 0},
            {"rejections": [{"name": "compare", "status": "partial"}]},
            {"rejections": [{"step": -1, "action": "compare", "status": "partial"}]},
            {"call_errors": [{"call": 1, "error": "TimeoutError"}]},
            {"undecoded_calls": [3]},
            {"undecoded_calls": [1]},
            {"preliminary_steps": [1]},
        ]:
            write(self.runs, {**row, **patch_row})
            with (
                self.subTest(patch_row=patch_row),
                self.assertRaises(SystemExit),
                redirect_stderr(io.StringIO()),
            ):
                self.summary()
        for field, value in [("step", 3), ("status", "partial")]:
            execution["trace"][-1] = {
                "step": 2,
                "action": "finish",
                "status": "complete",
                field: value,
            }
            write(self.runs, row)
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                self.summary()

    def test_raw_pair_binding_and_order(self):
        first = self.simulate(decisions("context", "covered", "manual", "manual"))
        other = dict(CASE, id="другой")
        second = dict(first, id=other["id"], input_sha256=run.digest(other))
        write(self.inputs, CASE, other)
        write(self.gold, *({"id": c["id"], "labels": LABELS} for c in (CASE, other)))
        write(self.runs, first, second)
        pins = [
            "--inputs-sha256",
            hashlib.sha256(self.inputs.read_bytes()).hexdigest(),
            "--gold-sha256",
            hashlib.sha256(self.gold.read_bytes()).hexdigest(),
        ]
        before = self.report(*pins)
        self.assertTrue(before["binding"]["verified"])
        self.assertEqual(
            before["inputs_order_sha256"], run.digest([CASE["id"], other["id"]])
        )
        for bad in (pins[:2], pins[2:], [*pins[:3], "f" * 64]):
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                self.report(*bad)
        write(self.inputs, other, CASE)
        self.assertFalse(self.report()["runs"][0]["in_input_order"])
        write(self.runs, second, first)
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            self.report(*pins)
        after = self.report()
        self.assertFalse(after["binding"]["verified"])
        self.assertNotEqual(before["inputs_order_sha256"], after["inputs_order_sha256"])
        self.assertNotEqual(
            before["runs"][0]["records_order_sha256"],
            after["runs"][0]["records_order_sha256"],
        )
        write(
            self.gold,
            *(
                {"id": c["id"], "labels": LABELS, "input_sha256": run.digest(c)}
                for c in (CASE, other)
            ),
        )
        self.assertTrue(self.report()["binding"]["verified"])
        changed = dict(CASE, report=["Сайт не готов.", *CASE["report"][1:]])
        write(self.inputs, changed, other)
        write(self.runs, dict(first, input_sha256=run.digest(changed)), second)
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            self.summary()

    def test_blind_calls_flush_and_continue_after_error(self):
        from auditor.agent import AuditError, Qwen

        second = dict(CASE, id="слепой-02")
        write(self.inputs, CASE, second)
        seen = []

        def fake(model, messages):
            seen.append(model)
            self.assertNotIn("слепой", json.dumps(messages, ensure_ascii=False))
            if len(seen) == 1:
                raise RuntimeError("сбой обработки")
            self.assertEqual(len(self.rows()), 1)
            raise AuditError("отказ")

        with patch.object(Qwen, "complete", fake):
            self.failed_run()
        first, last = self.rows()
        self.assertIn("RuntimeError", first["error"])
        self.assertNotIn("result", first)
        self.assertEqual([first["calls"], last["calls"]], [1, 1])
        self.assertEqual([first["steps"], last["steps"]], [1, 1])
        self.assertIsNot(seen[0], seen[1])
        self.assertEqual(seen[0].timeout, 7)
        self.assertEqual(last["result"]["execution"]["reason"], "отказ")
        self.assertEqual(last["call_errors"], [{"call": 1, "error": "AuditError"}])
        self.assertEqual(len(first["input_sha256"]), 64)
        self.assertGreaterEqual(first["elapsed_s"], 0)
        self.assertFalse(self.gold.exists())
        write(
            self.gold, *({"id": row["id"], "labels": LABELS} for row in (second, CASE))
        )
        summary = self.summary()
        self.assertEqual(summary["cases"]["error"], 1)
        self.assertEqual(summary["cases"]["partial"], 1)
        self.assertEqual(summary["covered"]["fn"], 2)
        self.assertEqual(summary["coverage"]["unanswered"], 8)
        self.assertEqual(summary["steps"]["total"], 2)
        self.assertEqual(summary["calls"]["total"], 2)
        self.assertEqual(
            summary["issues"][0]["missing_sources"], sorted(x["source"] for x in LABELS)
        )

    def test_timeout_remains_visible_even_if_audit_handles_it(self):
        from auditor import agent

        write(self.inputs, dict(CASE, application=["Передать инструкцию."]))
        item = {"source": "application:1", "verdict": "missing", "evidence": []}
        first_vote = response(200, {"action": "compare", "items": [item]})
        responses = [first_vote, TimeoutError("нет ответа")]
        if has_classifier(agent):
            tasks = {
                f"t{i}": {"kind": "task", "obligation": "проверить условие"}
                for i in range(1, 5)
            }
            responses.insert(0, response(200, tasks))
        with patch.object(agent, "HTTPConnection", side_effect=responses):
            self.failed_run()
        row = self.rows()[0]
        total = len(responses)
        self.assertEqual((row["calls"], row["steps"]), (total, total))
        self.assertEqual(row["http_attempts"], total)
        self.assertEqual(row["call_errors"], [{"call": total, "error": "TimeoutError"}])
        if not hasattr(agent, "Cycle"):  # Старая версия из образа
            self.assertIn("TimeoutError", row["error"])
            return
        self.assertNotIn("error", row)
        execution = row["result"]["execution"]
        self.assertEqual(execution["status"], "partial")
        self.assertTrue(execution["reason"])
        self.assertEqual(execution["steps"], total)
        self.assertEqual(row["proposals"], [dict(item, call=total - 1)])
        self.assertIn(item["source"], row["requests"][total - 2]["sources"])
        if row["verify_per_source"]:
            self.assertEqual(row["requests"][-1]["stage"], "verify")
            self.assertEqual(row["requests"][-1]["sources"], [item["source"]])
            self.assertIn(
                item["source"], row["result"]["coverage"]["semantic"]["unreviewed"]
            )
        write(
            self.gold,
            {
                "id": CASE["id"],
                "labels": [dict(LABELS[0], status="insufficient"), *LABELS[1:]],
            },
        )
        summary = self.summary()
        self.assertEqual(summary["cases"]["partial"], 1)
        self.assertEqual(summary["cases"]["error"], 0)
        # Первый голос может остаться неподтверждённым при таймауте второй сверки.
        final = row["result"]["coverage"]["semantic"]
        self.assertEqual(summary["coverage"]["predicted"], final["processed"])
        self.assertEqual(summary["initial"]["coverage"]["predicted"], 1)
        self.assertEqual(
            summary["assessment"]["confusion"]["supported"]["unanswered"], 1
        )
        self.assertEqual(summary["coverage"]["unanswered"], len(final["unreviewed"]))
        self.assertEqual(
            summary["issues"][0]["missing_sources"], sorted(final["unreviewed"])
        )

    def test_retries_count_steps_and_calls_separately_from_tools(self):
        with patch(
            "auditor.agent.Qwen.complete", return_value={"content": "нет решения"}
        ) as model:
            self.failed_run()
        row = self.rows()[0]
        total = 2 + len(row["preliminary_steps"])
        self.assertEqual(model.call_count, total)
        self.assertEqual((row["steps"], row["calls"]), (total, total))
        self.assertEqual(row["result"]["execution"]["tool_calls"], 0)
        write(self.gold, {"id": CASE["id"], "labels": LABELS})
        summary = self.summary()
        self.assertEqual(
            summary["steps"], {"count": 1, "total": total, "p50": total, "p95": total}
        )
        self.assertEqual(summary["calls"], summary["steps"])
        self.assertEqual(row["http_attempts"], 0)
        if row["agent_protocol"] == "cycle":
            self.assertEqual([x["step"] for x in row["rejections"]], [total - 1, total])
            self.assertEqual(summary["rejections"]["total"], 2)

    def test_serialization_failure_keeps_next_case_and_step_count(self):
        write(self.inputs, CASE, dict(CASE, id="второй"))
        result = {"execution": {"source": "qwen", "steps": 1}, "comparisons": []}
        with patch.object(
            run, "audit_qwen", side_effect=[dict(result, value=float("nan")), result]
        ):
            self.failed_run()
        first, second = self.rows()
        self.assertIn("ValueError", first["error"])
        self.assertNotIn("result", first)
        self.assertEqual(second["result"], result)
        self.assertEqual((second["calls"], second["steps"]), (0, 1))

    def test_documents_and_rules_without_semantic_predictions(self):
        docs = run.documents(CASE)
        self.assertEqual(set(docs), set(CASE) - {"id"})
        for role, doc in docs.items():
            self.assertNotIn(CASE["id"], str(doc.public()))
            self.assertEqual(
                [(p.id, p.text) for p in doc.fragments],
                [(f"{role}:{i}", s) for i, s in enumerate(CASE[role], 1)],
            )
        with patch.dict("sys.modules", {"auditor.agent": None}):
            run.main(self.args + ["--mode", "rules"])
        self.assertEqual(self.rows()[0]["calls"], 0)
        write(self.gold, {"id": CASE["id"], "labels": LABELS})
        summary = self.summary()
        self.assertIsNone(summary["covered"])
        self.assertIsNone(summary["verdict"])
        self.assertGreater(summary["rule_comparisons"], 0)

    def test_preflight_leaves_no_journal(self):
        with redirect_stderr(io.StringIO()):
            with (
                patch.dict("sys.modules", {"auditor.agent": None}),
                self.assertRaises(SystemExit),
            ):
                run.main(self.args + self.qwen)
            self.assertFalse(self.runs.exists())
            for url in [
                "http://example.org/v1",
                "http://127.0.0.1:0/v1",
                "http://127.0.0.1/a b",
            ]:
                with self.assertRaises(SystemExit):
                    run.main(self.args + self.qwen + ["--url", url])
                self.assertFalse(self.runs.exists())

    def test_http_schema_retry_and_private_fields(self):
        from auditor import agent

        if not hasattr(agent, "ReviewRequest"):
            self.skipTest("У старого агента нет проверки по схеме")
        case = dict(CASE, application=["Заявка"], specification=["Общие положения"])
        write(self.inputs, case)
        refs = ["application:1", "specification:1"]
        first = {
            "items": [{"source": r, "verdict": "context", "evidence": []} for r in refs]
        }
        second = {
            k: {"evidence": [], "gap": "не публиковать", "status": "context"}
            for k in ("t1", "t2")
        }
        classification = has_classifier(agent)
        if classification:
            first = second = {
                k: {"kind": "context", "obligation": ""} for k in ("t1", "t2")
            }

        attempts = [response(200, first), response(400, {}), response(200, second)]
        with patch.object(agent, "HTTPConnection", side_effect=attempts):
            run.main(self.args + self.qwen)
        row = self.rows()[0]
        self.assertEqual((row["calls"], row["http_attempts"]), (2, 3))
        payloads = [json.loads(c.request.call_args.args[2]) for c in attempts]
        self.assertIn("response_format", payloads[1])
        self.assertNotIn("response_format", payloads[2])
        self.assertNotIn("не публиковать", str(row))
        self.assertEqual(len(row["runner_sha256"]), 64)
        self.assertEqual(len(row["proposals"]), 0 if classification else 2)
        write(
            self.gold,
            {
                "id": case["id"],
                "labels": [
                    {"source": r, "status": "context", "evidence": []} for r in refs
                ],
            },
        )
        summary = self.summary()
        self.assertEqual(summary["http_attempts"]["total"], 3)
        self.assertEqual(
            summary["tool_calls"]["total"], row["result"]["execution"]["tool_calls"]
        )
        self.assertEqual(summary["verdict"]["macro_f1"], 1)
        self.assertEqual(
            summary["initial"]["coverage"]["unanswered"], 2 if classification else 0
        )
        self.assertEqual(summary["rejections"]["total"], 0)
        self.assertEqual(summary["corrections"]["changed"], 0)

        # Ранние журналы v3 знали только об одном откате JSON Schema.
        row["protocol"] = "semantic-v3"
        row.pop("reverse_protocol")
        for request in row["requests"]:
            request.pop("http_formats")
            request.pop("schema_requested")
        write(self.runs, row)
        self.assertEqual(self.summary()["http_attempts"], summary["http_attempts"])
        row["requests"][0]["http_attempts"] = 2
        row["http_attempts"] += 1
        self.reject_record(row)

    def test_strict_final_evidence_and_counters(self):
        row = self.simulate(
            decisions("context", "covered", "manual", "manual", assessed=True)
        )

        for field, value in [
            ("source_quote", "нет"),
            ("evidence_quotes", list(reversed(CASE["report"][:2]))),
            ("evidence_quote", "нет"),
            ("evidence", ["budget:1"]),
            ("evidence", []),
            ("assessment", "insufficient"),
            ("code", None),
            ("code", ""),
            ("code", "rule"),
            ("verdict", "manual"),
        ]:
            with (
                self.subTest(field=field),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                altered = json.loads(json.dumps(row))
                altered["result"]["comparisons"][1][field] = value
                write(self.runs, altered)
                self.summary()
        write(self.runs, row)
        for name in ("reviewed", "manual", "processed", "required", "covered"):
            altered = json.loads(json.dumps(row))
            altered["result"]["coverage"]["semantic"][name] = 9
            write(self.runs, altered)
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.summary()
        write(self.runs, dict(row, calls=0))
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.summary()
        for item in row["result"]["comparisons"]:
            del item["assessment"]
        write(self.runs, row)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.summary()

    def test_initial_vs_final_and_last_rejection(self):
        final = decisions("context", "covered", "manual", "covered", assessed=True)
        final[-1]["evidence"] = ["report:2"]
        row = self.simulate(final)
        first = decisions("manual", "manual", "covered", "missing")
        del first[2]["evidence_quote"]
        row.update(
            protocol="semantic-v3",
            agent_protocol="cycle",
            classify_sources=False,
            preliminary_steps=[],
            format_repairs=[],
            out_of_scope=[],
            requests=[
                {
                    "stage": "compare",
                    "sources": [l["source"] for l in LABELS],
                    "report": ["report:1", "report:2", "report:3"],
                    "http_attempts": 1,
                },
                {"stage": "verify", "http_attempts": 1},
            ],
            runner_sha256="b" * 64,
            endpoint_sha256="c" * 64,
            http_attempts=2,
            steps=2,
            rule_sources=["application:1"],
            proposals=[dict(call=1, **item) for item in first],
        )
        row["result"]["execution"]["trace"] = [
            {"step": 1, "action": "compare", "status": "partial", "rejected": 2},
            {
                "step": 2,
                "action": "verify",
                "status": "partial",
                "rejected": 1,
                "sources": ["specification:1", "specification:2"],
            },
            {"step": 2, "action": "finish", "status": "rejected"},
            {"step": 2, "action": "finish", "status": "complete"},
        ]
        row["rejections"] = telemetry.rejection_events(
            row["result"]["execution"]["trace"]
        )
        write(self.runs, row)
        summary = self.summary()
        self.assertEqual(summary["initial"]["covered"]["tp"], 0)
        self.assertEqual(summary["covered"]["tp"], 1)
        self.assertEqual(summary["initial"]["false_covered"]["contradicted"], 1)
        self.assertEqual(summary["rejections"]["total"], 3)
        self.assertEqual(summary["rejected_responses"]["total"], 2)
        self.assertEqual(
            [x["step"] for x in summary["issues"][0]["rejections"]], [1, 2, 2]
        )
        corrections = summary["corrections"]
        self.assertEqual(corrections["corrected"], 3)
        self.assertEqual(corrections["regressed"], 1)
        self.assertEqual(
            corrections["corrected_by_stage"],
            {"rules": 1, "after_recheck": 2, "unknown": 0},
        )
        self.assertEqual(corrections["unknown"], 1)
        write(self.runs, dict(row, http_attempts=0))
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.summary()

    def test_native_tool_proposal_keeps_only_ids_and_vote(self):
        item = {
            "source": "specification:1",
            "evidence": ["report:1"],
            "verdict": "covered",
            "explanation": "лишний текст",
        }
        reply = {
            "tool_calls": [
                {
                    "id": "один",
                    "function": {
                        "name": "compare",
                        "arguments": json.dumps({"items": [item]}),
                    },
                }
            ]
        }
        row = {
            "agent_protocol": "native",
            "calls": 1,
            "proposals": [],
            "format_repairs": [],
        }
        messages = [
            {
                "role": "tool",
                "name": "read_document",
                "content": json.dumps({"content": [{"id": ref}]}),
            }
            for ref in ("specification:1", "report:1")
        ]
        telemetry.observe_reply(row, run.documents(CASE), messages, reply)
        self.assertNotIn("лишний текст", str(row))
        self.assertEqual(
            row["proposals"],
            [
                {
                    "call": 1,
                    "source": "specification:1",
                    "evidence": ["report:1"],
                    "verdict": "covered",
                }
            ],
        )
        item["evidence"] = json.dumps(item["evidence"])
        reply["tool_calls"][0]["function"]["arguments"] = json.dumps(
            {"items": [json.dumps(item)]}
        )
        row["calls"] = 2
        telemetry.observe_reply(row, run.documents(CASE), messages, reply)
        self.assertEqual(row["proposals"][1], dict(row["proposals"][0], call=2))
        self.assertEqual(
            [e["field"] for e in row["format_repairs"]], ["item", "evidence"]
        )
        self.assertNotIn("лишний текст", str(row))

    def test_preliminary_task_and_context_are_not_votes(self):
        class Request(list):
            def __init__(self, messages):
                super().__init__(messages)
                self.response_format = {
                    "type": "json_schema",
                    "json_schema": {"name": "tasks"},
                }

        record = {
            "agent_protocol": "cycle",
            "calls": 1,
            "proposals": [],
            "undecoded_calls": [],
            "invalid_proposals": 0,
            "preliminary_steps": [],
        }
        docs = run.documents(CASE)
        item = {"source": "application:1", "verdict": "context", "evidence": []}
        reply = {
            "content": json.dumps({"items": [item]}),
            "reasoning_content": "скрыто",
        }
        original = dict(reply)
        payload = {"sources": [{"id": "application:1"}]}
        messages = [{"role": "user", "content": json.dumps(payload)}]
        telemetry.observe_reply(record, docs, Request(messages), reply)
        record["calls"] = 2
        telemetry.observe_reply(record, docs, messages, reply)
        self.assertEqual(record["proposals"], [])
        self.assertEqual(record["undecoded_calls"], [])
        self.assertEqual(record["invalid_proposals"], 0)
        self.assertEqual(record["preliminary_steps"], [1, 2])
        record["calls"] = 3
        payload["report"] = [{"id": "report:1"}]
        telemetry.observe_reply(
            record, docs, [{"role": "user", "content": json.dumps(payload)}], reply
        )
        self.assertEqual(record["proposals"], [dict(item, call=3)])
        self.assertEqual(reply, original)
        self.assertNotIn("скрыто", str(record))
        trace = [
            {"action": "retry", "status": "rejected", "step": 1},
            {"action": "compare", "status": "partial", "step": 3},
        ]
        events = telemetry.rejection_events(trace, record["preliminary_steps"])
        self.assertEqual([e["step"] for e in events], [3])

    def test_final_context_without_compare_is_unanswered_initially(self):
        row = self.simulate(decisions("context", assessed=True))
        row.update(
            protocol="semantic-v3",
            agent_protocol="cycle",
            classify_sources=True,
            format_repairs=[],
            out_of_scope=[],
            requests=[
                {"stage": "classify", "kinds": ["context", None], "http_attempts": 1},
                {
                    "stage": "compare",
                    "sources": ["specification:1"],
                    "report": ["report:1"],
                    "http_attempts": 1,
                },
            ],
            runner_sha256="b" * 64,
            endpoint_sha256="c" * 64,
            steps=2,
            http_attempts=2,
            preliminary_steps=[1],
            proposals=[],
        )
        row["result"]["execution"]["trace"] = [
            {
                "step": 1,
                "action": "classify",
                "status": "partial",
                "sources": ["application:1", "specification:1"],
                "rejected": 1,
            },
            {"step": 2, "action": "finish", "status": "partial"},
        ]
        write(self.runs, row)
        summary = self.summary()
        self.assertEqual(summary["verdict"]["confusion"]["context"]["context"], 1)
        self.assertEqual(
            summary["initial"]["verdict"]["confusion"]["context"]["unanswered"], 1
        )
        self.assertEqual(
            summary["initial"]["assessment"]["confusion"]["context"]["unanswered"], 1
        )
        self.assertEqual(summary["corrections"]["paired"], 0)
        self.assertEqual(summary["rejections"]["total"], 0)
        self.assertEqual(summary["classification_rejections"]["total"], 1)
        row["protocol"] = "semantic-v2"
        row.pop("preliminary_steps")
        write(self.runs, row)
        old = self.summary()
        self.assertEqual(old["rejections"]["total"], 0)
        self.assertIn("initial", old["unavailable"])
        self.assertIsNone(old["paired"])
        row["proposals"] = [
            {"source": "application:1", "verdict": "context", "evidence": [], "call": 1}
        ]
        write(self.runs, row)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.summary()

    def test_legacy_quote_must_match_each_report_id(self):
        row = self.simulate(decisions("context", "covered", "manual", "manual"))
        row["result"]["comparisons"][1]["evidence_quote"] = "Сайт готов."
        write(self.runs, row)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.summary()

    def test_mixed_success_preserves_failures(self):
        write(self.inputs, CASE, dict(CASE, id="другой"))
        result = run.run_rules(run.documents(CASE))
        with patch.object(
            run, "run_rules", side_effect=[RuntimeError("лишний текст"), result]
        ):
            run.main(self.args + ["--mode", "rules"])
        first, second = self.rows()
        self.assertEqual(first["error"], "RuntimeError")
        self.assertEqual(second["result"], result)

    def test_verdict_assessment_and_multiple_evidence(self):
        items = decisions("context", "covered", "covered", "covered", assessed=True)
        items[1]["evidence"] = ["report:2"]
        items[2]["assessment"] = "supported"
        items[3]["evidence"] = ["report:1"]
        items.append(
            {
                "source": "application:1",
                "code": "example",
                "verdict": "manual",
                "evidence": [],
            }
        )
        self.simulate(items)
        summary = self.summary()
        self.assertEqual(summary["covered"]["precision"], 1 / 3)
        self.assertEqual(summary["covered"]["recall"], 1)
        self.assertEqual(summary["covered"]["f1"], 0.5)
        self.assertEqual(summary["false_covered"]["contradicted"], 1)
        self.assertEqual(summary["false_covered"]["insufficient"], 1)
        self.assertEqual(summary["verdict"]["confusion"]["manual"]["covered"], 2)
        self.assertEqual(summary["verdict"]["macro_f1"], 0.5)
        self.assertEqual(
            summary["assessment"]["confusion"]["contradicted"]["supported"], 1
        )
        self.assertEqual(summary["evidence"]["recall"], 2 / 3)
        self.assertEqual(summary["evidence"]["multiple"]["complete"], 0)
        self.assertEqual(summary["evidence"]["multiple"]["required"], 1)
        self.assertEqual(len(summary["mistakes"]), 3)

    def test_legacy_manual_and_absent_run(self):
        self.simulate(decisions("context", "covered", "manual", "manual"))
        summary = self.summary()
        self.assertEqual(summary["verdict"]["macro_f1"], 1)
        self.assertIsNone(summary["assessment"])
        self.assertIsNone(summary["initial"])
        self.assertIn("initial", summary["unavailable"])
        self.assertIsNone(summary["http_attempts"])
        self.assertEqual(summary["evidence"]["multiple"]["complete"], 1)
        write(self.inputs, CASE, dict(CASE, id="пропуск"))
        write(
            self.gold,
            *({"id": key, "labels": LABELS} for key in (CASE["id"], "пропуск")),
        )
        summary = self.summary()
        self.assertEqual(summary["cases"]["missing"], 1)
        self.assertEqual(summary["covered"]["recall"], 0.5)
        self.assertEqual(summary["coverage"]["unanswered"], 4)
        self.assertEqual(summary["issues"][0]["id"], "пропуск")
        self.assertEqual(summary["calls"]["count"], 1)
        self.assertEqual(len(summary["issues"][0]["missing_sources"]), 4)

    def test_invalid_input_never_reaches_audit(self):
        with patch.object(run, "audit_qwen") as audit, redirect_stderr(io.StringIO()):
            for rows in [
                (CASE, CASE),
                (dict(CASE, labels=LABELS),),
                (dict(CASE, report=[]),),
                (dict(CASE, budget=["первый\nвторой"]),),
                (dict(CASE, report=[42]),),
                (dict(CASE, report=["[report:1] Сайт создан."]),),
                (CASE, dict(CASE, id="второй", report=["\ud800"])),
            ]:
                write(self.inputs, *rows)
                with self.assertRaises(SystemExit):
                    run.main(self.args + self.qwen)
            audit.assert_not_called()
            self.assertFalse(self.runs.exists())

    def test_summary_separates_runs_and_rejects_mixed_versions(self):
        row = self.simulate(decisions("context", "covered", "manual", "manual"))
        other = self.runs.with_name("версия")
        output = self.runs.with_name("итог")
        write(other, dict(row, auditor_sha256="b" * 64))
        args = [
            "--inputs",
            str(self.inputs),
            "--gold",
            str(self.gold),
            "--runs",
            str(self.runs),
            str(other),
            "--output",
            str(output),
        ]
        evaluate.main(args)
        report = json.loads(output.read_text(encoding="utf-8"))
        one, two = report["runs"]
        self.assertIn("auditor_sha256", report["configuration_differences"])
        self.assertEqual(len(report["evaluator_sha256"]), 64)
        self.assertNotEqual(one["auditor_sha256"], two["auditor_sha256"])
        extra = dict(CASE, id="другой")
        write(self.inputs, CASE, extra)
        write(self.gold, *({"id": c["id"], "labels": LABELS} for c in (CASE, extra)))
        write(
            self.runs,
            row,
            dict(
                row,
                id=extra["id"],
                input_sha256=run.digest(extra),
                auditor_sha256="b" * 64,
            ),
        )
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.summary()

    def test_partial_source_is_not_silently_removed(self):
        row = self.simulate(decisions("context", "covered", assessed=True))
        row["elapsed_s"] = 1
        other = dict(CASE, id="второй")
        write(self.inputs, CASE, other)
        write(self.gold, *({"id": c["id"], "labels": LABELS} for c in (CASE, other)))
        write(
            self.runs,
            row,
            dict(row, id=other["id"], input_sha256=run.digest(other), elapsed_s=9),
        )
        summary = self.summary()
        self.assertEqual(summary["cases"]["partial"], 2)
        self.assertEqual(
            summary["issues"][0]["missing_sources"],
            ["specification:2", "specification:3"],
        )
        self.assertEqual(summary["elapsed_s"], {"p50": 1, "p95": 9})
        self.assertEqual(
            summary["assessment"]["confusion"]["contradicted"]["unanswered"], 2
        )
        self.assertEqual(summary["verdict"]["by_class"]["manual"]["fn"], 4)
        self.assertEqual(summary["evidence"]["fn"], 2)

    def test_reject_inconsistent_coverage_and_no_overwrite(self):
        row = self.simulate(decisions("context", "covered"))
        row["result"]["coverage"] = {
            "semantic": {
                "required": 4,
                "processed": 4,
                "unreviewed": [],
            }
        }
        write(self.runs, row)
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                self.summary()
            with self.assertRaises(SystemExit):
                run.main(self.args + ["--mode", "rules"])
        self.assertEqual(self.rows(), [row])

    def test_bad_joins_and_references_are_rejected(self):
        row = self.simulate(decisions("context", "covered", "manual", "manual"))
        with redirect_stderr(io.StringIO()):
            for bad in (
                LABELS[1:],
                LABELS + LABELS[:1],
                [dict(LABELS[0], status="иной"), *LABELS[1:]],
                [LABELS[0], dict(LABELS[1], evidence=["report:4"]), *LABELS[2:]],
            ):
                write(self.gold, {"id": CASE["id"], "labels": bad})
                with self.assertRaises(SystemExit):
                    self.summary()
            write(self.gold, {"id": CASE["id"], "labels": LABELS})
            for rows in [
                (row, row),
                (dict(row, id="лишний"),),
                (dict(row, input_sha256="0" * 64),),
                (dict(row, protocol="иной"),),
            ]:
                write(self.runs, *rows)
                with self.assertRaises(SystemExit):
                    self.summary()
            row["result"]["comparisons"] *= 2
            write(self.runs, row)
            with self.assertRaises(SystemExit):
                self.summary()
