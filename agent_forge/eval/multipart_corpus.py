"""Multi-part coding tasks for the orchestration comparison (issue #301).

Single-bug tasks cannot show a benefit from parallel workers, so these tasks
hold two or three parts. Some parts are independent and could run in
parallel; one task has a part that depends on another. Each task carries
visible tests the agent can run and hidden tests that only the eval runs.
"""

from __future__ import annotations

from agent_forge.eval.corpus import VERIFY_CMD, BenchmarkTask
from agent_forge.eval.swarm_eval import SPLIT_TASKS


def _unit(module: str, cls: str, body: str) -> str:
    return f"import unittest\n{module}\n\n\nclass {cls}(unittest.TestCase):\n{body}"


_THREE_MODULES = BenchmarkTask(
    id="multi-three-modules",
    title="Fix three independent helpers in three modules",
    prompt=(
        "Three independent bugs, one per module. "
        "(1) units.py: to_grams(value, unit) must accept 'g', 'kg' and 'lb' "
        "(1 lb = 453.59237 g), case-insensitively, and raise ValueError for any other unit. "
        "(2) names.py: initials(name) must return the upper-case first letter of each word "
        "followed by a dot, ignoring extra spaces ('  ada   lovelace ' -> 'A.L.'). "
        "(3) spans.py: days_between(a, b) takes two ISO dates (YYYY-MM-DD) and returns the "
        "absolute number of days between them. Fix all three and keep the tests passing."
    ),
    verify_command=VERIFY_CMD,
    files={
        "units.py": (
            "def to_grams(value: float, unit: str) -> float:\n"
            '    if unit == "kg":\n'
            "        return value * 100\n"
            "    return value\n"
        ),
        "names.py": (
            "def initials(name: str) -> str:\n"
            '    return ".".join(part[0] for part in name.split(" "))\n'
        ),
        "spans.py": (
            "from datetime import date\n\n\n"
            "def days_between(a: str, b: str) -> int:\n"
            "    return (date.fromisoformat(b) - date.fromisoformat(a)).days\n"
        ),
    },
    tests={
        "tests/__init__.py": "",
        "tests/test_units.py": _unit(
            "from units import to_grams",
            "TestUnits",
            '    def test_kg(self) -> None:\n        self.assertEqual(to_grams(2, "kg"), 2000)\n',
        ),
        "tests/test_names.py": _unit(
            "from names import initials",
            "TestNames",
            "    def test_two_words(self) -> None:\n"
            '        self.assertEqual(initials("ada lovelace"), "A.L.")\n',
        ),
        "tests/test_spans.py": _unit(
            "from spans import days_between",
            "TestSpans",
            "    def test_forward(self) -> None:\n"
            '        self.assertEqual(days_between("2024-01-01", "2024-01-31"), 30)\n',
        ),
    },
    hidden_tests={
        "tests/test_hidden_three.py": _unit(
            "from names import initials\n"
            "from spans import days_between\n"
            "from units import to_grams",
            "TestHiddenThree",
            "    def test_units(self) -> None:\n"
            '        self.assertAlmostEqual(to_grams(1, "LB"), 453.59237)\n'
            '        self.assertEqual(to_grams(5, "g"), 5)\n'
            "        with self.assertRaises(ValueError):\n"
            '            to_grams(1, "oz")\n\n'
            "    def test_names(self) -> None:\n"
            '        self.assertEqual(initials("  ada   lovelace "), "A.L.")\n'
            '        self.assertEqual(initials("grace brewster hopper"), "G.B.H.")\n\n'
            "    def test_spans(self) -> None:\n"
            '        self.assertEqual(days_between("2024-03-01", "2024-02-01"), 29)\n',
        ),
    },
    known_good_files={
        "units.py": (
            '_FACTORS = {"g": 1.0, "kg": 1000.0, "lb": 453.59237}\n\n\n'
            "def to_grams(value: float, unit: str) -> float:\n"
            "    try:\n"
            "        return value * _FACTORS[unit.lower()]\n"
            "    except KeyError:\n"
            '        raise ValueError(f"unknown unit: {unit}") from None\n'
        ),
        "names.py": (
            "def initials(name: str) -> str:\n"
            '    return "".join(part[0].upper() + "." for part in name.split())\n'
        ),
        "spans.py": (
            "from datetime import date\n\n\n"
            "def days_between(a: str, b: str) -> int:\n"
            "    return abs((date.fromisoformat(b) - date.fromisoformat(a)).days)\n"
        ),
    },
)


_DEPENDENT_PARTS = BenchmarkTask(
    id="multi-dependent-median",
    title="Add median() and use it in the report",
    prompt=(
        "Two related changes. (1) Add median(values) to stats.py: the middle value of the "
        "sorted list, the mean of the two middle values for an even count, and ValueError "
        "for an empty list. (2) report.py: summary(values) must use stats.median for its "
        "'median' field (it wrongly uses the mean today). Keep the tests passing."
    ),
    verify_command=VERIFY_CMD,
    files={
        "stats.py": (
            "def mean(values: list[float]) -> float:\n"
            "    if not values:\n"
            '        raise ValueError("empty")\n'
            "    return sum(values) / len(values)\n"
        ),
        "report.py": (
            "from stats import mean\n\n\n"
            "def summary(values: list[float]) -> dict[str, float]:\n"
            '    return {"mean": mean(values), "median": mean(values)}\n'
        ),
    },
    tests={
        "tests/__init__.py": "",
        "tests/test_stats.py": _unit(
            "from stats import mean",
            "TestStats",
            "    def test_mean(self) -> None:\n        self.assertEqual(mean([1, 2, 3]), 2)\n",
        ),
        "tests/test_report.py": _unit(
            "from report import summary",
            "TestReport",
            "    def test_mean(self) -> None:\n"
            '        self.assertEqual(summary([1, 2, 3])["mean"], 2)\n',
        ),
    },
    hidden_tests={
        "tests/test_hidden_median.py": _unit(
            "from report import summary\nfrom stats import median",
            "TestHiddenMedian",
            "    def test_median(self) -> None:\n"
            "        self.assertEqual(median([3, 1, 2]), 2)\n"
            "        self.assertEqual(median([4, 1, 3, 2]), 2.5)\n"
            "        with self.assertRaises(ValueError):\n"
            "            median([])\n\n"
            "    def test_report_uses_median(self) -> None:\n"
            '        self.assertEqual(summary([1, 2, 9])["median"], 2)\n'
            '        self.assertEqual(summary([1, 2, 9])["mean"], 4)\n',
        ),
    },
    known_good_files={
        "stats.py": (
            "def mean(values: list[float]) -> float:\n"
            "    if not values:\n"
            '        raise ValueError("empty")\n'
            "    return sum(values) / len(values)\n\n\n"
            "def median(values: list[float]) -> float:\n"
            "    if not values:\n"
            '        raise ValueError("empty")\n'
            "    ordered = sorted(values)\n"
            "    mid = len(ordered) // 2\n"
            "    if len(ordered) % 2:\n"
            "        return ordered[mid]\n"
            "    return (ordered[mid - 1] + ordered[mid]) / 2\n"
        ),
        "report.py": (
            "from stats import mean, median\n\n\n"
            "def summary(values: list[float]) -> dict[str, float]:\n"
            '    return {"mean": mean(values), "median": median(values)}\n'
        ),
    },
)


MULTIPART_TASKS: tuple[BenchmarkTask, ...] = (
    SPLIT_TASKS[0].task,
    _THREE_MODULES,
    _DEPENDENT_PARTS,
)
"""Multi-part tasks: two independent parts, three independent parts, two dependent parts."""
