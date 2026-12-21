import io
import json
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from time import monotonic, sleep
from unittest.mock import patch
from zipfile import ZipFile

from test_documents import LONG_FOOTER, demo_with_long_footer, mixed_pdf

from auditor.agent import AuditError, Qwen
from auditor.documents import Document, Fragment, command
from auditor.web import DEMO_NAMES, DEMO_ROOT, EXAMPLE_NAMES, EXAMPLES, create_app


def example_upload(variant="sample", mode="qwen"):
    return {
        "mode": mode,
        **{
            role: (io.BytesIO((EXAMPLES / variant / name).read_bytes()), name)
            for role, name in EXAMPLE_NAMES.items()
        },
    }


def wait_for_job(client, path):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        state = client.get(path).json
        assert isinstance(state, dict)
        if state["status"] in {"done", "failed"}:
            return state
        sleep(0.02)
    raise AssertionError("Аудит не завершился")


def native_calls(calls):
    return {
        "tool_calls": [
            {
                "id": f"test-{index}",
                "function": {
                    "name": name,
                    "arguments": args if isinstance(args, str) else json.dumps(args),
                },
            }
            for index, (name, args) in enumerate(calls)
        ]
    }


@contextmanager
def local_model(respond):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            message = native_calls(respond(payload["messages"]))
            body = json.dumps({"choices": [{"message": message}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield lambda: Qwen(f"http://127.0.0.1:{server.server_port}/v1", max_steps=4)
        finally:
            server.shutdown()
            thread.join()


def corrected_upload_with_two_requirements():
    data = example_upload("corrected")
    original, name = data["specification"]
    updated = io.BytesIO()
    with ZipFile(original) as before, ZipFile(updated, "w") as after:
        for entry in before.infolist():
            contents = before.read(entry)
            if entry.filename == "word/document.xml":
                old = "Приложить к итоговому отчёту выгрузку журнала событий."
                new = "Приложить к итоговому отчёту выгрузку журнала событий и скриншот журнала запуска."
                assert old.encode() in contents
                contents = contents.replace(old.encode(), new.encode(), 1)
            after.writestr(entry, contents)
    updated.seek(0)
    data["specification"] = (updated, name)
    return data


def audit_calls(comparisons):
    context = [
        {
            "source": ref,
            "verdict": "context",
            "explanation": "Контекст.",
            "evidence": [],
        }
        for ref in (
            "application:1",
            "application:2",
            "specification:1",
            "specification:2",
        )
    ]
    calculation = {
        "label": "Стоимость",
        "operation": "product",
        "operands": [{"ref": "budget:2:B2"}, {"ref": "budget:2:C2"}],
        "claimed": {"ref": "budget:2:D2"},
    }
    return [
        (
            "search_document",
            {"document": "report", "queries": ["скриншот журнала запуска"]},
        ),
        ("compare", {"items": [*context, *comparisons]}),
        ("calculate", {"items": [calculation]}),
    ]


class WebTests(unittest.TestCase):
    def setUp(self):
        def offline(_messages):
            raise AuditError("Qwen недоступна.")

        self.client = create_app(lambda: offline).test_client()

    def wait_failed(self, path):
        state = wait_for_job(self.client, path)
        self.assertEqual(state["status"], "failed", state)
        return state

    @patch("auditor.web.load_document")
    def test_existing_job_retry_and_expiry(self, load):
        load.side_effect = lambda role, name, _data, **_kwargs: Document(
            role, name, [Fragment(f"{role}:1", "абзац 1", "Синтетический текст")]
        )
        initial = self.client.post("/api/jobs", data=example_upload())
        self.assertEqual(initial.status_code, 202)
        path = f"/api/jobs/{initial.json['id']}"

        failed = self.wait_failed(path)
        self.assertNotIn("result", failed)
        self.assertNotIn("documents", failed)
        self.assertEqual(self.client.get(path).json, failed)
        retry = self.client.post(f"{path}/retry")
        self.assertEqual(retry.status_code, 202)
        self.assertEqual(retry.json["id"], failed["id"])
        self.assertEqual(self.wait_failed(path)["error"], failed["error"])

        with patch("auditor.web.SESSION_TTL", 0):
            missing = self.client.get(path)
            self.assertEqual(missing.status_code, 404)
            self.assertIn("недоступна", missing.json["error"])

    def test_missing_job_and_invalid_upload(self):
        missing = self.client.get("/api/jobs/00000000000000000000000000000000")
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(self.client.post("/api/jobs").status_code, 400)
        self.assertEqual(
            self.client.post("/api/jobs", data={"example": "../materials"}).status_code,
            400,
        )

    def test_pdf_in_specification_slot_names_role_and_format(self):
        data = example_upload()
        data["specification"] = (
            io.BytesIO(data["report"][0].getvalue()),
            "Договор 1.pdf",
        )
        response = self.client.post("/api/jobs", data=data)
        self.assertEqual(response.status_code, 400)
        payload = response.json
        assert isinstance(payload, dict)
        for part in ("техническое задание", ".docx", "архив"):
            self.assertIn(part, payload["error"].lower())

    def test_external_page_cannot_submit(self):
        reply = self.client.post(
            "/api/jobs",
            data={"example": "sample"},
            headers={"Origin": "https://example.com"},
        )
        self.assertEqual(reply.status_code, 403)

    def test_release_refuses_running_job(self):
        started = Event()
        resume = Event()

        def offline(_messages):
            started.set()
            resume.wait(3)
            raise AuditError("Qwen недоступна.")

        self.client = create_app(lambda: offline).test_client()
        response = self.client.post("/api/jobs", data=example_upload())
        payload = response.json
        assert isinstance(payload, dict)
        path = f"/api/jobs/{payload['id']}"
        try:
            self.assertTrue(started.wait(3))
            self.assertEqual(self.client.post(f"{path}/release").status_code, 409)
        finally:
            resume.set()
        self.wait_failed(path)


class WebIntegrationTests(unittest.TestCase):
    def start(self, client, data):
        response = client.post("/api/jobs", data=data)
        payload = response.json
        self.assertEqual(response.status_code, 202, payload)
        assert isinstance(payload, dict)
        path = f"/api/jobs/{payload['id']}"
        return path, wait_for_job(client, path)

    def test_local_examples_use_real_sources_without_model(self):
        def unexpected_model():
            self.fail("Локальный пример обратился к модели")

        client = create_app(unexpected_model).test_client()
        for variant, delta, expected in (
            ("sample", "6000", {"amount", "missing"}),
            ("corrected", "0", set()),
        ):
            with self.subTest(variant=variant):
                path, state = self.start(client, {"example": variant})
                self.assertEqual(state["status"], "done", state)
                result = state["result"]
                self.assertEqual(result["execution"]["source"], "reference")
                self.assertEqual(
                    {item["type"] for item in result["findings"]}, expected
                )
                (calculation,) = result["calculations"]
                self.assertEqual(calculation["delta"], delta)
                self.assertEqual(
                    calculation["sources"], [f"budget:2:{cell}2" for cell in "BCD"]
                )
                self.assertEqual(
                    result["coverage"]["reviewed"], result["coverage"]["required"]
                )
                self.assertTrue(
                    any(
                        item["source"] == "application:2"
                        and item["verdict"] == "covered"
                        and item["evidence"]
                        for item in result["comparisons"]
                    )
                )
                if expected:
                    missing = next(
                        item for item in result["findings"] if item["type"] == "missing"
                    )
                    self.assertEqual(missing["sources"], ["specification:3"])
                    self.assertEqual(missing["scope"]["pages"], 1)
                else:
                    journal = next(
                        item
                        for item in result["comparisons"]
                        if item["source"] == "specification:3"
                    )
                    self.assertEqual(journal["verdict"], "covered")
                    self.assertTrue(journal["evidence"])
                self.assertEqual(client.get(path).json, state)
                with client.get(f"{path}/scan/report/1") as scan:
                    self.assertTrue(scan.data.startswith(b"\x89PNG"))
                with client.get(f"{path}/documents/budget") as original:
                    self.assertEqual(
                        original.data,
                        (EXAMPLES / variant / EXAMPLE_NAMES["budget"]).read_bytes(),
                    )

    def test_multipart_reads_files_and_runs_tools_with_test_model(self):
        client = create_app(self.scripted_model).test_client()
        _, state = self.start(client, example_upload())
        self.assertEqual(state["status"], "done", state)
        self.assertEqual(state["result"]["execution"]["source"], "qwen")
        self.assertEqual(state["result"]["calculations"][0]["delta"], "6000")

    def scripted_model(self):
        batches = iter(
            [
                [("read_document", {"document": role}) for role in EXAMPLE_NAMES],
                [
                    (
                        "search_document",
                        {"document": "report", "queries": ["мониторинг"]},
                    ),
                    (
                        "compare",
                        {
                            "items": [
                                {
                                    "source": ref,
                                    "verdict": "context",
                                    "explanation": "Тест маршрута",
                                    "evidence": [],
                                }
                                for ref in (
                                    "application:1",
                                    "application:2",
                                    "specification:1",
                                    "specification:2",
                                    "specification:3",
                                )
                            ]
                        },
                    ),
                    (
                        "calculate",
                        {
                            "items": [
                                {
                                    "label": "Стоимость",
                                    "operation": "product",
                                    "operands": [
                                        {"ref": "budget:2:B2"},
                                        {"ref": "budget:2:C2"},
                                    ],
                                    "claimed": {"ref": "budget:2:D2"},
                                }
                            ]
                        },
                    ),
                    ("finish", {}),
                ],
            ]
        )

        def model(messages):
            if messages[-1]["role"] == "tool":
                report = json.loads(messages[-1]["content"])
                self.assertEqual(report["ocr_pages"], [1])
            return native_calls(next(batches))

        return model

    def test_partial_compare_via_http_requires_resolution_or_manual_finding(self):
        first = {
            "source": "specification:3",
            "verdict": "covered",
            "explanation": "Выгрузка журнала приложена.",
            "evidence": ["report:1:4"],
        }
        second = {
            **first,
            "explanation": "Скриншот журнала запуска приложен.",
            "evidence": ["report:1:99"],
        }
        resolutions = {
            "replay": first,
            "paraphrase": {
                **first,
                "explanation": "В отчёте приложена выгрузка журнала.",
            },
            "shared_source": {**second, "evidence": first["evidence"]},
            "single_source": first,
        }
        for action in ("finish", *resolutions):
            with self.subTest(action=action):

                def respond(messages, action=action):
                    tool_results = [
                        message for message in messages if message["role"] == "tool"
                    ]
                    if not tool_results:
                        return [
                            ("read_document", {"document": role})
                            for role in EXAMPLE_NAMES
                        ]
                    if tool_results[-1]["name"] == "read_document":
                        items = (
                            [{**first, "evidence": second["evidence"]}]
                            if action == "single_source"
                            else [first, second]
                        )
                        return [
                            *audit_calls(items),
                            *([("finish", {})] if action == "finish" else []),
                        ]
                    previous_compare = next(
                        json.loads(message["content"])
                        for message in tool_results
                        if message["name"] == "compare"
                    )
                    retry = previous_compare["rejected"][0]["retry_id"]
                    resolution = resolutions[action]
                    return [
                        ("compare", {"items": [{**resolution, "retry_of": retry}]}),
                        ("finish", {}),
                    ]

                with local_model(respond) as factory:
                    client = create_app(factory).test_client()
                    data = (
                        example_upload("corrected")
                        if action == "single_source"
                        else corrected_upload_with_two_requirements()
                    )
                    _, state = self.start(client, data)
                self.assertEqual(state["status"], "done", state)
                result = state["result"]
                self.assertEqual(result["coverage"]["reviewed"], 6)
                self.assertEqual(result["coverage"]["required"], 6)
                self.assertEqual(result["calculations"][0]["delta"], "0")
                anchor = [
                    item
                    for item in result["comparisons"]
                    if item["source"] == "specification:3"
                ]
                self.assertEqual(anchor, [first])
                if action == "single_source":
                    self.assertEqual(result["findings"], [])
                    self.assertEqual(result["coverage"]["manual"], 0)
                    continue
                self.assertEqual(len(result["findings"]), 1)
                finding = result["findings"][0]
                self.assertEqual(finding["type"], "manual")
                self.assertEqual(finding["sources"], ["specification:3"])
                self.assertIn("журнала запуска", finding["explanation"])
                self.assertEqual(result["coverage"]["manual"], 1)

    def test_whole_tool_rejection_via_http_requires_manual_finding(self):
        baseline = audit_calls(
            [
                {
                    "source": "specification:3",
                    "verdict": "covered",
                    "explanation": "Выгрузка журнала приложена.",
                    "evidence": ["report:1:4"],
                }
            ]
        )
        for name, valid in baseline[1:]:
            attempts = {
                "over_limit": {"items": [valid["items"][0]] * 33},
                "object_instead_of_array": {"items": valid["items"][0]},
                "empty_array": {"items": []},
                "invalid_json": "{",
            }
            for case, arguments in attempts.items():
                with self.subTest(tool=name, case=case):
                    batches = iter(
                        [
                            [
                                ("read_document", {"document": role})
                                for role in EXAMPLE_NAMES
                            ],
                            [*baseline, (name, arguments)],
                            [("finish", {})],
                        ]
                    )

                    def respond(_messages, batches=batches):
                        return next(batches)

                    with local_model(respond) as factory:
                        client = create_app(factory).test_client()
                        _, state = self.start(client, example_upload("corrected"))
                    self.assertEqual(state["status"], "done", state)
                    result = state["result"]
                    self.assertEqual(result["coverage"]["reviewed"], 6)
                    self.assertEqual(result["coverage"]["required"], 6)
                    self.assertEqual(result["calculations"][0]["delta"], "0")
                    self.assertEqual(result["coverage"]["manual"], 1)
                    self.assertEqual(len(result["findings"]), 1)
                    self.assertEqual(result["findings"][0]["type"], "manual")
                    self.assertIn(name, result["findings"][0]["explanation"])

    def test_calculation_retry_via_http_preserves_check_identity(self):
        baseline = audit_calls([])
        product = baseline[-1][1]["items"][0]
        invoice = {"ref": "report:2:1", "literal": "30000"}
        budget = {"ref": "budget:2:D2"}
        equal = {
            "label": product["label"],
            "operation": "equal",
            "operands": [budget],
            "claimed": {**invoice, "literal": "31000"},
        }
        cases = {
            "reversed_product": (
                {**product, "operands": product["operands"][::-1]},
                ["product"],
                [("manual", None)],
            ),
            "corrected_equal": (
                {**equal, "label": "Сверка с отчётом", "claimed": invoice},
                ["product", "equal"],
                [("amount", "6000")],
            ),
            "reversed_equal": (
                {**equal, "operands": [invoice], "claimed": budget},
                ["product", "equal"],
                [("amount", "-6000"), ("manual", None)],
            ),
            "ambiguous_invoice": (
                {**equal, "claimed": invoice},
                ["product", "equal"],
                [("amount", "6000"), ("manual", None)],
            ),
        }
        for case, (retry, operations, findings) in cases.items():
            with self.subTest(case=case):

                def respond(messages, retry=retry):
                    tool_results = [
                        message for message in messages if message["role"] == "tool"
                    ]
                    if not tool_results:
                        return [
                            ("read_document", {"document": role})
                            for role in EXAMPLE_NAMES
                        ]
                    last = json.loads(tool_results[-1]["content"])
                    if tool_results[-1]["name"] == "read_document":
                        evidence = next(
                            part["id"]
                            for part in last["content"]
                            if "Выгрузка журнала событий" in part["text"]
                        )
                        comparisons = [
                            {
                                "source": "specification:3",
                                "verdict": "covered",
                                "explanation": "Выгрузка журнала приложена.",
                                "evidence": [evidence],
                            }
                        ]
                        return [
                            *audit_calls(comparisons)[:-1],
                            ("calculate", {"items": [product, equal]}),
                        ]
                    self.assertEqual(last["recorded"], 1)
                    (rejection,) = last["rejected"]
                    return [
                        (
                            "calculate",
                            {"items": [{**retry, "retry_of": rejection["retry_id"]}]},
                        ),
                        ("finish", {}),
                    ]

                page_two = b"Final invoice total: 30000 RUB"
                if case == "ambiguous_invoice":
                    page_two += b"; advance payment: 15000 RUB"
                upload = example_upload("corrected")
                upload["report"] = (
                    io.BytesIO(mixed_pdf("corrected", page_two)),
                    "synthetic-invoice.pdf",
                )
                with local_model(respond) as factory:
                    client = create_app(factory).test_client()
                    _, state = self.start(client, upload)
                self.assertEqual(state["status"], "done", state)
                result = state["result"]
                self.assertEqual(result["coverage"]["required"], 6)
                self.assertEqual(result["coverage"]["reviewed"], 6)
                self.assertEqual(
                    [item["operation"] for item in result["calculations"]], operations
                )
                self.assertEqual(
                    [
                        (item["type"], item.get("calculation", {}).get("delta"))
                        for item in result["findings"]
                    ],
                    findings,
                )
                self.assertEqual(
                    result["coverage"]["manual"], int(("manual", None) in findings)
                )

    def test_release_completed_job_frees_slot_for_seventh_upload(self):
        client = create_app(self.scripted_model).test_client()
        completed = [self.start(client, example_upload()) for _ in range(6)]
        for _, state in completed:
            self.assertEqual(state["status"], "done", state)
        full = client.post("/api/jobs", data=example_upload())
        self.assertEqual(full.status_code, 429)
        self.assertIn("/release", full.get_data(as_text=True))
        path, state = completed[0]
        saved = client.get(path).get_data()
        self.assertEqual(json.loads(saved), state)
        blocked = client.post(
            f"{path}/release", headers={"Origin": "https://example.com"}
        )
        self.assertEqual(blocked.status_code, 403)
        self.assertEqual(client.post(f"{path}/release").status_code, 204)
        self.assertEqual(client.get(path).status_code, 404)
        self.assertEqual(client.get(completed[1][0]).json, completed[1][1])
        seventh, seventh_state = self.start(client, example_upload())
        self.assertEqual(seventh_state["status"], "done", seventh_state)
        self.assertNotEqual(seventh, path)
        with client.get(f"{seventh}/documents/report") as original:
            self.assertEqual(
                original.data,
                (EXAMPLES / "sample" / EXAMPLE_NAMES["report"]).read_bytes(),
            )

    @patch.dict("os.environ", {}, clear=True)
    def test_explicit_qwen_is_rejected_when_disabled(self):
        client = create_app().test_client()
        response = client.post("/api/jobs", data=example_upload())
        self.assertEqual(response.status_code, 400)
        self.assertIn("Аудит с Qwen выключен", response.json["error"])

    @patch.dict("os.environ", {"QWEN_BASE_URL": "http://127.0.0.1:1/v1"}, clear=True)
    def test_cpu_default_with_qwen_configured_and_optional_pdfs(self):
        def unexpected_model():
            self.fail("Обычная загрузка обратилась к модели")

        client = create_app(unexpected_model).test_client()
        data = example_upload(mode="rules")
        del data["mode"]
        report = data["report"][0].getvalue()
        data["act"] = (io.BytesIO(report), "Акт.pdf")
        data["invoice"] = (io.BytesIO(), "")
        path, state = self.start(client, data)
        self.assertEqual(state["status"], "done", state)
        self.assertEqual(state["result"]["execution"]["source"], "rules")
        self.assertEqual(
            {doc["id"] for doc in state["documents"]}, {*EXAMPLE_NAMES, "act"}
        )
        self.assertTrue(all(finding["code"] for finding in state["result"]["findings"]))
        act = next(doc for doc in state["documents"] if doc["id"] == "act")
        self.assertEqual(act["ocr_sources"], {"1": "tesseract"})
        self.assertTrue(
            any(fragment["id"].startswith("act:1:") for fragment in act["content"])
        )
        with client.get(f"{path}/documents/act") as original:
            self.assertEqual(original.data, report)
        with client.get(f"{path}/scan/act/1") as scan:
            self.assertTrue(scan.data.startswith(b"\x89PNG"))

    def test_ocr_url_cannot_be_chosen_by_upload(self):
        client = create_app().test_client()
        data = example_upload(mode="rules")
        data["ocr"] = "http://127.0.0.1:14444/ocr"
        self.assertEqual(client.post("/api/jobs", data=data).status_code, 400)

    def test_date_demos_use_same_cpu_results_as_uploads(self):
        def unexpected_model():
            self.fail("Демо с датой обратилось к модели")

        client = create_app(unexpected_model).test_client()
        self.assertEqual(client.get("/api/options").json["demo"], ["05", "06"])
        for variant, date, errors in (
            ("05", "09.06.2026", {"photo_date"}),
            ("06", "11.06.2026", set()),
        ):
            with self.subTest(variant=variant):
                path, demo = self.start(client, {"example": variant})
                self.assertEqual(demo["status"], "done", demo)
                files = {
                    role: (io.BytesIO((DEMO_ROOT / variant / name).read_bytes()), name)
                    for role, name in DEMO_NAMES.items()
                    if (DEMO_ROOT / variant / name).is_file()
                }
                _, upload = self.start(client, files)
                self.assertEqual(upload["status"], "done", upload)
                self.assertEqual(demo["result"], upload["result"])
                self.assertEqual(demo["result"]["execution"]["source"], "rules")
                findings = demo["result"]["findings"]
                self.assertEqual({finding["code"] for finding in findings}, errors)
                report = next(doc for doc in demo["documents"] if doc["id"] == "report")
                fragment = next(
                    part for part in report["content"] if date in part["text"]
                )
                self.assertTrue(fragment["ocr"])
                if findings:
                    self.assertIn(fragment["id"], findings[0]["sources"])
                self.assertEqual(client.get(path).json, demo)

    def test_long_native_footer_does_not_hide_raster_date(self):
        client = create_app().test_client()
        pdf = demo_with_long_footer()
        files = {
            role: (io.BytesIO((DEMO_ROOT / "05" / name).read_bytes()), name)
            for role, name in DEMO_NAMES.items()
            if (DEMO_ROOT / "05" / name).is_file()
        }
        files["report"] = (io.BytesIO(pdf), "synthetic-long-footer.pdf")
        path, state = self.start(client, files)
        self.assertEqual(state["status"], "done", state)
        report = next(doc for doc in state["documents"] if doc["id"] == "report")
        self.assertTrue(
            any(
                "11.06.2026" in fragment["text"] and not fragment["ocr"]
                for fragment in report["content"]
            )
        )
        raster = next(
            item
            for item in report["content"]
            if "09.06.2026" in item["text"] and item["ocr"]
        )
        findings = [
            item for item in state["result"]["findings"] if item["code"] == "photo_date"
        ]
        self.assertTrue(
            any(
                item["type"] == "conflict" and raster["id"] in item["sources"]
                for item in findings
            ),
            findings,
        )
        with client.get(f"{path}/documents/report") as original:
            self.assertEqual(original.data, pdf)

    def test_unreadable_body_is_not_confirmed_by_native_footer(self):
        def only_footer(*args, **kwargs):
            return LONG_FOOTER if args[0] == "tesseract" else command(*args, **kwargs)

        client = create_app().test_client()
        files = {
            role: (io.BytesIO((DEMO_ROOT / "05" / name).read_bytes()), name)
            for role, name in DEMO_NAMES.items()
            if (DEMO_ROOT / "05" / name).is_file()
        }
        files["report"] = (
            io.BytesIO(demo_with_long_footer()),
            "synthetic-unreadable.pdf",
        )
        with patch("auditor.documents.command", side_effect=only_footer):
            path, state = self.start(client, files)
        self.assertEqual(state["status"], "done", state)
        report = next(doc for doc in state["documents"] if doc["id"] == "report")
        self.assertEqual(report["unverified_raster_pages"], [1])
        date_checks = state["result"]["coverage"]["by_code"]["photo_date"]
        self.assertNotIn("passed", date_checks)
        self.assertTrue(
            any(
                item["type"] == "manual"
                and item["code"] == "photo_date"
                and item["sources"]
                for item in state["result"]["findings"]
            )
        )
        with client.get(f"{path}/scan/report/1") as scan:
            self.assertTrue(scan.data.startswith(b"\x89PNG"))


if __name__ == "__main__":
    unittest.main()
