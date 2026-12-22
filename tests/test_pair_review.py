import json
import os
import unittest
from unittest.mock import patch

from auditor.pair_review import combine, compare_candidates, parse_votes
from auditor.web import create_app
from tests.test_retrieval import document
from tests.test_web import wait_for_job


class PairReview(unittest.TestCase):
    def compare_short_or_long(self, passages, ref):
        docs = {
            "application": document("application", "Проверить сборку."),
            "specification": document("specification", "Инструкция"),
            "report": document("report", *passages),
        }
        search = {
            "status": "ready",
            "rows": [
                {"source": "application:1", "candidates": ["report:2", "report:1"]}
            ],
        }
        values = iter(
            [
                {"status": "supported", "refs": [ref]},
                {
                    "kind": "obligation",
                    "check": "Сборка проверена",
                    "relation": "complete",
                    "refs": [ref],
                },
            ]
        )

        def model(_):
            return {"content": json.dumps({"1": next(values)})}

        review = compare_candidates(docs, search, lambda: model, lambda _: None)
        self.assertEqual(search["rows"][0]["candidates"], ["report:2", "report:1"])
        self.assertEqual(review["status"], "complete")
        return review

    def test_full_report_can_cite_outside_search_results(self):
        review = self.compare_short_or_long(
            ["Создан проект.", "Готов протокол.", "Сборка прошла проверку."], "C"
        )
        self.assertEqual(review["scope"], "all_passages")
        self.assertEqual(review["items"][0]["selected"], ["report:3"])
        self.assertEqual(review["passages"], ["report:1", "report:2", "report:3"])

    def test_large_report_keeps_search_order(self):
        for extra in [["Протокол составлен."] * 25, ["Очень длинный фрагмент. " * 420]]:
            review = self.compare_short_or_long(
                ["Создан проект.", "Проверка пройдена.", *extra], "A"
            )
            self.assertEqual(review["scope"], "retrieved")
            self.assertEqual(review["items"][0]["selected"], ["report:2"])

    def test_requires_shared_reference(self):
        self.assertEqual(
            combine(("supported", [0]), ("supported", [1])), ("insufficient", [0, 1])
        )
        self.assertEqual(
            combine(("supported", [0]), ("supported", [0, 1])), ("supported", [0, 1])
        )
        self.assertEqual(
            combine(("insufficient", []), ("context", [])), ("context", [])
        )
        self.assertEqual(
            combine(("contradicted", [0]), ("context", [])), ("contradicted", [0])
        )

    def test_rejects_bad_reference_or_unexpected_output(self):
        for item in [
            None,
            {"status": "supported", "refs": ["B"]},
            {"status": "supported", "refs": ["A", "A"]},
            {"status": "supported", "refs": ["A"], "extra": 1},
        ]:
            with self.assertRaises((ValueError, TypeError)):
                parse_votes(json.dumps({"1": item}), [("x", ["y"])], detailed=False)

    def test_skips_omitted_or_misplaced_sources(self):
        docs = {
            role: document(role, "Описание работы")
            for role in ["application", "report", "specification"]
        }
        search = {
            "status": "ready",
            "rows": [
                {"source": "application:1", "candidates": ["report:1"]},
                {"source": "specification:1", "candidates": ["application:1"]},
            ],
            "truncated": ["report:1"],
        }
        result = compare_candidates(docs, search, lambda: self.fail(), self.fail)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["calls"], 0)
        self.assertEqual(len(result["skipped"]), 2)

    def test_requires_search(self):
        with patch.dict(os.environ, {"AUDIT_EMBEDDINGS_DIR": ""}):
            client = create_app(lambda: self.fail()).test_client()
            self.assertFalse(client.get("/api/options").json["pair_review"])
            self.assertEqual(
                client.post(
                    "/api/jobs", data={"example": "sample", "mode": "pairs"}
                ).status_code,
                400,
            )

    def test_pair_review_separate_from_findings(self):
        def search(docs, _):
            return {
                "status": "ready",
                "rows": [
                    {
                        "source": docs["specification"].fragments[-1].id,
                        "candidates": [docs["report"].fragments[-1].id],
                    }
                ],
            }

        def run(mode, answers):
            def reply(_):
                return {"content": json.dumps({"1": next(answers)})}

            with (
                patch.dict(os.environ, {"AUDIT_EMBEDDINGS_DIR": "/dummy/pplx"}),
                patch("auditor.retrieval.search_candidates", search),
            ):
                client = create_app(lambda: reply).test_client()
                job_id = client.post(
                    "/api/jobs", data={"example": "sample", "mode": mode}
                ).json["id"]
                return wait_for_job(client, "/api/jobs/" + job_id)

        plain = run("rules", iter(()))
        good = run(
            "pairs",
            iter(
                [
                    {"status": "supported", "refs": ["A"]},
                    {
                        "kind": "obligation",
                        "check": "Указано иное число",
                        "relation": "conflict",
                        "refs": ["A"],
                    },
                ]
            ),
        )
        bad = run("pairs", iter([{"status": "supported", "refs": ["Z"]}]))
        self.assertEqual(good["status"], "done")
        review = good["result"]["retrieval"]["review"]
        self.assertTrue(review["advisory"])
        self.assertEqual(review["items"][0]["suggestion"], "possible_conflict")
        self.assertEqual(review["calls"], 2)
        self.assertEqual(bad["status"], "partial")
        self.assertFalse(bad["result"]["retrieval"]["review"]["items"])
        for key in ["findings", "coverage", "calculations", "comparisons"]:
            self.assertEqual(plain["result"][key], good["result"][key])
            self.assertEqual(plain["result"][key], bad["result"][key])
