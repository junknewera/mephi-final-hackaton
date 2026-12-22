import json
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Event, Thread
from time import monotonic, sleep
from unittest.mock import Mock, patch

from auditor.agent import AuditInterrupted, InvalidReply, Qwen, run_audit
from auditor.web import create_app
from tests import test_qwen_cycle as cycle

ATTACHMENT = "specification:3"  # Требование о выгрузке журнала в примере sample.
SERVER_DETAIL = "private-upstream-detail"


def completion(*, finish_reason=None, **message):
    choice = {"message": message}
    if finish_reason is not None:
        choice["finish_reason"] = finish_reason
    return 200, json.dumps({"choices": [choice]}).encode()


@contextmanager
def local_qwen():
    class Handler(BaseHTTPRequestHandler):
        reply: tuple[int, bytes | None]
        initial: list[tuple[int, bytes | None]]
        served = Event()

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            status, body = self.initial.pop(0) if self.initial else self.reply
            if body is not None:  # None обрывает соединение до заголовков.
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            self.served.set()

        def log_message(self, format, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        Handler.initial = []
        settings = {
            "QWEN_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
            "QWEN_MODEL": "loopback",
            "QWEN_REQUEST_TIMEOUT": "2",
            "AUDIT_TIMEOUT": "5",
            "AUDIT_MAX_STEPS": "6",
        }
        thread = Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            with patch.dict("os.environ", settings):
                yield Handler
        finally:
            server.shutdown()
            thread.join()


class QwenTransportTests(unittest.TestCase):
    def run_job(self, client, example, mode):
        response = client.post("/api/jobs", data={"example": example, "mode": mode})
        self.assertEqual(response.status_code, 202, response.json)
        job_id = response.json["id"]
        deadline = monotonic() + 10
        while monotonic() < deadline:
            response = client.get(f"/api/jobs/{job_id}")
            self.assertEqual(response.status_code, 200)
            state = response.json
            assert isinstance(state, dict)
            self.assertEqual(state["id"], job_id)
            if state["status"] not in {"queued", "running"}:
                return state
            sleep(0.02)
        raise AssertionError(f"Проверка {job_id} не завершилась")

    def check_failures(self, **cases):
        with local_qwen() as stub:
            client = create_app().test_client()
            partials = {}
            for case, reply in cases.items():
                with self.subTest(case=case):
                    stub.reply = reply
                    stub.served.clear()
                    state = self.run_job(client, "sample", "qwen")
                    self.assertTrue(stub.served.wait(1), "Нет ответа HTTP-заглушки")
                    self.check_partial(state)
                    self.assertNotIn(state["id"], partials)
                    partials[state["id"]] = state

            corrected = self.run_job(client, "corrected", "rules")
            self.assertNotIn(corrected["id"], partials)
            self.assertEqual(corrected["status"], "done", corrected.get("error"))
            result = corrected["result"]
            costs = [c for c in result["calculations"] if c["operation"] == "product"]
            self.assertEqual([c["delta"] for c in costs], ["0.00"])
            self.assertNotIn("amount", [f["type"] for f in result["findings"]])
            for job_id, partial in partials.items():
                download = client.get(f"/api/jobs/{job_id}/result.json")
                self.assertEqual(download.status_code, 200)
                self.assertEqual(download.json, partial)

    def check_partial(self, state):
        self.assertEqual(state["status"], "partial", state.get("error"))
        result = state["result"]
        execution = result["execution"]
        self.assertEqual(execution["source"], "qwen")
        self.assertEqual(execution["status"], "partial")
        self.assertTrue(execution["reason"].strip())
        unreviewed = result["coverage"]["semantic"]["unreviewed"]
        self.assertIn(ATTACHMENT, unreviewed)
        missing = [f for f in result["findings"] if f["type"] == "missing"]
        self.assertTrue(any(ATTACHMENT in f["sources"] for f in missing))

        parts = [part for doc in state["documents"] for part in doc["content"]]
        cells = {c["id"]: c for part in parts for c in part.get("cells", [])}
        refs = {part["id"] for part in parts} | cells.keys()
        self.assertLessEqual(set(unreviewed), refs)
        for item in result["findings"] + result["calculations"]:
            self.assertTrue(item["sources"])
            self.assertLessEqual(set(item["sources"]), refs)
        for item in result["comparisons"]:
            self.assertLessEqual({item["source"], *item["evidence"]}, refs)

        amounts = [f for f in result["findings"] if f["type"] == "amount"]
        self.assertEqual(len(amounts), 1)
        cost = amounts[0]["calculation"]
        self.assertIn(cost, result["calculations"])
        self.assertEqual(cost["computed"], "24000.00")
        self.assertEqual(cost["claimed"], "30000.00")
        self.assertEqual(cost["delta"], "6000.00")
        self.assertCountEqual(amounts[0]["sources"], cost["sources"])
        self.assertCountEqual(
            [cells[ref]["number"] for ref in cost["sources"]], ["12", "2000", "30000"]
        )

    def test_http_errors_and_disconnect(self):
        self.check_failures(
            rate_limit=(429, b'{"error":"rate limited"}'),
            bad_gateway=(502, b"Bad Gateway"),
            disconnect=(200, None),
        )

    def test_unusable_completions(self):
        self.check_failures(
            truncated_json=(200, b'{"choices":['),
            null_choice=(200, b'{"choices":[null]}'),
            broken_tool=completion(tool_calls=[{"id": "bad", "function": None}]),
        )

    def test_duplicate_keys_are_invalid_at_any_http_response_depth(self):
        cases = {
            "root": b'{"choices":[],"choices":[{"message":{}}]}',
            "choice": b'{"choices":[{"message":{},"message":{}}]}',
            "refusal": b'{"choices":[{"message":{"refusal":{"code":1,"code":2}}}]}',
            "tool": b'{"choices":[{"message":{"tool_calls":[{"id":"a","id":"a"}]}}]}',
        }
        with local_qwen() as stub:
            client = Qwen.from_env()
            prompt = [{"role": "user", "content": "Проверь комплект."}]
            for case, body in cases.items():
                with self.subTest(case=case):
                    stub.reply = 200, body
                    with self.assertRaises(InvalidReply):
                        client(prompt)

            # Одинаковые поля в разных объектах допустимы.
            choices = [{"message": cycle.message(cycle.item(1, i))} for i in (1, 2)]
            stub.reply = 200, json.dumps({"choices": choices}).encode()
            self.assertEqual(client(prompt), choices[0]["message"])

    def test_ambiguous_message_cannot_confirm_checklist_in_either_order(self):
        source = "Закрепить панель и проверить переключатель."
        rows = ["Панель закреплена.", "Переключатель проверен."]
        docs = cycle.documents([source], rows)
        plan = {"questions": ["Панель закреплена?", "Переключатель проверен?"]}
        initial = [
            completion(**cycle.classification(source)),
            completion(**cycle.message(cycle.item(1, 1, 2))),
            completion(**cycle.proof_reply("supported", 1, 2)),
            completion(content=json.dumps(plan)),
        ]
        answers = {
            "q1": {"answer": "yes", "evidence": ["r1"], "fact": rows[0]},
            "q2": {"answer": "yes", "evidence": ["r2"], "fact": rows[1]},
        }
        disputed = {"answer": "no", "evidence": ["r2"], "fact": "Проверка отменена."}
        yes = ("content", json.dumps(answers))
        no = ("content", json.dumps({**answers, "q2": disputed}))
        refusal = ("refusal", SERVER_DETAIL)
        clear = (r"ref\u0075sal", None)
        cases = {
            "valid": (clear, yes),
            "positive first": (yes, no),
            "positive last": (no, yes),
            "refusal first": (refusal, yes, clear),
            "refusal last": (clear, yes, refusal),
        }
        with local_qwen() as stub:
            for case, pairs in cases.items():
                with self.subTest(case=case):
                    stub.initial[:] = initial
                    # Словарь потерял бы дубли ещё до отправки.
                    fields = ",".join(f'"{k}":{json.dumps(v)}' for k, v in pairs)
                    body = '{"choices":[{"message":{' + fields + "}}]}"
                    stub.reply = 200, body.encode()
                    trace = Mock()
                    result = run_audit(
                        docs,
                        Qwen.from_env(),
                        lambda _: None,
                        trace,
                        strategy="checklist",
                    )
                    self.assertFalse(stub.initial)
                    execution = result["execution"]
                    (decision,) = cycle.semantic(result)
                    if case == "valid":
                        self.assertEqual(execution["status"], "complete")
                        self.assertEqual(decision["verdict"], "covered")
                        self.assertTrue(execution["checklist"])
                        continue
                    self.assertEqual(execution["status"], "partial")
                    self.assertEqual(decision["verdict"], "manual")
                    self.assertEqual(execution["checklist"], [])
                    for detail in (source, *rows, SERVER_DETAIL):
                        self.assertNotIn(detail, str(execution))
                        self.assertNotIn(detail, str(trace.call_args_list))

    def test_refused_proof_cannot_confirm_work_or_trigger_another_attempt(self):
        docs = cycle.documents(["Проверить вентилятор."], ["Вентилятор проверен."])
        task = cycle.classification("Проверить вентилятор")
        proof = cycle.proof_reply("supported", 1, actual="Вентилятор проверен.")
        cases = {
            "success": {"finish_reason": "stop", "refusal": None},
            "filtered": {"finish_reason": "content_filter"},
            "truncated": {"finish_reason": "length"},
            "refused": {"finish_reason": "stop", "refusal": SERVER_DETAIL},
            "aborted": {"finish_reason": SERVER_DETAIL},
        }
        with local_qwen() as stub:
            for case, flags in cases.items():
                with self.subTest(case=case):
                    stub.initial = [
                        completion(refusal="", **task),
                        completion(**cycle.message(cycle.item(1, 1))),
                        completion(**proof, **flags),
                    ]
                    # Лишний повтор получил бы положительный ответ без отказа.
                    stub.reply = completion(**proof)
                    trace = Mock()
                    result = run_audit(docs, Qwen.from_env(), lambda _: None, trace)
                    self.assertFalse(stub.initial)
                    execution = result["execution"]
                    coverage = result["coverage"]["semantic"]
                    if case == "success":
                        self.assertEqual(execution["status"], "complete")
                        (decision,) = cycle.semantic(result)
                        self.assertEqual(decision["verdict"], "covered")
                        continue
                    self.assertEqual(execution["status"], "partial")
                    self.assertTrue(execution["reason"])
                    self.assertEqual(coverage["processed"], 0)
                    self.assertNotIn(SERVER_DETAIL, str(result))
                    self.assertNotIn(SERVER_DETAIL, str(trace.call_args_list))

    def test_explicit_error_overrides_success_at_each_response_level(self):
        with local_qwen() as stub:
            for level in ("response", "choice", "message"):
                with self.subTest(level=level):
                    msg = cycle.message(cycle.item(1, 1))
                    choice = {"finish_reason": "stop", "message": msg}
                    body = {"choices": [choice]}
                    parts = {"response": body, "choice": choice, "message": msg}
                    parts[level]["error"] = {"message": SERVER_DETAIL}
                    stub.reply = 200, json.dumps(body).encode()
                    with self.assertRaises(AuditInterrupted) as raised:
                        Qwen.from_env()([{"role": "user", "content": "Сопоставь."}])
                    self.assertNotIn(SERVER_DETAIL, str(raised.exception))

    def test_refusal_precedes_native_tools_and_preserves_rules(self):
        read = {"name": "read_document", "arguments": '{"document":"budget"}'}
        calls = [{"id": "budget-read", "type": "function", "function": read}]
        with local_qwen() as stub:
            stub.reply = completion(finish_reason="tool_calls", tool_calls=calls)
            prompt = [{"role": "user", "content": "Прочитай калькуляцию."}]
            self.assertEqual(Qwen.from_env()(prompt)["tool_calls"], calls)
            stub.initial = [
                (422, b"unsupported response format"),
                completion(
                    finish_reason="tool_calls", tool_calls=calls, refusal=SERVER_DETAIL
                ),
            ]
            client = create_app().test_client()
            state = self.run_job(client, "sample", "qwen")
            self.assertFalse(stub.initial)
            self.check_partial(state)
            self.assertEqual(state["result"]["execution"]["tool_calls"], 0)
            self.assertNotIn(SERVER_DETAIL, str(state))

    def test_repeated_invalid_actions(self):
        item = {
            "source": ATTACHMENT,
            "verdict": "covered",
            "evidence": ["report:999"],
        }
        duplicate = json.dumps({"action": "compare", "items": [item, item]})
        read = {"name": "read_document", "arguments": '{"document":"payment"}'}
        self.check_failures(
            duplicate_with_invented_evidence=completion(content=duplicate),
            absent_document=completion(tool_calls=[{"id": "bad", "function": read}]),
        )
