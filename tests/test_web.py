import io
import json
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from unittest.mock import patch

from auditor.agent import AuditError, AuditInterrupted, Qwen
from auditor.documents import Document, Fragment, command
from auditor.web import DEMO_NAMES, DEMO_ROOT, EXAMPLE_NAMES, EXAMPLES, create_app
from tests.test_documents import LONG_FOOTER, demo_with_long_footer, mixed_pdf


def example_upload(variant="sample", mode="qwen"):
    return {
        "mode": mode,
        **{
            role: (io.BytesIO((EXAMPLES / variant / name).read_bytes()), name)
            for role, name in EXAMPLE_NAMES.items()
        },
    }


def upload_files(*roles, size=1, suffix=".pdf"):
    return {role: (io.BytesIO(b"x" * size), role + suffix) for role in roles}


def wait_for_job(client, path):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        state = client.get(path).json
        assert isinstance(state, dict)
        if state["status"] in {"done", "partial", "failed"}:
            return state
        sleep(0.02)
    raise AssertionError("Аудит не завершился")


@contextmanager
def local_model(respond, timeout: float = 360):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            message = respond(payload["messages"])
            if isinstance(message, int):
                self.send_error(message)
                return
            body = json.dumps({"choices": [{"message": message}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass

        def log_message(self, format, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield lambda: Qwen(
                f"http://127.0.0.1:{server.server_port}/v1",
                timeout=timeout,
            )
        finally:
            server.shutdown()
            thread.join()


class WebTests(unittest.TestCase):
    def setUp(self):
        def offline(_messages):
            raise AuditError("Qwen недоступна.")

        self.client = create_app(lambda: offline).test_client()

    def wait_partial(self, path):
        state = wait_for_job(self.client, path)
        self.assertEqual(state["status"], "partial", state)
        return state

    @patch("auditor.web.load_document")
    def test_existing_job_retry_and_expiry(self, load):
        load.side_effect = lambda role, name, _data, **_kwargs: Document(
            role, name, [Fragment(f"{role}:1", "абзац 1", "Синтетический текст")]
        )
        initial = self.client.post("/api/jobs", data=example_upload())
        self.assertEqual(initial.status_code, 202)
        path = f"/api/jobs/{initial.json['id']}"

        partial = self.wait_partial(path)
        self.assertIn("result", partial)
        self.assertIn("documents", partial)
        self.assertEqual(self.client.get(path).json, partial)
        retry = self.client.post(f"{path}/retry")
        self.assertEqual(retry.status_code, 202)
        self.assertEqual(retry.json["id"], partial["id"])
        self.assertEqual(
            self.wait_partial(path)["result"]["execution"]["reason"],
            partial["result"]["execution"]["reason"],
        )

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

    def test_rejects_mixed_incomplete_and_duplicate_uploads(self):
        archive = ("contract", "financial", "report")
        for roles in (
            ("contract", "report"),
            ("financial", "report"),
            ("contract", "financial"),
            (*archive, "budget"),
            (*EXAMPLE_NAMES, "financial"),
            (*EXAMPLE_NAMES, "unknown"),
            (*archive, "unknown"),
        ):
            with self.subTest(roles=roles):
                reply = self.client.post("/api/jobs", data=upload_files(*roles))
                self.assertEqual(reply.status_code, 400)
        for role in ("financial", "act"):
            data = upload_files(*archive, "act")
            data[role] = [data[role], (io.BytesIO(b"y"), "second.docx")]
            self.assertEqual(self.client.post("/api/jobs", data=data).status_code, 400)

    def test_archive_and_primary_files_exclude_qwen(self):
        for roles in (("contract", "financial", "report"), (*EXAMPLE_NAMES, "upd")):
            data = dict(upload_files(*roles), mode="qwen")
            reply = self.client.post("/api/jobs", data=data)
            self.assertEqual(reply.status_code, 400)
            self.assertIn("Qwen", reply.json["error"])

    def test_invalid_file_names_role_and_formats(self):
        for roles, role, label in (
            (EXAMPLE_NAMES, "specification", "Техническое задание"),
            (("contract", "financial", "report"), "financial", "Финансовый отчёт"),
            (("contract", "financial", "report"), "report", "Содержательный отчёт"),
            ((*EXAMPLE_NAMES, "payment"), "payment", "Платёжное поручение"),
        ):
            for name in ("bad.pdf.zip", "file", ".pdf"):
                with self.subTest(role=role, name=name):
                    data = upload_files(*roles)
                    data[role] = (io.BytesIO(b"x"), name)
                    reply = self.client.post("/api/jobs", data=data)
                    self.assertEqual(reply.status_code, 400)
                    for part in (label, ".pdf", ".docx", ".xlsx"):
                        self.assertIn(part, reply.json["error"])

    def test_file_and_total_upload_limits(self):
        from auditor.web import MAX_FILE, MAX_UPLOAD

        self.assertEqual(MAX_FILE, 20 * 1024**2)
        self.assertEqual(MAX_UPLOAD, 96 * 1024**2)
        with patch("auditor.web.MAX_FILE", 4), patch("auditor.web.MAX_UPLOAD", 12):
            for size, extra, status in ((0, (), 400), (5, (), 413), (4, ("act",), 413)):
                data = upload_files(
                    "contract", "financial", "report", *extra, size=size
                )
                reply = self.client.post("/api/jobs", data=data)
                self.assertEqual(reply.status_code, status)
            data = upload_files(*EXAMPLE_NAMES, size=4)
            self.assertEqual(self.client.post("/api/jobs", data=data).status_code, 413)
            data = upload_files("contract", "financial", "report", size=4)
            reply = self.client.post("/api/jobs", data=data)
            self.assertEqual(reply.status_code, 202)
            wait_for_job(self.client, f"/api/jobs/{reply.json['id']}")

    @patch("auditor.web.load_document")
    def test_all_formats_and_archive_dispatch(self, load):
        load.side_effect = lambda role, name, data, **kwargs: Document(
            role, name, [Fragment(f"{role}:1", "абзац 1", "Текст")]
        )
        primary = ("act", "invoice", "upd", "payment")
        self.assertEqual(set(DEMO_NAMES), {*EXAMPLE_NAMES, *primary})
        result = {"execution": {"source": "rules"}}
        with (
            patch("auditor.archive.run_archive", return_value=result) as archive,
            patch("auditor.rules.run_rules", return_value=result) as rules,
        ):
            for suffix in (".PDF", ".docx", ".Xlsx"):
                for is_archive in (False, True):
                    roles = (
                        ("contract", "financial", "report")
                        if is_archive
                        else EXAMPLE_NAMES
                    )
                    data = upload_files(*roles, *primary, suffix=suffix)
                    reply = self.client.post("/api/jobs", data=data)
                    self.assertEqual(reply.status_code, 202, reply.json)
                    path = f"/api/jobs/{reply.json['id']}"
                    state = wait_for_job(self.client, path)
                    self.assertEqual(state["status"], "done")
                    self.assertEqual(
                        {doc["id"] for doc in state["documents"]}, set(data)
                    )
                    self.assertEqual(load.call_count, len(data))
                    for call in load.call_args_list:
                        self.assertIs(call.kwargs.get("archive", False), is_archive)
                    (archive if is_archive else rules).assert_called_once()
                    (rules if is_archive else archive).assert_not_called()
                    load.reset_mock()
                    rules.reset_mock()
                    archive.reset_mock()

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
        self.wait_partial(path)


class WebIntegrationTests(unittest.TestCase):
    def start(self, client, data):
        response = client.post("/api/jobs", data=data)
        payload = response.json
        self.assertEqual(response.status_code, 202, payload)
        assert isinstance(payload, dict)
        path = f"/api/jobs/{payload['id']}"
        return path, wait_for_job(client, path)

    def test_archive_keeps_distinct_originals_and_marks_unread_images(self):
        client = create_app().test_client()
        originals = {
            role: mixed_pdf(page_two=role.encode())
            for role in ("contract", "financial", "report")
        }
        data = {role: (io.BytesIO(pdf), "1.PDF") for role, pdf in originals.items()}
        path, state = self.start(client, data)
        self.assertEqual(state["status"], "done", state.get("error"))
        self.assertEqual(state["result"]["execution"]["source"], "rules")
        self.assertIn("частич", state["result"]["execution"]["reason"].lower())
        self.assertEqual({doc["id"] for doc in state["documents"]}, set(originals))
        for doc in state["documents"]:
            self.assertEqual(doc["name"], "1.PDF")
            self.assertEqual(doc["unverified_raster_pages"], [1])
            with client.get(f"{path}/documents/{doc['id']}") as response:
                self.assertEqual(response.data, originals[doc["id"]])
        self.assertEqual(client.get(f"{path}/result.json").json, state)

    def test_pdf_specification_uses_standard_rules(self):
        client = create_app().test_client()
        data = example_upload(mode="rules")
        data["specification"] = (io.BytesIO(mixed_pdf()), "ТЗ.pdf")
        _, state = self.start(client, data)
        self.assertEqual(state["status"], "done", state.get("error"))
        docs = {doc["id"]: doc for doc in state["documents"]}
        self.assertEqual(set(docs), set(EXAMPLE_NAMES))
        self.assertEqual(docs["specification"]["ocr_pages"], [1])

    def test_examples_match_ordinary_uploads_in_both_rules_modes(self):
        def unexpected_model():
            self.fail("Пример по правилам обратился к Qwen.")

        client = create_app(unexpected_model).test_client()
        for variant in ("sample", "corrected"):
            with self.subTest(variant=variant):
                _, upload = self.start(client, example_upload(variant, mode="rules"))
                for mode in ({}, {"mode": "rules"}):
                    path, example = self.start(client, {"example": variant, **mode})
                    self.assertEqual(example["status"], "done")
                    self.assertEqual(example["result"]["execution"]["source"], "rules")
                    self.assertEqual(example["result"], upload["result"])
                    self.assertEqual(example["documents"], upload["documents"])
                    with client.get(f"{path}/scan/report/1") as scan:
                        self.assertTrue(scan.data.startswith(b"\x89PNG"))
                    with client.get(f"{path}/documents/budget") as original:
                        self.assertEqual(
                            original.data,
                            (EXAMPLES / variant / EXAMPLE_NAMES["budget"]).read_bytes(),
                        )

    def test_example_with_same_name_uses_replaced_content(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            example = root / "sample"
            example.mkdir()
            client = create_app().test_client()
            with patch("auditor.web.EXAMPLES", root):
                results = []
                for fixture, delta in (("sample", "6000.00"), ("corrected", "0.00")):
                    for name in EXAMPLE_NAMES.values():
                        (example / name).write_bytes(
                            (EXAMPLES / fixture / name).read_bytes()
                        )
                    _, state = self.start(client, {"example": "sample"})
                    _, multipart = self.start(
                        client, example_upload(fixture, mode="rules")
                    )
                    self.assertEqual(state["status"], "done", state)
                    self.assertEqual(state["result"], multipart["result"])
                    self.assertEqual(state["documents"], multipart["documents"])
                    product = next(
                        item
                        for item in state["result"]["calculations"]
                        if item["operation"] == "product"
                    )
                    self.assertEqual(product["delta"], delta)
                    self.assertIn("budget:2:D2", product["sources"])
                    results.append(state["result"]["findings"])
                self.assertNotEqual(*results)

    def test_multipart_reads_files_and_runs_tools_with_test_model(self):
        with local_model(self.respond) as factory:
            client = create_app(factory).test_client()
            _, state = self.start(client, example_upload())
        self.assertEqual(state["status"], "done", state)
        report = next(doc for doc in state["documents"] if doc["id"] == "report")
        self.assertEqual(report["ocr_pages"], [1])
        result = state["result"]
        self.assertEqual(result["execution"]["source"], "qwen")
        self.assertTrue(
            any(
                item["operation"] == "product" and item["delta"] == "6000.00"
                for item in result["calculations"]
            )
        )
        self.assertTrue(
            any(
                item["verdict"] == "missing" and item["source"] == "specification:3"
                for item in result["comparisons"]
            )
        )

    def respond(self, messages):
        data = json.loads(messages[-1]["content"])
        if "sources" in data:
            answer = {
                "action": "compare",
                "items": [
                    {"source": row["id"], "verdict": "missing", "evidence": []}
                    for row in data["sources"]
                ],
            }
        elif "source" in data:
            answer = {
                "status": "insufficient",
                "actual": "",
                "gap": "Нет подтверждения",
                "evidence": [],
            }
        else:
            answer = {key: {"kind": "context", "obligation": ""} for key in data}
        return {"content": json.dumps(answer)}

    def scripted_model(self):
        return self.respond

    def test_explicit_qwen_example_runs_semantic_audit(self):
        client = create_app(self.scripted_model).test_client()
        _, state = self.start(client, {"example": "sample", "mode": "qwen"})
        self.assertEqual(state["status"], "done", state)
        self.assertEqual(state["result"]["execution"]["source"], "qwen")
        self.assertEqual(state["result"]["coverage"]["semantic"]["unreviewed"], [])

    def test_partial_report_keeps_sources_can_download_retry_and_release(self):
        def timeout(_messages):
            raise AuditInterrupted("Qwen не ответила в отведённое время.")

        factories = iter((timeout, self.scripted_model()))
        client = create_app(lambda: next(factories)).test_client()
        path, partial = self.start(client, {"example": "sample", "mode": "qwen"})
        self.assertEqual(partial["status"], "partial", partial)
        self.assertTrue(
            any(item["type"] == "amount" for item in partial["result"]["findings"])
        )
        self.assertTrue(partial["result"]["coverage"]["semantic"]["unreviewed"])
        downloaded = client.get(f"{path}/result.json")
        self.assertEqual(downloaded.json, partial)
        self.assertIn("attachment", downloaded.headers["Content-Disposition"])
        self.assertEqual(client.get(f"{path}/scan/report/1").status_code, 200)
        with client.get(f"{path}/documents/budget") as original:
            self.assertEqual(original.status_code, 200)
        self.assertEqual(client.post(f"{path}/retry").status_code, 202)
        self.assertEqual(wait_for_job(client, path)["status"], "done")
        self.assertEqual(client.post(f"{path}/release").status_code, 204)
        self.assertEqual(client.get(f"{path}/result.json").status_code, 404)

    def test_silent_http_model_returns_partial_rules_report(self):
        def silent(_messages):
            sleep(0.25)
            return []

        with local_model(silent, timeout=0.08) as factory:
            client = create_app(factory).test_client()
            path, state = self.start(client, {"example": "sample", "mode": "qwen"})
            self.assertEqual(state["status"], "partial", state)
            self.assertIn("не ответила", state["result"]["execution"]["reason"])
            self.assertTrue(
                any(item["type"] == "amount" for item in state["result"]["findings"])
            )
            self.assertEqual(client.post(f"{path}/release").status_code, 204)

    def test_first_http_503_preserves_rules_allows_download_and_retry(self):
        state = iter((503, None))

        def respond(messages):
            return next(state, None) or self.respond(messages)

        with local_model(respond) as factory:
            client = create_app(factory).test_client()
            path, result = self.start(client, {"example": "sample", "mode": "qwen"})
            _, baseline = self.start(client, {"example": "sample", "mode": "rules"})
            self.assertEqual(result["status"], "partial", result)
            self.assertEqual(result["result"]["execution"]["tool_calls"], 0)
            self.assertIn("503", result["result"]["execution"]["reason"])
            self.assertEqual(
                result["result"]["findings"], baseline["result"]["findings"]
            )
            self.assertEqual(
                result["result"]["calculations"], baseline["result"]["calculations"]
            )
            self.assertEqual(client.get(f"{path}/result.json").json, result)
            self.assertEqual(client.post(f"{path}/retry").status_code, 202)
            self.assertEqual(wait_for_job(client, path)["status"], "done")

    @patch.dict("os.environ", {"QWEN_BASE_URL": "https://8.8.8.8/v1"}, clear=True)
    def test_public_model_endpoint_is_unavailable_for_upload_and_example(self):
        client = create_app().test_client()
        self.assertFalse(client.get("/api/options").json["qwen"])
        self.assertEqual(
            client.post("/api/jobs", data=example_upload()).status_code, 400
        )
        self.assertEqual(
            client.post(
                "/api/jobs", data={"example": "sample", "mode": "qwen"}
            ).status_code,
            400,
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
