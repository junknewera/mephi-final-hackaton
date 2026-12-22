from unittest import TestCase
from unittest.mock import patch

from auditor.grid_consensus import recover_number
from auditor.grid_recovery import Reading


class TestIndependentConsensus(TestCase):
    def read(
        self,
        *,
        first="В",
        second="8",
        page="",
        alt=("8", "8"),
        conf=(88, 90),
        votes=None,
        ink=True,
    ):
        if votes is None:
            votes = [("8", 0.99), ("8", 0.97)]
        with (
            patch("auditor.grid_consensus._single_line", return_value=True),
            patch("auditor.grid_consensus._digits", return_value=ink),
            patch("auditor.grid_consensus._confirm", side_effect=[votes]),
        ):
            return recover_number(
                (Reading(first, 12), Reading(second, 91)),
                [Reading(t, c) for t, c in zip(alt, conf, strict=True)],
                page,
                [b"crop1", b"crop2"],
                "model",
            )

    def test_only_confirmed_observation(self):
        self.assertEqual(self.read(), "8")
        self.assertEqual(self.read(first="", second="", page="8"), "8")
        self.assertEqual(
            self.read(
                first="",
                second="1 217,50",
                alt=("1217.50", "1 217,50"),
                votes=[("1217.50", 0.98), ("1217.50", 0.99)],
            ),
            "1 217,50",
        )
        self.assertIsNone(self.read(first="", second="В"))
        self.assertIsNone(self.read(ink=False))

    def test_conflicts_cannot_be_outvoted(self):
        for bad in ["9", "-8", "−8", "8.0", "8/", "8,", "В8", "85%"]:
            self.assertIsNone(self.read(first=bad), bad)
            self.assertIsNone(self.read(page=bad), bad)
        self.assertIsNone(self.read(alt=("8", "0")))
        self.assertIsNone(self.read(votes=[("8", 0.99), ("6", 0.1)]))
        self.assertIsNone(self.read(votes=[("8", 0.94), ("8", 0.94)]))
        self.assertIsNone(self.read(conf=(44, 46)))
        self.assertIsNone(self.read(votes=OSError("model missing")))
