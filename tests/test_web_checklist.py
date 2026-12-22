"""Exercise the web upload and the chat HTTP adapter together, without a model."""

import io
import json
import unittest

from auditor.web import create_app
from tests.test_input_formats import WORD, office
from tests.test_qwen_checklist import QUESTIONS, REPORT, SOURCE, answer, reply
from tests.test_qwen_cycle import classification, item, message, proof_reply, semantic
from tests.test_web import example_upload, local_model, wait_for_job


def word_file(role, *texts):
    body = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in texts)
    xml = f'<w:document xmlns:w="{WORD}"><w:body>{body}</w:body></w:document>'
    return io.BytesIO(office(".docx", **{"word/document.xml": xml})), role + ".docx"


class WebChecklistTests(unittest.TestCase):
    def submit(self, client, mode):
        data = example_upload(mode=mode)
        data.update(
            application=word_file("application", "Заявка"),
            specification=word_file("specification", SOURCE, "Подготовить чертёж."),
            report=word_file("report", *REPORT),
        )
        with client.post("/api/jobs", data=data) as response:
            response.request.input_stream.close()
            self.assertEqual(response.status_code, 202)
            job = response.get_json()
        assert isinstance(job, dict)
        path = f"/api/jobs/{job['id']}"
        state = wait_for_job(client, path)
        downloaded = client.get(f"{path}/result.json")
        self.assertEqual(downloaded.status_code, 200, state.get("error"))
        self.assertEqual(downloaded.get_json(), state)
        return state

    def audit(self, last_answer):
        calls = []
        replies = iter(
            [
                classification(
                    "", "Оцифровать и передать каталог", "Подготовить чертёж"
                ),
                classification(""),
                message(item(1, 2, 3), item(2, verdict="missing")),
                proof_reply("supported", 2, 3),
                reply({"questions": QUESTIONS}),
                last_answer,
                proof_reply("insufficient", gap="Нет чертежа"),
            ]
        )

        def respond(messages):
            calls.append(json.loads(messages[-1]["content"]))
            return next(replies, 500)

        with local_model(respond) as factory:
            client = create_app(factory).test_client()
            baseline = self.submit(client, "rules")["result"]
            state = self.submit(client, "qwen")
        result = state["result"]
        self.assertIn({"source": SOURCE}, calls)
        self.assertEqual(
            next(call for call in calls if "questions" in call),
            {
                "questions": {"q1": QUESTIONS[0], "q2": QUESTIONS[1]},
                "report": {"r2": REPORT[1], "r3": REPORT[2]},
            },
        )
        self.assertTrue(baseline["calculations"])
        self.assertEqual(result["calculations"], baseline["calculations"])
        self.assertEqual(
            [c for c in result["comparisons"] if "code" in c], baseline["comparisons"]
        )
        self.assertEqual(
            [f for f in result["findings"] if not f["code"].startswith("semantic_")],
            baseline["findings"],
        )
        for key, value in baseline["coverage"].items():
            if key != "manual":
                self.assertEqual(result["coverage"][key], value, key)
        return state

    def test_questions_link_to_uploaded_rows_in_download(self):
        state = self.audit(reply({"q1": answer("r2"), "q2": answer("r3")}))
        self.assertEqual(state["status"], "done")
        result = state["result"]
        execution = result["execution"]
        self.assertEqual(execution["status"], "complete")
        self.assertEqual(
            [e["phase"] for e in execution["trace"] if "phase" in e],
            ["plan", "checklist"],
        )
        (record,) = execution["checklist"]
        self.assertEqual(record["source"], "specification:1")
        self.assertEqual(
            record["answers"],
            {
                "q1": {"answer": "yes", "evidence": ["report:2"]},
                "q2": {"answer": "yes", "evidence": ["report:3"]},
            },
        )
        decisions = {c["source"]: c for c in semantic(result)}
        checked = decisions[record["source"]]
        self.assertEqual(checked["verdict"], "covered")
        self.assertEqual(checked["evidence"], ["report:2", "report:3"])
        self.assertEqual(checked["evidence_quotes"], REPORT[1:])
        self.assertEqual(decisions["specification:2"]["verdict"], "manual")
        self.assertEqual(result["coverage"]["semantic"]["unreviewed"], [])
        self.assertEqual(execution["report_coverage"]["checked"], len(REPORT))

    def test_refusal_during_questions_preserves_rules_and_unfinished_work(self):
        state = self.audit({"refusal": "Отказ"})
        self.assertEqual(state["status"], "partial")
        result = state["result"]
        execution = result["execution"]
        self.assertEqual(execution["status"], "partial")
        self.assertIn("отказалась", execution["reason"])
        self.assertEqual(execution["checklist"], [])
        decisions = {c["source"]: c for c in semantic(result)}
        self.assertEqual(decisions["specification:1"]["verdict"], "manual")
        self.assertNotIn("specification:2", decisions)
        coverage = result["coverage"]["semantic"]
        self.assertEqual(coverage["processed"], 2)
        self.assertEqual(coverage["required"], 3)
        self.assertEqual(coverage["manual"], 1)
        self.assertEqual(coverage["unreviewed"], ["specification:2"])

    def test_refusal_before_reading_report_leaves_all_fragments_unchecked(self):
        with local_model(lambda _: {"refusal": "Отказ"}) as factory:
            state = self.submit(create_app(factory).test_client(), "qwen")
        self.assertEqual(state["status"], "partial")
        result = state["result"]
        self.assertEqual(semantic(result), [])
        coverage = result["coverage"]["semantic"]
        self.assertEqual(coverage["processed"], 0)
        self.assertEqual(
            coverage["unreviewed"],
            ["application:1", "specification:1", "specification:2"],
        )
        report = result["execution"]["report_coverage"]
        self.assertEqual(report["read"], 0)
        self.assertEqual(report["checked"], 0)
        self.assertEqual(report["unchecked"], ["report:1", "report:2", "report:3"])
