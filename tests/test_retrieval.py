import os
import unittest
from unittest.mock import patch

from auditor.documents import Document, Fragment
from auditor.retrieval import search_candidates
from auditor.web import create_app
from tests.test_web import wait_for_job


def document(role, *texts):
    return Document(
        role,
        role,
        [
            Fragment(f"{role}:{i}", f"строка {i}", text)
            for i, text in enumerate(texts, 1)
        ],
    )


class Retrieval(unittest.TestCase):
    def setUp(self):
        self.docs = {
            "application": document("application", "Заявка"),
            "specification": document(
                "specification", "Техническое задание", "Передать чертежи."
            ),
            "report": document("report", "Итоговый отчёт", "Чертежи не переданы."),
        }

    def test_limit_has_no_partial_results(self):
        self.docs["report"] = document("report", *(["Работа сдана."] * 160))
        result = search_candidates(self.docs, lambda: self.fail())
        self.assertEqual(result, {"status": "limit", "rows": []})

    def test_empty_report_skips_model(self):
        self.docs["report"] = document("report", "Итоговый отчёт")
        result = search_candidates(self.docs, lambda: self.fail())
        self.assertEqual(result, {"status": "empty", "rows": []})

    def test_match_is_not_a_verdict(self):
        class Vectors:
            T = None

            def __getitem__(self, _):
                return self

            def __matmul__(self, _):
                return [[1.0]]

        class Search:
            name = "test"

            def embed(_, queries, passages):
                self.assertEqual(queries, ["Передать чертежи."])
                self.assertEqual(passages, ["Чертежи не переданы."])
                return Vectors(), [False, True]

        result = search_candidates(self.docs, Search)
        self.assertEqual(
            result["rows"], [{"source": "specification:2", "candidates": ["report:2"]}]
        )
        self.assertEqual(result["truncated"], ["report:2"])

    def test_failed_search_does_not_change_findings(self):
        def run(path):
            with patch.dict(os.environ, {"AUDIT_EMBEDDINGS_DIR": path}):
                client = create_app().test_client()
                job_id = client.post("/api/jobs", data={"example": "sample"}).json["id"]
                state = wait_for_job(client, "/api/jobs/" + job_id)
                self.assertEqual(state["status"], "done")
                return state["result"]

        disabled = run("")
        self.assertNotIn("retrieval", disabled)
        with patch("auditor.retrieval.Encoder", side_effect=RuntimeError):
            failed = run("/missing")
        self.assertEqual(failed["retrieval"]["status"], "unavailable")
        for key in ["findings", "coverage", "calculations", "comparisons"]:
            self.assertEqual(disabled[key], failed[key])
