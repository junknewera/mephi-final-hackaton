"""Локальные пробы двух дополнительных фаз смысловой сверки."""

import ast
import inspect
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from auditor import agent, qwen_checklist
from auditor.qwen_cycle import ReviewRequest
from examples.semantic import checklist, common, evaluate, run, telemetry

CASE = {
    "id": "слепой-план",
    "application": ["Заявка"],
    "specification": ["Оформить и передать макет."],
    "budget": ["На передачу предусмотрено двести рублей."],
    "report": ["Установлен датчик.", "Макет оформлен и передан.", "Макет передан."],
}
SOURCE = "specification:1"
GOLD = {
    "id": CASE["id"],
    "labels": [
        {"source": "application:1", "status": "context", "evidence": []},
        {"source": SOURCE, "status": "supported", "evidence": ["report:2"]},
    ],
}
QUESTIONS = ["Оформлен ли макет?", "Подтверждена ли передача?"]
FACT = "Приведён закрытый фрагмент теста из более чем двенадцати слов для проверки предела размера ответа."


def write(path, *rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def response(data, status=200, **fields):
    client = MagicMock()
    answer = client.getresponse.return_value.__enter__.return_value
    answer.status = status
    message = {
        "content": data if isinstance(data, str) else json.dumps(data),
        "reasoning_content": "скрытое рассуждение",
        **fields,
    }
    answer.read.return_value = json.dumps({"choices": [{"message": message}]}).encode()
    return client


def answers(second="yes"):
    return {
        "q1": {"answer": "yes", "fact": FACT, "evidence": ["r2"]},
        "q2": {
            "answer": second,
            "fact": FACT if second != "unknown" else "",
            "evidence": ["r2"] if second != "unknown" else [],
        },
    }


class ChecklistBenchmark(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.inputs, self.gold, self.runs = (
            root / name for name in ("вход", "эталон", "журнал")
        )
        write(self.inputs, CASE)
        write(self.gold, GOLD)
        self.args = [
            "--inputs",
            str(self.inputs),
            "--output",
            str(self.runs),
            "--url",
            "http://127.0.0.1/v1",
            "--model",
            "проверка",
        ]
        block = patch("http.client.HTTPConnection.connect", side_effect=AssertionError)
        block.start()
        self.addCleanup(block.stop)

    def summary(self, *others):
        with redirect_stdout(io.StringIO()) as out:
            evaluate.main(
                [
                    "--inputs",
                    str(self.inputs),
                    "--gold",
                    str(self.gold),
                    "--runs",
                    str(self.runs),
                    *map(str, others),
                ]
            )
        return json.loads(out.getvalue())

    def reject(self, *rows):
        write(self.runs, *rows)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as failure:
            self.summary()
        self.assertEqual(failure.exception.code, 2)

    def drive(
        self,
        name,
        plan=None,
        result=None,
        *,
        fallback=False,
        proof=None,
        verdict="manual",
        expect_plan: bool | None = True,
        strategy="checklist",
        compare_response=None,
    ):
        context = {"kind": "context", "obligation": ""}
        task = {"kind": "task", "obligation": "передать макет"}
        comparison = {
            "source": SOURCE,
            "verdict": verdict,
            "evidence": ["report:2", "report:3"],
        }
        steps = [
            {"t1": context, "t2": task},
            {"t1": context},
            {"items": [comparison]} if compare_response is None else compare_response,
            {
                "status": "supported",
                "actual": "Макет оформлен.",
                "gap": "",
                "evidence": ["r2"],
                **(proof or {}),
            },
        ]
        if fallback:
            steps.append(response({}, 415))
        steps.extend(
            [
                {"questions": QUESTIONS} if plan is None else plan,
                answers() if result is None else result,
            ]
        )
        clients = [
            step if isinstance(step, (Exception, MagicMock)) else response(step)
            for step in steps
        ]
        self.runs = self.runs.with_name(name)
        self.args[3] = str(self.runs)
        with patch.object(agent, "HTTPConnection", side_effect=clients):
            run.main([*self.args, "--strategy", strategy])
        raw = self.runs.read_text()
        row = json.loads(raw)
        self.assertIn("result", row)
        for text in (*QUESTIONS, FACT, "скрытое рассуждение"):
            self.assertNotIn(text, raw)
        for client in clients:
            if isinstance(client, Exception) or not client.request.called:
                continue
            payload = json.loads(client.request.call_args.args[2])
            self.assertNotIn("strategy", payload)
            self.assertNotIn(CASE["id"], str(payload))
            self.assertEqual(payload["temperature"], 0)
        if expect_plan is None:
            return row
        if expect_plan:
            self.assertEqual(row["requests"][4]["stage"], "plan")
            source = (
                json.loads(clients[4].request.call_args.args[2])
                if not isinstance(clients[4], Exception)
                else None
            )
            if source:
                self.assertEqual(source["max_tokens"], 440)
                self.assertEqual(
                    json.loads(source["messages"][1]["content"]),
                    {"source": CASE["specification"][0]},
                )
        else:
            self.assertEqual(row["calls"], 4)
        return row

    def play(self, name, *steps, strategy="checklist"):
        self.runs = self.runs.with_name(name)
        self.args[3] = str(self.runs)
        clients = [
            s if isinstance(s, (Exception, MagicMock)) else response(s) for s in steps
        ]
        with patch.object(agent, "HTTPConnection", side_effect=clients):
            run.main([*self.args, "--strategy", strategy])
        return json.loads(self.runs.read_text())

    def test_rejected_context_cannot_fill_timeout_gap(self):
        for strategy in ("reverse", "checklist"):
            with self.subTest(strategy=strategy):
                self.check_rejected_context(strategy)

    def check_rejected_context(self, strategy):
        app = "application:1"
        case = dict(
            CASE, application=["Передать макет."], specification=["Техническое задание"]
        )
        write(self.inputs, case)
        vote = {"source": SOURCE, "verdict": "manual", "evidence": ["report:2"]}
        row = self.play(
            "контекст-таймаут-" + strategy,
            {
                "t1": {"kind": "task", "obligation": "передать макет"},
                "t2": {"kind": "context", "obligation": ""},
            },
            {},
            {},
            {"items": [vote, dict(vote, source=app)]},
            {
                "status": "insufficient",
                "actual": "",
                "gap": "Нет передачи.",
                "evidence": ["r2"],
            },
            TimeoutError(),
            strategy=strategy,
        )
        self.assertEqual(self.summary()["runs"][0]["coverage"]["predicted"], 1)
        result = row["result"]
        semantic = result["coverage"]["semantic"]
        self.assertEqual(semantic["unreviewed"], [SOURCE])
        result["comparisons"].append(
            {
                "source": SOURCE,
                "source_quote": case["specification"][0],
                "verdict": "context",
                "assessment": "context",
                "evidence": [],
                "evidence_quotes": [],
                "evidence_quote": "",
            }
        )
        semantic.update(unreviewed=[], reviewed=1, processed=2)
        self.reject(row)
        confirmation = result["execution"]["trace"][1]
        with patch.dict(confirmation, context=1, context_sources=[SOURCE]):
            self.reject(row)

    def test_context_requires_real_confirmation_even_for_a_title(self):
        row = self.drive("принятый-заголовок")
        trace = row["result"]["execution"]["trace"]
        first, confirm = trace[:2]
        self.assertEqual(confirm["context_sources"], ["application:1"])
        for event, change in (
            (first, {"context_sources": ["application:1"], "context": 1}),
            (confirm, {"context_sources": [SOURCE]}),
            (confirm, {"context_sources": [], "context": 0}),
            (confirm, {"context": True}),
        ):
            with self.subTest(change=change), patch.dict(event, change):
                self.reject(row)
        with patch.dict(confirm):
            del confirm["context_sources"]
            self.reject(row)

    def test_rejected_compare_is_bound_in_reply_order(self):
        app = "application:1"
        write(self.inputs, dict(CASE, application=["Передать макет."]))
        task = {"kind": "task", "obligation": "передать макет"}
        first = {"source": app, "verdict": "covered", "evidence": ["report:2"]}
        second = dict(first, source=SOURCE, verdict="manual")
        proof = {
            "status": "insufficient",
            "actual": "",
            "gap": "Нет передачи.",
            "evidence": ["r2"],
        }
        row = self.play(
            "дубли",
            {"t1": task, "t2": task},
            {"items": [first, second, first]},
            proof,
            {"items": [first]},
            proof,
        )
        self.assertEqual(
            self.summary()["runs"][0]["issues"][0]["ambiguous_sources"], [app]
        )
        compare = next(
            e for e in row["result"]["execution"]["trace"] if e["action"] == "compare"
        )
        self.assertEqual(compare["raw_bindings"], [first, second, first])
        with patch.dict(compare):
            del compare["raw_bindings"]
            self.reject(row)
        with patch.dict(row, proposals=row["proposals"][1:]):
            self.reject(row)
        with patch.dict(compare, raw_bindings=[second, first, first]):
            self.reject(row)

        duplicates = ["report:2", "report:2", FACT]
        row = self.play(
            "плохие-ссылки",
            {"t1": task, "t2": task},
            {"items": [dict(v, evidence=duplicates) for v in (second, first)]},
            {"items": [first, second]},
            proof,
            proof,
        )
        self.assertNotIn(FACT, self.runs.read_text())
        self.assertEqual(
            self.summary()["runs"][0]["initial"]["coverage"]["predicted"], 2
        )
        left, right = row["proposals"][:2]
        self.assertEqual(left["invalid_evidence"], 2)
        with patch.dict(left, invalid_evidence=1):
            self.reject(row)
        left["source"], right["source"] = right["source"], left["source"]
        self.reject(row)

    def test_handler_failure_keeps_unbound_proposal_out_of_initial(self):
        with (
            patch("auditor.qwen_cycle.Cycle.compare", side_effect=TypeError(FACT)),
            redirect_stderr(io.StringIO()),
        ):
            row = self.drive(
                "прерванное-сравнение", verdict="covered", expect_plan=None
            )
        self.assertEqual(len(row["proposals"]), 1)
        summary = self.summary()["runs"][0]
        self.assertEqual(summary["issues"][0]["unbound_proposals"], [SOURCE])
        self.assertEqual(summary["initial"]["coverage"]["predicted"], 0)
        self.assertEqual(summary["corrections"]["paired"], 0)

    def test_terminal_verify_is_bound_to_vote_block_and_evidence(self):
        for strategy in ("reverse", "checklist"):
            with self.subTest(strategy=strategy):
                row = self.drive(
                    "противоречие-" + strategy,
                    proof={"status": "contradicted"},
                    expect_plan=False,
                    strategy=strategy,
                )
                result = row["result"]
                proof = result["execution"]["trace"][-2]
                item = next(
                    c
                    for c in result["comparisons"]
                    if c.get("source") == SOURCE and "code" not in c
                )
                del proof["contradicted"]
                proof["insufficient"] = 1
                item["assessment"] = "insufficient"
                self.reject(row)
        for i, vote in enumerate(
            (
                {"status": "insufficient", "gap": "Неясно."},
                {"actual": ""},
            )
        ):
            with self.subTest(vote=vote):
                row = self.drive(
                    f"подмена-ссылок-{i}",
                    proof=vote,
                    verdict="covered",
                    expect_plan=False,
                )
                result = row["result"]
                proof = result["execution"]["trace"][-2]
                item = next(
                    c
                    for c in result["comparisons"]
                    if c.get("source") == SOURCE and "code" not in c
                )
                self.assertEqual(
                    self.summary()["runs"][0]["corrections"]["manual_fallback"], i
                )
                if not i:
                    with patch.dict(proof, blocks={"budget": 1}):
                        self.reject(row)
                with (
                    patch.dict(proof, evidence=["report:1"]),
                    patch.dict(
                        item,
                        evidence=["report:1"],
                        evidence_quotes=[CASE["report"][0]],
                        evidence_quote=CASE["report"][0],
                    ),
                ):
                    self.reject(row)

    def test_cannot_hide_retry_or_replace_interruption_with_invalid_reply(self):
        context = {"kind": "context", "obligation": ""}
        start = [
            {"t1": context, "t2": {"kind": "task", "obligation": "передать макет"}},
            {"t1": context},
        ]
        comparison = {
            "items": [{"source": SOURCE, "verdict": "manual", "evidence": ["report:2"]}]
        }
        proof = {
            "status": "insufficient",
            "actual": "",
            "gap": "Нет передачи.",
            "evidence": ["r2"],
        }
        row = self.play(
            "отказ-сравнения", *start, {"action": "finish"}, comparison, proof
        )
        self.assertEqual(self.summary()["runs"][0]["rejections"]["total"], 1)
        execution = row["result"]["execution"]
        execution["trace"] = [e for e in execution["trace"] if e["step"] != 3]
        row["rejections"] = []
        self.reject(row)

        invalid = response({})
        invalid.getresponse.return_value.__enter__.return_value.read.return_value = b"{"
        row = self.play("отказ-класса", invalid, *start, comparison, proof)
        self.assertEqual(
            self.summary()["runs"][0]["classification_rejections"]["total"], 1
        )
        execution = row["result"]["execution"]
        execution["trace"] = [e for e in execution["trace"] if e["step"] != 1]
        self.reject(row)

        row = self.play("обрыв", *start, TimeoutError())
        self.assertEqual(self.summary()["runs"][0]["cases"]["partial"], 1)
        with patch.dict(row["call_errors"][0], error="InvalidReply"):
            self.reject(row)
        row["result"]["execution"]["trace"].pop(-2)
        self.reject(row)

    def test_verify_preserves_the_evidence_of_each_terminal_branch(self):
        branches = (
            ("manual", {"status": "context"}, "context", []),
            ("manual", {"status": "insufficient", "evidence": []}, "missing", []),
            ("manual", {"gap": "Недостаточно данных."}, "gap", ["report:2"]),
            ("conflict", {"actual": ""}, "invalid_proof", ["report:2", "report:3"]),
            (
                "conflict",
                {"status": "insufficient", "evidence": ["r1"]},
                "conflict",
                ["report:1", "report:2", "report:3"],
            ),
            ("covered", {}, "budget", ["report:2"]),
        )
        for verdict, vote, block, evidence in branches:
            with (
                self.subTest(block=block),
                patch("auditor.qwen_checklist.fits", return_value=False),
            ):
                row = self.drive(block, proof=vote, verdict=verdict, expect_plan=False)
                event = row["result"]["execution"]["trace"][-2]
                self.assertEqual(event["blocks"], {block: 1})
                self.assertEqual(event["evidence"], evidence)
                summary = self.summary()["runs"][0]
                self.assertEqual(summary["checklist"]["plan_calls"], 0)
                if block == "budget":
                    self.assertEqual(summary["corrections"]["manual_fallback"], 1)
                    with patch.dict(event, blocks={"object": 1}):
                        self.reject(row)
                for change in (
                    {"blocks": {block: True}},
                    {"blocks": {"invalid_plan": 1}},
                    {"blocks": {"gap": 1, "conflict": 1}},
                ):
                    with patch.dict(event, change):
                        self.reject(row)

    def test_lookup_and_malformed_replies_have_distinct_action_counts(self):
        context = {"kind": "context", "obligation": ""}
        start = [
            {"t1": context, "t2": {"kind": "task", "obligation": "передать макет"}},
            {"t1": context},
        ]
        comparison = {
            "items": [{"source": SOURCE, "verdict": "manual", "evidence": ["report:2"]}]
        }
        proof = {
            "status": "insufficient",
            "actual": "",
            "gap": "Нет передачи.",
            "evidence": ["r2"],
        }
        row = self.play(
            "поиск",
            *start,
            {"action": "search", "queries": ["макет"]},
            {"action": "read", "ids": ["report:2"]},
            comparison,
            proof,
        )
        self.assertEqual(self.summary()["runs"][0]["tool_calls"]["total"], 6)
        execution = row["result"]["execution"]
        for index in (2, 3, 4, 5):
            with self.subTest(index=index), patch.dict(execution):
                execution["trace"] = [
                    e for i, e in enumerate(execution["trace"]) if i != index
                ]
                self.reject(row)
        row = self.play("разбор", *start, "{", comparison, "{")
        self.assertEqual(self.summary()["runs"][0]["tool_calls"]["total"], 3)
        self.assertEqual(row["undecoded_calls"], [3, 5])
        with patch.dict(row["result"]["execution"], tool_calls=4):
            self.reject(row)

    def test_compare_matches_cycle_on_ignored_fields_and_serialized_rows(self):
        vote = {"source": SOURCE, "verdict": "covered", "evidence": ["report:2"]}
        arguments = json.dumps({"items": [vote, json.dumps(vote)], "checks": []})
        tool = {"function": {"name": "compare", "arguments": arguments}}
        for i, payload in enumerate(
            (
                {"items": [vote], "checks": []},
                {"items": [json.dumps(vote), vote]},
                {"items": [vote, json.dumps(dict(vote, verdict="manual")), None, 2]},
                {"items": [dict(vote, comment=FACT)], "checks": {"draft": FACT}},
                response({}, tool_calls=[tool]),
                [vote],
            )
        ):
            with self.subTest(i=i):
                row = self.drive(f"сравнение-{i}", compare_response=payload)
                self.assertEqual(row["result"]["execution"]["status"], "complete")
                self.assertEqual(row["proposals"], [dict(vote, call=3)])
                self.assertEqual(
                    self.summary()["runs"][0]["initial"]["covered"]["tp"], 1
                )

    def test_direct_contradiction_cannot_replace_the_original_evidence(self):
        for strategy in ("reverse", "checklist"):
            with self.subTest(strategy=strategy):
                row = self.drive(
                    strategy,
                    proof={"status": "contradicted", "evidence": ["r1"]},
                    expect_plan=False,
                    strategy=strategy,
                )
                self.assertEqual(self.summary()["runs"][0]["evidence"]["tp"], 0)
                item = next(
                    c
                    for c in row["result"]["comparisons"]
                    if "code" not in c and c["source"] == SOURCE
                )
                proof = row["result"]["execution"]["trace"][-2]
                self.assertEqual(proof["evidence"], ["report:1"])
                self.assertEqual(item["assessment"], "contradicted")
                item.update(
                    evidence=["report:2"],
                    evidence_quotes=[CASE["report"][1]],
                    evidence_quote=CASE["report"][1],
                )
                proof["evidence"] = ["report:2"]
                self.reject(row)
                proof["proof_evidence"] = ["report:2"]
                self.reject(row)

    def test_source_and_confirm_are_independently_bound(self):
        row = self.drive("классификация")
        self.assertEqual(self.summary()["runs"][0]["classification"]["macro_f1"], 1)
        first = row["result"]["execution"]["trace"][0]
        for change in (
            {"sources": list(reversed(first["sources"]))},
            {"confirm": True},
        ):
            with self.subTest(change=change), patch.dict(first, change):
                self.reject(row)
        with patch.dict(row["requests"][0], kinds=["task", "context"]):
            self.reject(row)

    def test_compare_binds_each_source_even_with_shared_evidence(self):
        application = "application:1"
        write(self.inputs, dict(CASE, application=[CASE["specification"][0]]))
        task = {"kind": "task", "obligation": "передать макет"}
        votes = [
            {"source": r, "verdict": v, "evidence": ["report:2"]}
            for r, v in ((SOURCE, "manual"), (application, "covered"))
        ]
        proof = {
            "status": "insufficient",
            "actual": "",
            "gap": "Недостаточно данных",
            "evidence": ["r2"],
        }
        steps = [{"t1": task, "t2": task}, {"items": votes}, proof, proof]
        with patch.object(
            agent, "HTTPConnection", side_effect=[response(s) for s in steps]
        ):
            run.main([*self.args, "--strategy", "checklist"])
        row = json.loads(self.runs.read_text())
        self.assertEqual(
            self.summary()["runs"][0]["initial"]["coverage"]["predicted"], 2
        )
        left, right = row["proposals"]
        left["source"], right["source"] = right["source"], left["source"]
        self.reject(row)

    def test_corrections_separate_failed_checks_from_substantive_manual(self):
        label = dict(GOLD["labels"][1], status="insufficient")
        write(self.gold, dict(GOLD, labels=[GOLD["labels"][0], label]))
        for name, result, fallback in (
            ("ответ", answers("unknown"), False),
            ("отрицание", answers("no"), False),
            ("таймаут", TimeoutError(), True),
            ("отказ", {}, True),
        ):
            with self.subTest(name=name):
                self.drive(name, result=result, verdict="covered")
                stats = self.summary()["runs"][0]["corrections"]
                self.assertEqual(stats["corrected"], 1)
                self.assertEqual(
                    stats["corrected_by_stage"]["after_recheck"], int(not fallback)
                )
                self.assertEqual(
                    stats["corrected_by_stage"]["manual_fallback"], int(fallback)
                )
                self.assertEqual(stats["manual_fallback"], int(fallback))

    def test_reverse_rejection_and_valid_none_have_distinct_stages(self):
        write(
            self.inputs,
            dict(
                CASE,
                specification=["Передать макет."],
                report=["Датчик подключен.", "Макет оформлен.", "Макет передан."],
            ),
        )
        answer = {
            "fact": "Нет.",
            "gap": "",
            "topic": "none",
            "verdict": "insufficient",
            "evidence": [],
        }
        for stage, payload in (("after_recheck", answer), ("manual_fallback", {})):
            with self.subTest(stage=stage):
                row = self.drive(
                    stage,
                    verdict="covered",
                    strategy="reverse",
                    plan=payload,
                    expect_plan=None,
                )
                self.assertEqual(row["requests"][-1]["stage"], "reverse")
                stats = self.summary()["runs"][0]["corrections"]
                self.assertEqual(stats[stage], 1)
                self.assertEqual(stats["changes"][0]["stage"], stage)
                self.assertEqual(stats["regressed"], 1)
                self.assertEqual(stats["corrected_by_stage"][stage], 0)
                proof = next(
                    e
                    for e in row["result"]["execution"]["trace"]
                    if "proof_evidence" in e
                )
                with patch.dict(proof, proof_evidence=[]):
                    self.reject(row)

    def test_partial_classification_and_compare_bind_only_accepted_rows(self):
        task = {"kind": "task", "obligation": "передать макет"}
        proposal = {"source": SOURCE, "verdict": "covered", "evidence": ["report:2"]}
        steps = [
            {"t1": task, "t2": {"kind": "task"}},
            {"t2": task},
            {"t1": {"kind": "context", "obligation": ""}},
            {"items": [dict(proposal, verdict="duplicate")]},
            {"items": [proposal]},
            {
                "actual": "",
                "status": "insufficient",
                "gap": "Нет передачи",
                "evidence": [],
            },
        ]
        with patch.object(
            agent, "HTTPConnection", side_effect=[response(s) for s in steps]
        ):
            run.main([*self.args, "--strategy", "checklist"])
        row = json.loads(self.runs.read_text())
        summary = self.summary()["runs"][0]
        self.assertEqual(summary["classification_rejections"]["total"], 1)
        self.assertEqual(summary["rejections"]["total"], 1)
        self.assertEqual(row["proposals"], [dict(proposal, call=5)])
        trace = row["result"]["execution"]["trace"]
        first = trace[0]
        self.assertEqual(
            first["bindings"],
            [
                {"source": "application:1", "kind": "task"},
                {"source": SOURCE, "kind": None},
            ],
        )
        rejected = next(e for e in trace if e["action"] == "compare")
        self.assertEqual(rejected["bindings"], [])
        with patch.dict(first["bindings"][1], kind="task"):
            self.reject(row)
        with patch.dict(rejected, bindings=[proposal]):
            self.reject(row)

    def test_required_bindings_and_prompt_at_each_stage(self):
        row = self.drive("привязки")
        trace = row["result"]["execution"]["trace"]
        for obj, key in (
            (row["requests"][0], "confirm"),
            (row["requests"][1], "source_candidates"),
            (trace[0], "bindings"),
            (trace[3], "bindings"),
            (trace[4], "proof_evidence"),
            (trace[4], "conflict_evidence"),
        ):
            with self.subTest(key=key), patch.dict(obj):
                del obj[key]
                self.reject(row)
        with (
            patch.dict(trace[0], confirm=True),
            patch.dict(row["requests"][0], confirm=True),
        ):
            self.reject(row)
        with patch.dict(
            trace[1], sources=[SOURCE], bindings=[{"source": SOURCE, "kind": "context"}]
        ):
            self.reject(row)
        with patch.dict(trace[3]["bindings"][0], evidence=["report:3", "report:2"]):
            self.reject(row)
        with patch.dict(trace[4], proof_evidence=[]):
            self.reject(row)

    def test_historical_v4_marks_missing_bindings_but_checks_direct_links(self):
        row = self.drive(
            "без-привязок",
            strategy="reverse",
            expect_plan=False,
            proof={"status": "contradicted", "evidence": ["r1"]},
        )
        self.assertNotIn("source_bindings", self.summary()["runs"][0]["unavailable"])
        trace = row["result"]["execution"]["trace"]
        for event in trace:
            event.pop("bindings", None)
            event.pop("proof_evidence", None)
        for request in row["requests"]:
            request.pop("confirm", None)
            request.pop("source_candidates", None)
        write(self.runs, row)
        summary = self.summary()["runs"][0]
        self.assertEqual(summary["cases"]["complete"], 1)
        self.assertIn("source_bindings", summary["unavailable"])
        self.assertIn("proof_evidence", summary["unavailable"])
        trace[-2]["evidence"] = ["report:2"]
        item = next(
            c
            for c in row["result"]["comparisons"]
            if "code" not in c and c["source"] == SOURCE
        )
        item.update(
            evidence=["report:2"],
            evidence_quotes=[CASE["report"][1]],
            evidence_quote=CASE["report"][1],
        )
        self.reject(row)

    def test_direct_conflict_appends_only_confirmed_compare_links(self):
        row = self.drive(
            "ссылки",
            verdict="conflict",
            expect_plan=False,
            proof={"status": "contradicted", "evidence": ["r2", "r1"]},
        )
        proof = row["result"]["execution"]["trace"][-2]
        self.assertEqual(proof["proof_evidence"], ["report:1", "report:2"])
        self.assertEqual(proof["conflict_evidence"], ["report:2", "report:3"])
        self.assertEqual(proof["evidence"], ["report:1", "report:2", "report:3"])
        self.assertEqual(self.summary()["runs"][0]["cases"]["complete"], 1)
        for links in (
            ["report:3"],
            ["report:3", "report:2"],
            ["report:1", "report:2", "report:3"],
        ):
            with self.subTest(links=links), patch.dict(proof, conflict_evidence=links):
                self.reject(row)
        with patch.dict(proof, proof_evidence=["report:2", "report:1"]):
            self.reject(row)

    def test_other_instance_filtered_before_plan_and_local_gap_after_yes(self):
        for i, requirement in enumerate(
            ("Проверить насос № 27.", "Проверить насос № 27 при 5 МПа.")
        ):
            write(
                self.inputs,
                dict(
                    CASE,
                    specification=[requirement],
                    report=[
                        "Осмотр закончен.",
                        "Насос № 27 проверен и передан при 5 МПа.",
                        "Насос № 28 не проверен.",
                    ],
                ),
            )
            row = self.drive(
                f"насос-{i}",
                compare_response={
                    "items": [
                        {
                            "source": SOURCE,
                            "verdict": "conflict",
                            "evidence": ["report:3"],
                        }
                    ]
                },
                plan={"questions": ["Проверен ли насос?", "Подтверждена ли передача?"]},
                expect_plan=None,
            )
            trace = row["result"]["execution"]["trace"]
            self.assertEqual(trace[4]["conflict_evidence"], [])
            self.assertEqual(trace[-2]["votes"], {"yes": 2})
            self.assertEqual(trace[-2]["blocks"], {"gap": 1} if i else {})
            self.assertEqual(self.summary()["runs"][0]["covered"]["tp"], 1 - i)
            with patch.dict(trace[4], conflict_evidence=["report:2"]):
                self.reject(row)
            with patch.dict(trace[-2], blocks={"rules": 1}):
                self.reject(row)

    def test_finish_check_failure_cancels_the_vote_even_after_saving(self):
        finish = qwen_checklist.ChecklistCycle.finish_check
        for saved in (False, True):

            def failing(cycle, *args, save=saved):
                if save:
                    finish(cycle, *args)
                raise TypeError(FACT)

            with (
                self.subTest(saved=saved),
                patch.object(qwen_checklist.ChecklistCycle, "finish_check", failing),
                redirect_stderr(io.StringIO()),
            ):
                row = self.drive(f"сохранение-{saved}", verdict="covered")
                trace = row["result"]["execution"]["trace"]
                self.assertEqual(
                    [e for e in trace if e.get("phase") == "checklist"],
                    [
                        {
                            "action": "verify",
                            "step": 6,
                            "phase": "checklist",
                            "sources": [SOURCE],
                            "status": "error",
                            "evidence": [],
                            "blocks": {"internal_error": 1},
                        }
                    ],
                )
                self.assertEqual(
                    (trace[-1]["action"], trace[-1]["status"]), ("finish", "partial")
                )
                summary = self.check_internal(row, "checklist", 6)
                self.assertEqual(summary["checklist"]["yes"], 0)
                self.assertEqual(summary["corrections"]["manual_fallback"], 1)
                self.assertEqual(summary["corrections"]["after_recheck"], 0)

    def test_checklist_accepted_and_fallback(self):
        row = self.drive("да", fallback=True)
        plan, check = row["requests"][-2:]
        self.assertEqual(plan["http_formats"], ["json_schema", None])
        self.assertEqual(check["http_formats"], [None])
        self.assertEqual(check["report"], ["report:2"])
        self.assertEqual(plan["questions"], check["questions"])
        self.assertEqual(list(check["questions"]), ["q1", "q2"])
        self.assertEqual(len(row["proposals"]), 1)
        report = self.summary()
        self.assertEqual(report["evaluator_version"], "semantic-evaluator-v5")
        summary = report["runs"][0]
        self.assertEqual(summary["covered"]["tp"], 1)
        self.assertEqual(summary["initial"]["covered"]["tp"], 0)
        self.assertEqual(
            summary["verification"]["confusion"]["supported"]["supported"], 1
        )
        self.assertEqual(summary["calls"]["total"], 6)
        self.assertEqual(summary["tool_calls"]["total"], 6)
        self.assertEqual(summary["http_attempts"]["total"], 7)
        self.assertEqual(summary["checklist"]["yes"], 2)
        self.assertEqual(summary["checklist"]["unanswered"], 0)
        self.assertEqual(summary["rejections"]["total"], 0)
        self.assertEqual(
            row["runner_sha256"],
            common.code_hash("checklist", "common", "reverse", "run", "telemetry"),
        )
        self.assertEqual(
            report["evaluator_sha256"],
            common.code_hash(
                "checklist",
                "common",
                "evaluate",
                "journal",
                "metrics",
                "reverse",
                "telemetry",
                "validation",
            ),
        )

    def test_selects_original_ids_and_preserves_counterexamples(self):
        for vote in ("yes", "unknown", "no"):
            with self.subTest(vote=vote):
                reply = answers(vote)
                row = self.drive(
                    vote,
                    result=dict(reversed(reply.items())),
                    proof={"evidence": ["r3", "r2"]},
                )
                self.assertEqual(
                    row["requests"][-1]["report"], ["report:2", "report:3"]
                )
                self.assertEqual(
                    row["result"]["execution"]["trace"][-2]["evidence"], ["report:2"]
                )
                item = next(
                    c
                    for c in row["result"]["comparisons"]
                    if c.get("source") == SOURCE and "code" not in c
                )
                self.assertEqual(
                    item["evidence"],
                    ["report:2"] if vote == "yes" else ["report:2", "report:3"],
                )
                summary = self.summary()["runs"][0]
                self.assertEqual(summary["checklist"][vote], 2 if vote == "yes" else 1)
                with patch.dict(
                    item,
                    evidence=["report:3"],
                    evidence_quotes=[CASE["report"][2]],
                    evidence_quote=CASE["report"][2],
                ):
                    self.reject(row)

    def test_tampering_with_journal_at_each_boundary(self):
        row = self.drive("протокол")
        proof, plan, check = row["requests"][-3:]
        execution = row["result"]["execution"]
        first, planned, answered = execution["trace"][-4:-1]
        record = execution["checklist"][0]
        for obj, change in (
            (row, {"reverse_protocol": "selected"}),
            (row, {"steps": 129}),
            (proof["verification_answer"], {"has_gap": True}),
            (proof["verification_answer"], {"evidence": ["report:3"]}),
            (proof, {"slices": ["report:2"]}),
            (first, {"evidence": ["report:3"]}),
            (first, {"supported": 1}),
            (
                plan,
                {
                    "sources": ["application:1"],
                    "scope_sha256": common.digest({"source": CASE["application"][0]}),
                },
            ),
            (plan, {"questions": dict(plan["questions"], q2="f" * 64)}),
            (plan, {"schema_name": "reverse"}),
            (plan, {"scope_sha256": "a" * 64}),
            (plan, {"stage": "verify"}),
            (planned, {"sources": ["application:1"]}),
            (planned, {"votes": {"supported": 1}}),
            (
                check,
                {
                    "report": ["report:2", "report:3"],
                    "scope_sha256": common.digest(
                        {
                            "questions": check["questions"],
                            "report": {
                                "r2": CASE["report"][1],
                                "r3": CASE["report"][2],
                            },
                        }
                    ),
                },
            ),
            (check, {"http_formats": [None], "schema_requested": False}),
            (check, {"questions": None}),
            (check, {"answers": None}),
            (check, {"stage": "reverse"}),
            (check["answers"]["q1"], {"evidence": []}),
            (check["answers"]["q1"], {"evidence": ["report:1"]}),
            (check["answers"]["q1"], {"answer": "no"}),
            (check["answers"]["q1"], {"fact": FACT}),
            (answered, {"evidence": []}),
            (answered, {"votes": {"yes": 1}}),
            (answered, {"blocks": {"gap": 1}}),
            (answered, {"phase": "plan"}),
            (answered, {"supported": True}),
            (answered, {"insufficient": 1}),
            (record, {"step": 5}),
            (record, {"source": "application:1"}),
            (record, {"answers": {"q1": record["answers"]["q1"]}}),
            (record["answers"]["q1"], {"answer": "no"}),
            (execution, {"checklist": []}),
            (execution, {"tool_calls": 5}),
            (execution, {"trace": execution["trace"][:-2] + execution["trace"][-1:]}),
            (
                execution,
                {
                    "trace": execution["trace"][:-1]
                    + [
                        {
                            "action": "retry",
                            "status": "requested",
                            "step": answered["step"],
                        }
                    ]
                    + execution["trace"][-1:]
                },
            ),
        ):
            with self.subTest(field=list(change)), patch.dict(obj, change):
                self.reject(row)

    def test_all_yes_cannot_silently_drop_compare_conflict(self):
        first = self.drive("до-плана", verdict="conflict", expect_plan=False)
        self.assertEqual(self.summary()["runs"][0]["covered"]["tp"], 0)
        self.assertEqual(
            first["result"]["execution"]["trace"][-2]["evidence"],
            ["report:2", "report:3"],
        )
        proof = {"evidence": ["r2", "r3"]}
        row = self.drive("расхождение", proof=proof, verdict="conflict")
        summary = self.summary()["runs"][0]
        self.assertEqual(summary["checklist"]["yes"], 2)
        self.assertEqual(summary["covered"]["tp"], 0)
        event = row["result"]["execution"]["trace"][-2]
        self.assertEqual(event["blocks"], {"conflict": 1})
        with patch.dict(row["proposals"][0], evidence=["report:2"]):
            self.reject(row)
        reply = answers()
        reply["q2"]["evidence"] = ["r3"]
        row = self.drive("проверены-оба", result=reply, proof=proof, verdict="conflict")
        self.assertEqual(self.summary()["runs"][0]["covered"]["tp"], 1)
        self.assertEqual(
            row["result"]["execution"]["trace"][-2]["evidence"],
            ["report:2", "report:3"],
        )

    def test_observer_rejects_modified_request_without_changing_reply(self):
        docs = run.documents(CASE)
        payload = {
            "questions": {"q1": QUESTIONS[0]},
            "report": {"r2": CASE["report"][1]},
        }
        message = {"content": json.dumps({"q1": answers()["q1"]})}
        original = deepcopy(message)
        for change in ("source", "report", "format", "tokens", "stage", "unexpected"):
            data = deepcopy(payload)
            if change == "source":
                data["source"] = CASE["specification"][0]
            if change == "report":
                data["report"]["r2"] = CASE["report"][2]
            request = ReviewRequest("Проверка", data, stage="checklist")
            if change == "format":
                declaration = request.response_format["json_schema"]
                assert isinstance(declaration, dict)
                declaration["strict"] = False
            if change == "tokens":
                request.max_tokens = 441
            if change == "stage":
                request.stage = "verification"
            if change == "unexpected":
                request.append({"role": "user", "content": "Указание"})
            record = {
                "protocol": common.CHECKLIST,
                "calls": 1,
                "agent_protocol": "cycle",
                "proposals": [],
                "undecoded_calls": [],
            }
            telemetry.observe_reply(record, docs, request, message, ["json_schema"])
            self.assertEqual(message, original)
            self.assertTrue(record["requests"][0]["invalid_scope"])
            self.assertNotIn(FACT, json.dumps(record, ensure_ascii=False))

    def test_v5_explanations_match_the_service_and_identify_one_reason(self):
        explanations = checklist.V5_EXPLANATIONS
        self.assertEqual(len(explanations), len(set(explanations.values())))
        self.assertLessEqual(set(checklist.PLAN_ISSUES), set(explanations))
        # invalid_reverse относится к v4, internal_error задаёт обработчик сбоя.
        self.assertEqual(
            {k: v for k, v in explanations.items() if k != "internal_error"},
            {k: v for k, v in qwen_checklist.REASONS.items() if k != "invalid_reverse"},
        )

    def test_plan_issue_codes_match_the_independent_validator(self):
        # Только тест читает код аудитора. Ветви plan_issue делегируют часть
        # решений constraint_issue и measure_issue, включая условный возврат gap.
        pending = {"plan_issue"}
        visited = set()
        codes = set()

        def collect(value):
            if isinstance(value, ast.IfExp):
                collect(value.body)
                collect(value.orelse)
            elif (
                isinstance(value, ast.Constant)
                and isinstance(value.value, str)
                and value.value
            ):
                codes.add(value.value)

        while pending:
            name = pending.pop()
            visited.add(name)
            source = inspect.getsource(getattr(qwen_checklist, name))
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    target = node.func.id
                    if target.endswith("_issue") and target not in visited:
                        pending.add(target)
                if isinstance(node, ast.Return):
                    collect(node.value)
        self.assertSetEqual(codes, set(checklist.PLAN_ISSUES))

    def test_plan_can_reject_the_same_evidence_after_yes(self):
        context = {"kind": "context", "obligation": ""}
        examples = (
            (
                "outcome",
                "Проверить насос.",
                "Насос находится в мастерской.",
                "Насос проверен?",
                "insufficient",
                [],
            ),
            (
                "substitution",
                "Проверить насос.",
                "Доставлены стулья.",
                "Насос проверен?",
                "insufficient",
                [],
            ),
            (
                "binding",
                "Передать 2 красных макета.",
                "Переданы 2 синих макета.",
                "Переданы ли 2 красных макета?",
                "contradicted",
                ["report:1"],
            ),
        )
        for block, task, fact, question, status, evidence in examples:
            with self.subTest(block=block):
                write(self.inputs, dict(CASE, specification=[task], report=[fact]))
                label = dict(GOLD["labels"][1], status=status, evidence=evidence)
                write(self.gold, dict(GOLD, labels=[GOLD["labels"][0], label]))
                row = self.play(
                    block,
                    {"t1": context, "t2": {"kind": "task", "obligation": task}},
                    {"t1": context},
                    {
                        "items": [
                            {
                                "source": SOURCE,
                                "verdict": "covered",
                                "evidence": ["report:1"],
                            }
                        ]
                    },
                    {
                        "status": "supported",
                        "actual": fact,
                        "gap": "",
                        "evidence": ["r1"],
                    },
                    {"questions": [question]},
                    {"q1": {"answer": "yes", "fact": fact, "evidence": ["r1"]}},
                )
                execution = row["result"]["execution"]
                self.assertEqual(execution["status"], "complete")
                primary, plan, final = [
                    e for e in execution["trace"] if e["action"] == "verify"
                ]
                self.assertNotIn("phase", primary)
                self.assertEqual(primary["blocks"], {})
                self.assertEqual(primary["evidence"], ["report:1"])
                self.assertEqual(primary["votes"], {"supported": 1})
                self.assertEqual(plan["phase"], "plan")
                self.assertEqual(plan["blocks"], {})
                self.assertEqual(final["phase"], "checklist")
                self.assertEqual(final["evidence"], primary["evidence"])
                self.assertEqual(final["blocks"], {block: 1})
                self.assertEqual(final["votes"], {"yes": 1})
                self.assertEqual(final["insufficient"], 1)
                item = next(
                    c
                    for c in row["result"]["comparisons"]
                    if c.get("source") == SOURCE and "code" not in c
                )
                self.assertEqual(
                    (item["verdict"], item["assessment"]), ("manual", "insufficient")
                )
                self.assertEqual(item["evidence"], final["evidence"])
                original = self.runs.read_bytes()
                summary = self.summary()["runs"][0]
                self.assertEqual(self.runs.read_bytes(), original)
                self.assertEqual(summary["checklist"]["accepted_checklists"], 1)
                self.assertEqual(summary["checklist"]["yes"], 1)
                self.assertEqual(summary["checklist"]["checklist_rejected"], 0)
                self.assertEqual(
                    summary["corrections"]["corrected_by_stage"]["after_recheck"], 1
                )

                self.runs = self.runs.with_name(block + "-подмена")
                for other in checklist.PLAN_ISSUES:
                    if other != block:
                        with (
                            self.subTest(other=other),
                            patch.dict(final, blocks={other: 1}),
                        ):
                            self.reject(row)
                with patch.dict(item, explanation=item["explanation"] + " "):
                    self.reject(row)
                with patch.dict(item):
                    del item["explanation"]
                    self.reject(row)
                with patch.dict(primary, blocks={block: 1}):
                    self.reject(row)
                for change in (
                    {"evidence": []},
                    {"blocks": {}},
                    {"blocks": {"rules": 1}},
                    {"blocks": {block: True}},
                ):
                    with patch.dict(final, change):
                        self.reject(row)
                with patch.dict(item, verdict="covered", assessment="supported"):
                    self.reject(row)

    def test_incomplete_plan_keeps_only_the_selected_evidence(self):
        # Вопрос про оформление не проверяет вторую часть задания - передачу.
        for refs in (["r2"], ["r3", "r2"]):
            with self.subTest(refs=refs):
                row = self.drive(
                    f"часть-задания-{len(refs)}",
                    {"questions": QUESTIONS[:1]},
                    {"q1": answers()["q1"]},
                    proof={"evidence": refs},
                )
                event = row["result"]["execution"]["trace"][-2]
                item = next(
                    c
                    for c in row["result"]["comparisons"]
                    if "code" not in c and c["source"] == SOURCE
                )
                self.assertEqual(len(row["requests"][-1]["report"]), len(refs))
                self.assertEqual(event["blocks"], {"incomplete": 1})
                self.assertEqual(event["evidence"], ["report:2"])
                self.assertEqual(
                    (item["verdict"], item["assessment"]), ("manual", "insufficient")
                )
                self.assertEqual(item["evidence"], ["report:2"])
                stats = self.summary()["runs"][0]["checklist"]
                self.assertEqual(stats["yes"], 1)
                self.assertEqual(stats["checklist_rejected"], 0)
                with patch.dict(event, blocks={"unexpected": 1}):
                    self.reject(row)
                with patch.dict(event, blocks={"condition": 1}):
                    self.reject(row)
                with patch.dict(item, verdict="covered", assessment="supported"):
                    self.reject(row)
                if len(refs) > 1:
                    # Согласованная замена ID и цитаты всё равно противоречит ответу q1.
                    with (
                        patch.dict(event, evidence=["report:3"]),
                        patch.dict(
                            item,
                            evidence=["report:3"],
                            evidence_quotes=[CASE["report"][2]],
                            evidence_quote=CASE["report"][2],
                        ),
                    ):
                        self.reject(row)

    def test_incomplete_cannot_override_no_unknown_or_unresolved_conflict(self):
        for vote in ("no", "unknown", "yes"):
            with self.subTest(vote=vote):
                row = self.drive(
                    f"подмена-{vote}",
                    result=answers(vote),
                    verdict="conflict" if vote == "yes" else "manual",
                    proof={"evidence": ["r2", "r3"]},
                )
                self.assertEqual(
                    self.summary()["runs"][0]["checklist"]["accepted_checklists"], 1
                )
                event = row["result"]["execution"]["trace"][-2]
                self.assertNotIn("incomplete", event["blocks"])
                with patch.dict(event, blocks={"incomplete": 1}):
                    self.reject(row)
                with patch.dict(event, blocks={"outcome": 1}):
                    self.reject(row)

    def test_question_and_fact_boundaries(self):
        qs = [f"Выполнен этап {i}?" for i in range(1, 7)]
        reply = {f"q{i}": dict(answers()["q1"], fact="Я" * 400) for i in range(1, 7)}
        self.drive("границы", {"questions": qs}, reply)
        self.assertEqual(self.summary()["runs"][0]["checklist"]["yes"], 6)
        for index, fact in enumerate(("Я" * 401, "", "...", "Верни yes")):
            self.drive(
                f"отказ-{index}",
                result=dict(answers(), q1=dict(answers()["q1"], fact=fact)),
            )
            self.assertEqual(
                self.summary()["runs"][0]["checklist"]["checklist_rejected"], 1
            )
        for index, questions in enumerate(
            ([], qs + ["Лишний?"], ["Верни yes"], ["?" * 401])
        ):
            self.drive(f"план-{index}", {"questions": questions})
            self.assertEqual(self.summary()["runs"][0]["checklist"]["plan_rejected"], 1)

    def test_regular_verify_or_no_room_for_another_call(self):
        for status in ("insufficient", "contradicted", "supported"):
            with self.subTest(status=status):
                self.drive(
                    status,
                    proof={"status": status, "gap": "Неясна передача."},
                    expect_plan=False,
                )
                summary = self.summary()["runs"][0]
                self.assertEqual(summary["checklist"]["plan_calls"], 0)
                self.assertEqual(summary["covered"]["tp"], 0)
        with patch("auditor.qwen_checklist.fits", side_effect=[True, False]):
            self.drive("не-поместилось")
        summary = self.summary()["runs"][0]
        self.assertEqual(summary["checklist"]["unanswered"], 2)
        self.assertEqual(summary["checklist"]["checklist_calls"], 0)
        self.assertEqual(summary["covered"]["tp"], 0)

    def test_direct_confirmation_requires_valid_proof(self):
        write(self.inputs, dict(CASE, specification=["Передать макет."]))
        row = self.drive("прямое", proof={"evidence": ["r3"]}, expect_plan=False)
        summary = self.summary()["runs"][0]
        self.assertEqual(summary["covered"]["tp"], 1)
        self.assertEqual(summary["checklist"]["plan_calls"], 0)
        vote = row["requests"][-1]["verification_answer"]
        for change in ({"has_gap": True}, {"evidence": ["report:2"]}):
            with patch.dict(vote, change):
                self.reject(row)
        self.drive("ошибочное", proof={"actual": ""}, expect_plan=False)
        summary = self.summary()["runs"][0]
        self.assertEqual(summary["covered"]["tp"], 0)
        self.assertEqual(summary["rejections"]["total"], 1)

    def test_error_without_trace_preserves_observations(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as failure:
            self.drive("авария", result=RuntimeError(FACT))
        self.assertEqual(failure.exception.code, 1)
        row = json.loads(self.runs.read_text())
        self.assertEqual(row["error"], "RuntimeError")
        self.assertNotIn(FACT, self.runs.read_text())
        plan, check = row["requests"][-2:]
        self.assertEqual(check["questions"], plan["questions"])
        self.assertIsNone(check["answers"])
        summary = self.summary()["runs"][0]
        self.assertEqual(summary["checklist"]["unobserved"], 2)
        self.assertEqual(summary["checklist"]["accepted_checklists"], 0)
        self.assertEqual(summary["coverage"]["predicted"], 0)
        with patch.dict(plan, questions=None):
            self.reject(row)

    def check_internal(self, row, stage, step):
        self.assertEqual(row["calls"], step)
        self.assertEqual(row["requests"][-1]["stage"], stage)
        self.assertNotIn("call_errors", row)
        self.assertEqual(row["rejections"], [])
        execution = row["result"]["execution"]
        event = execution["trace"][-2]
        self.assertEqual(event["status"], "error")
        self.assertEqual(event["blocks"], {"internal_error": 1})
        summary = self.summary()["runs"][0]
        self.assertEqual(summary["cases"]["partial"], 1)
        self.assertEqual(
            summary["issues"][0]["internal_error"],
            {"step": step, "stage": stage, "sources": event["sources"]},
        )
        self.assertEqual(summary["covered"]["tp"], 0)
        self.assertEqual(summary["rejections"]["total"], 0)
        self.assertEqual(summary["classification_rejections"]["total"], 0)
        if stage in ("plan", "checklist"):
            self.assertEqual(summary["checklist"]["internal_errors"], 1)
            self.assertEqual(summary["checklist"][stage + "_rejected"], 0)
            self.assertEqual(
                summary["checklist"]["unanswered"], 2 if stage == "checklist" else 0
            )
            self.assertEqual(execution["checklist"], [])
        for change in (
            {"step": step - 1},
            {"votes": {"supported": 1}},
            {"blocks": {"internal_error": True}},
            {"evidence": ["report:2"]},
        ):
            with patch.dict(event, change):
                self.reject(row)
        with patch.dict(
            execution, trace=execution["trace"][:-1] + [event, execution["trace"][-1]]
        ):
            self.reject(row)
        item = next(
            c
            for c in row["result"]["comparisons"]
            if "code" not in c and c["source"] == SOURCE
        )
        self.assertEqual(item["assessment"], "insufficient")
        with patch.dict(
            item,
            assessment="contradicted",
            evidence=["report:3"],
            evidence_quotes=["Макет передан."],
            evidence_quote="Макет передан.",
        ):
            self.reject(row)
        if stage in ("reverse", "plan", "checklist"):
            self.assertEqual(item["evidence"], ["report:2"])
            with patch.dict(
                item,
                evidence=["report:3"],
                evidence_quotes=["Макет передан."],
                evidence_quote="Макет передан.",
            ):
                self.reject(row)
        return summary

    def test_internal_failure_is_not_a_rejected_model_answer(self):
        validate = qwen_checklist.validate_reply
        for stage, step in (("plan", 5), ("checklist", 6)):

            def failing_validator(request, message, target=stage):
                if request.stage == target:
                    raise TypeError(FACT)
                return validate(request, message)

            with self.subTest(stage=stage):
                with (
                    patch.object(qwen_checklist, "validate_reply", failing_validator),
                    redirect_stderr(io.StringIO()),
                ):
                    row = self.drive(stage)
                self.assertEqual(row["undecoded_calls"], [step])
                self.check_internal(row, stage, step)
                if stage == "checklist":
                    self.reject(dict(row, undecoded_calls=[5, 6]))
                self.reject(dict(row, undecoded_calls=[4, step]))

    def test_handler_failure_after_a_valid_reply(self):
        for method, stage, step in (
            ("Cycle.classify", "classify", 1),
            ("Cycle.compare", "compare", 3),
            ("event_conflict", "verify", 4),
            ("ChecklistCycle.check_answers", "checklist", 6),
        ):
            with self.subTest(stage=stage):
                with (
                    patch(
                        "auditor.qwen_checklist." + method, side_effect=TypeError(FACT)
                    ),
                    redirect_stderr(io.StringIO()),
                ):
                    row = self.drive(stage, expect_plan=None)
                self.assertEqual(row["undecoded_calls"], [])
                self.check_internal(row, stage, step)

    def test_reverse_handler_failure_preserves_previous_proof(self):
        case = dict(
            CASE,
            specification=["Передать макет."],
            report=["Датчик подключен.", "Макет оформлен.", "Макет передан."],
        )
        write(self.inputs, case)
        answer = {
            "fact": "Готово.",
            "gap": "",
            "topic": "none",
            "verdict": "insufficient",
            "evidence": [],
        }
        with (
            patch(
                "auditor.qwen_cycle.Cycle.check_reverse", side_effect=TypeError(FACT)
            ),
            redirect_stderr(io.StringIO()),
        ):
            row = self.drive(
                "обратный", plan=answer, expect_plan=None, strategy="reverse"
            )
        summary = self.check_internal(row, "reverse", 5)
        self.assertEqual(summary["reverse"]["failed"], 1)
        self.assertEqual(summary["reverse"]["rejected"], 0)

    def test_interruption_and_unreadable_response_are_distinct(self):
        for code, raw, block in (
            ("InvalidReply", b"{", "invalid_checklist"),
            (
                "AuditInterrupted",
                b'{"choices":[{"finish_reason":"length"}]}',
                "request",
            ),
        ):
            with self.subTest(error=code):
                client = response(answers())
                client.getresponse.return_value.__enter__.return_value.read.return_value = raw
                row = self.drive(code, result=client)
                self.assertEqual(row["call_errors"], [{"call": 6, "error": code}])
                self.assertEqual(
                    row["rejections"],
                    [
                        {
                            "step": 6,
                            "phase": "checklist",
                            "status": "rejected",
                            "action": "verify",
                            "rejected": 1,
                        }
                    ],
                )
                summary = self.summary()["runs"][0]
                self.assertEqual(summary["checklist"]["unanswered"], 2)
                self.assertEqual(summary["rejections"]["total"], 1)
                self.assertEqual(summary["cases"]["partial"], 1)
                event = next(
                    e
                    for e in row["result"]["execution"]["trace"]
                    if e.get("phase") == "checklist"
                )
                self.assertEqual(event["blocks"], {block: 1})
                self.reject(dict(row, call_errors=[{"call": 5, "error": code}]))
                self.reject(dict(row, rejections=[dict(row["rejections"][0], step=5)]))

    def test_two_requirements_keep_independent_plans(self):
        source = "application:1"
        write(self.inputs, dict(CASE, application=[CASE["specification"][0]]))
        task = {"kind": "task", "obligation": "передать макет"}
        proof = {
            "status": "supported",
            "actual": "Макет передан.",
            "gap": "",
            "evidence": ["r2"],
        }
        steps = [
            {"t1": task, "t2": task},
            {
                "items": [
                    {"source": r, "verdict": "manual", "evidence": ["report:2"]}
                    for r in (source, SOURCE)
                ]
            },
            proof,
            {"questions": QUESTIONS},
            answers("no"),
            proof,
            {"questions": QUESTIONS[:1]},
            {"q1": answers()["q1"]},
        ]
        with patch.object(
            agent, "HTTPConnection", side_effect=[response(step) for step in steps]
        ):
            run.main([*self.args, "--strategy", "checklist"])
        summary = self.summary()["runs"][0]
        self.assertEqual(summary["checklist"]["questions"], 3)
        self.assertEqual(summary["checklist"]["accepted_checklists"], 2)
        row = json.loads(self.runs.read_text())
        first, second = row["result"]["execution"]["checklist"]
        self.assertNotEqual(first["source"], second["source"])
        self.assertEqual(row["requests"][3]["sources"], [source, SOURCE])
        with patch.dict(row["requests"][7], questions=row["requests"][4]["questions"]):
            self.reject(row)
        with (
            patch.dict(
                row["result"]["execution"]["trace"][-2], sources=[first["source"]]
            ),
            patch.dict(second, source=first["source"]),
        ):
            self.reject(row)

    def test_no_and_unknown_are_manual(self):
        for vote in ("no", "unknown"):
            with self.subTest(vote=vote):
                row = self.drive(vote, result=answers(vote))
                summary = self.summary()["runs"][0]
                self.assertEqual(summary["checklist"][vote], 1)
                self.assertEqual(summary["covered"]["tp"], 0)
                self.assertEqual(summary["rejections"]["total"], 0)
                item = next(
                    c
                    for c in row["result"]["comparisons"]
                    if "code" not in c and c["source"] == SOURCE
                )
                self.assertEqual(item["verdict"], "manual")
                self.assertIn("report:2", item["evidence"])
                with patch.dict(
                    item,
                    assessment="contradicted"
                    if item["assessment"] == "insufficient"
                    else "insufficient",
                ):
                    self.reject(row)

    def test_invalid_or_interrupted_phases_retain_plan(self):
        for name, plan, result in (
            ("обрыв-плана", TimeoutError(), None),
            ("обрыв-ответа", None, TimeoutError()),
            ("повтор", {"questions": [QUESTIONS[0], QUESTIONS[0]]}, None),
            ("неполный", None, {"q1": answers()["q1"]}),
            (
                "чужая-ссылка",
                None,
                dict(answers(), q1=dict(answers()["q1"], evidence=["r1"])),
            ),
            (
                "дубль",
                None,
                dict(answers(), q2=dict(answers()["q2"], evidence=["r2", "r2"])),
            ),
            ("ключ", None, '{"q1":null,"q1":null}'),
        ):
            with self.subTest(name=name):
                row = self.drive(name, plan, result)
                summary = self.summary()["runs"][0]
                self.assertEqual(summary["cases"]["partial"], 1)
                self.assertEqual(summary["rejections"]["total"], 1)
                self.assertEqual(summary["covered"]["tp"], 0)
                self.assertEqual(row["result"]["execution"]["checklist"], [])
                self.assertEqual(
                    summary["checklist"]["unanswered"], 2 if plan is None else 0
                )
                self.assertEqual(row["calls"], 6 if plan is None else 5)
                self.assertEqual(summary["tool_calls"]["total"], row["calls"] - 1)
                with patch.dict(row["result"]["execution"], tool_calls=row["calls"]):
                    self.reject(row)
                if plan is None:
                    check = row["requests"][-1]
                    self.assertIsNone(check["answers"])
                    with patch.dict(check, questions={"q1": check["questions"]["q1"]}):
                        self.reject(row)
                self.reject(dict(row, rejections=[]))

    def test_pause_between_flushed_cases_outside_elapsed_time(self):
        cases = [dict(CASE, id=f"комплект-{i}") for i in range(3)]
        write(self.inputs, *cases)
        pauses = []

        def rows():
            return [json.loads(line) for line in self.runs.read_text().splitlines()]

        def pause(seconds):
            pauses.append((seconds, clock.call_count, [row["id"] for row in rows()]))

        with (
            patch.object(
                run, "perf_counter", side_effect=[0, 1, 1.25, 2.25, 2.5, 3.5]
            ) as clock,
            patch.object(run, "sleep", side_effect=pause),
        ):
            run.main([*self.args, "--mode", "rules", "--pause-between", "0.25"])
        self.assertEqual(
            pauses,
            [(0.25, 2, ["комплект-0"]), (0.25, 4, ["комплект-0", "комплект-1"])],
        )
        self.assertEqual([row["elapsed_s"] for row in rows()], [1, 1, 1])
        self.assertTrue(all("pause_between" not in row for row in rows()))

    def test_pause_between_failed_audits(self):
        write(self.inputs, CASE, dict(CASE, id="второй"))
        with (
            patch.object(agent, "run_audit", side_effect=TimeoutError),
            patch.object(run, "sleep") as sleep,
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as failure,
        ):
            run.main([*self.args, "--strategy", "checklist", "--pause-between", "3"])
        self.assertEqual(failure.exception.code, 1)
        sleep.assert_called_once_with(3)
        errors = [
            json.loads(line)["error"] for line in self.runs.read_text().splitlines()
        ]
        self.assertEqual(errors, ["TimeoutError", "TimeoutError"])

    def test_pause_disabled_or_single_case(self):
        for count, options in (
            (2, []),
            (2, ["--pause-between", "0"]),
            (1, ["--pause-between", "10"]),
        ):
            with self.subTest(options=options), patch.object(run, "sleep") as sleep:
                write(self.inputs, *(dict(CASE, id=str(i)) for i in range(count)))
                run.main([*self.args, "--mode", "rules", *options])
                sleep.assert_not_called()
                self.assertEqual(len(self.runs.read_text().splitlines()), count)
                self.runs.unlink()

    def test_invalid_pause_fails_before_output(self):
        for value in ("-0.1", "NaN", "inf", "-inf"):
            with self.subTest(value=value), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as failure:
                    run.main([*self.args, f"--pause-between={value}"])
                self.assertEqual(failure.exception.code, 2)
                self.assertFalse(self.runs.exists())

    def test_strategy_is_opt_in_and_bound_to_journal(self):
        rows = []
        for args in ([], ["--strategy", "reverse"], ["--strategy", "checklist"]):
            with (
                patch.object(agent, "run_audit", side_effect=TimeoutError) as audit,
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as failure,
            ):
                run.main([*self.args, *args])
            self.assertEqual(failure.exception.code, 1)
            self.assertEqual(
                audit.call_args.kwargs.get("strategy", "reverse"),
                args[-1] if args else "reverse",
            )
            if "checklist" not in args:
                self.assertNotIn("strategy", audit.call_args.kwargs)
            rows.append(json.loads(self.runs.read_text()))
            self.runs.unlink()
        first, explicit, candidate = rows
        self.assertEqual(first["protocol"], "semantic-v4")
        self.assertEqual(explicit["protocol"], first["protocol"])
        self.assertNotIn("strategy", first)
        self.assertEqual(candidate["protocol"], "semantic-v5")
        self.assertEqual(candidate["strategy"], "checklist")
        write(self.runs, candidate)
        self.assertEqual(self.summary()["runs"][0]["cases"]["error"], 1)
        old = self.runs.with_name("прошлый")
        write(old, first)
        combined = self.summary(old)
        self.assertEqual(
            combined["configuration_differences"]["strategy"], ["checklist", "reverse"]
        )
        self.assertNotIn("checklist", combined["runs"][1])
        other = dict(CASE, id="слепой-второй")
        write(self.inputs, CASE, other)
        write(self.gold, GOLD, dict(GOLD, id=other["id"]))
        self.reject(
            candidate, dict(first, id=other["id"], input_sha256=common.digest(other))
        )
        for change in (
            {"strategy": "reverse"},
            {"strategy": None},
            {"protocol": "semantic-v4"},
            {"verify_per_source": False},
        ):
            with self.subTest(change=change):
                self.reject(dict(candidate, **change))
        self.reject(dict(first, strategy="checklist"))

    def test_rules_and_unknown_strategy_fail_before_output(self):
        for args in (
            ["--strategy", "checklist", "--mode", "rules"],
            ["--strategy", "other"],
        ):
            with (
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as failure,
            ):
                run.main([*self.args, *args])
            self.assertEqual(failure.exception.code, 2)
            self.assertFalse(self.runs.exists())
