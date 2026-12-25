"""An original test that uses moved or removed code is told from one that fails (#973)."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import TYPE_CHECKING

from agent_forge.agent.original_tests import OriginalTests, compare_original_tests
from agent_forge.agent.removed_code import RemovedCode, find_removed_code
from agent_forge.agent.verification import VerificationWorkspace
from agent_forge.config import VerifySettings
from agent_forge.eval import materialize_task_repo
from agent_forge.eval.corpus import VERIFY_CMD, BenchmarkTask
from agent_forge.eval.deterministic import SubprocessEvalSandbox
from agent_forge.orchestration.super_agent_work import verify_patch_independently
from agent_forge.sandbox.base import ExecResult, SandboxConfig

from .test_super_threads import _git

if TYPE_CHECKING:
    from pathlib import Path

TEST = "tests/test_cart.py"
CART = "shop/cart.py"
_CODE = "def cart_total(prices):\n    return sum(prices)\n"
_OTHER = "def cart_size(prices):\n    return len(prices)\n"


def _test(module: str = "shop.cart", name: str = "cart_total", expected: str = "5") -> str:
    return (
        "import unittest\n"
        f"from {module} import {name}\n\n\n"
        "class TestCart(unittest.TestCase):\n"
        "    def test_total(self) -> None:\n"
        f"        self.assertEqual({name}([2, 3]), {expected})\n"
    )


TASK = BenchmarkTask(
    id="moved-code",
    title="Move a function",
    prompt="Move cart_total to shop/pricing.py.",
    verify_command=VERIFY_CMD,
    files={"shop/__init__.py": "", CART: _CODE + _OTHER},
    tests={"tests/__init__.py": "", TEST: _test()},
    known_good_files={},
    incomplete_files={},
)


async def _compare(tmp_path: Path, change: dict[str, str | None]) -> OriginalTests:
    repo = materialize_task_repo(TASK, tmp_path / "repo")
    with VerificationWorkspace(str(repo), VERIFY_CMD, compare_original_tests=True) as workspace:
        for rel, content in change.items():
            target = workspace.workspace / rel
            if content is None:
                target.unlink()
            else:
                target.write_text(content)
        result = await workspace.verify(
            SandboxConfig(backend="subprocess-eval"),
            SubprocessEvalSandbox(),
            sandbox_factory=lambda _config: SubprocessEvalSandbox(),
        )
    assert result.reason == "verified"
    assert result.original_tests is not None
    return result.original_tests


async def test_a_moved_function_makes_its_old_test_outdated_not_failing(tmp_path: Path) -> None:
    moved = {CART: _OTHER, "shop/pricing.py": _CODE, TEST: _test("shop.pricing")}
    report = await _compare(tmp_path, moved)

    assert (report.status, report.failing) == ("outdated", [])
    assert report.outdated == {TEST: f"cart_total is no longer in {CART}"}
    assert report.summary().startswith("cannot judge")
    assert OriginalTests.from_record(report.__dict__) == report


async def test_a_deleted_file_makes_its_old_test_outdated(tmp_path: Path) -> None:
    moved = {CART: None, "shop/pricing.py": _CODE + _OTHER, TEST: _test("shop.pricing")}
    report = await _compare(tmp_path, moved)

    assert report.outdated == {TEST: f"{CART} was deleted or moved"}


async def test_a_weaker_expectation_still_fails(tmp_path: Path) -> None:
    broken = _CODE.replace("sum(prices)", "sum(prices[1:])")
    report = await _compare(tmp_path, {CART: broken + _OTHER, TEST: _test(expected="3")})

    assert (report.status, report.failing, report.outdated) == ("failed", [TEST], {})


async def test_removing_other_code_does_not_excuse_a_failing_test(tmp_path: Path) -> None:
    # cart_size goes away, but the old test never used it.
    broken = _CODE.replace("sum(prices)", "sum(prices[1:])")
    report = await _compare(tmp_path, {CART: broken, TEST: _test(expected="3")})

    assert (report.status, report.failing) == ("failed", [TEST])


async def test_known_limit_a_rename_hides_a_weaker_test(tmp_path: Path) -> None:
    renamed = "def order_total(prices):\n    return sum(prices[1:])\n" + _OTHER
    report = await _compare(
        tmp_path, {CART: renamed, TEST: _test(name="order_total", expected="3")}
    )

    # Still reported, with the reason, but not called a failure.
    assert report.status == "outdated"
    assert "cart_total" in report.summary()


async def test_a_super_agent_thread_gets_the_same_answer(tmp_path: Path) -> None:
    root = materialize_task_repo(TASK, tmp_path / "repo")
    base = _git(root, "rev-parse", "HEAD").strip()
    (root / CART).write_text(_OTHER)
    (root / "shop/pricing.py").write_text(_CODE)
    (root / TEST).write_text(_test("shop.pricing"))
    _git(root, "add", "--all")
    patch = _git(root, "diff", "--cached", "--binary", base) + "\n"
    _git(root, "reset", "-q", "--hard")

    result = await verify_patch_independently(
        repo_root=root,
        base_revision=base,
        patch=patch,
        ticket=SimpleNamespace(),  # type: ignore[arg-type]
        verify_command=VERIFY_CMD,
        sandbox_factory=lambda _config: SubprocessEvalSandbox(),
        rules=VerifySettings(compare_original_tests=True),
    )

    assert result.passed and result.original_tests is not None
    assert result.original_tests.outdated == {TEST: f"cart_total is no longer in {CART}"}
    assert "cannot judge" in result.summary


def _removed(before: dict[str, str], after: dict[str, str], tests: list[str]) -> RemovedCode:
    statuses = {path: "M" if path in after else "D" for path in before}
    return find_removed_code(
        statuses, tests, lambda path: before.get(path, ""), lambda path: after.get(path, "")
    )


def test_only_specific_names_and_named_files_count() -> None:
    test = "from shop.cart import total, cartTotal\nfrom util import parse_price\n"
    removed = _removed(
        {"shop/cart.py": "total cartTotal", "util.py": "parse_price", "t.py": test},
        {"shop/cart.py": "", "util.py": ""},
        ["t.py"],
    )

    # A common word proves nothing, even when the output repeats it.
    assert removed.explain("t.py", "cannot import total from shop.cart") == ""
    assert removed.explain("t.py", "no cartTotal in shop.cart") == (
        "cartTotal is no longer in shop/cart.py"
    )
    # The test must name the file by more than one word: "util" could be anything.
    assert removed.explain("t.py", "cannot import parse_price") == ""
    # The output must name what is gone.
    assert removed.explain("t.py", "AssertionError: 3 != 5") == ""
    assert removed.explain("other.py", "no cartTotal in shop.cart") == ""


def test_a_file_is_recognized_under_the_usual_spellings() -> None:
    for spelling in ("shop/cart", "shop.cart", "shop::cart", "src\\shop\\cart"):
        test = f"uses {spelling}"
        removed = _removed({"src/shop/cart.rs": "x", "t": test}, {}, ["t"])
        assert removed.explain("t", f"error: {spelling} not found"), spelling


def test_a_deleted_file_can_be_named_as_folder_then_file() -> None:
    test = "from shop.orders import cart\n"
    removed = _removed({"shop/orders/cart.py": "x", "t.py": test}, {}, ["t.py"])

    assert removed.explain("t.py", "cannot import name 'cart' from 'shop.orders'")
    assert removed.explain("t.py", "cannot import name 'cart'") == ""


async def test_many_files_are_judged_by_the_one_run_of_all() -> None:
    files = [f"tests/t{n}.py" for n in range(12)]
    before = dict.fromkeys(files, "from shop.cart import cart_total")
    before["tests/t0.py"] = "from shop.cart import cart_size"
    removed = _removed(
        {**before, "shop/cart.py": "cart_total cart_size"}, {"shop/cart.py": "cart_size"}, files
    )
    fails_alone = True

    async def _run(restored: list[str], limit: int) -> ExecResult:
        if restored == ["tests/t0.py"] and not fails_alone:
            return ExecResult(0, "", "")
        return ExecResult(1, "cannot import cart_total", "")

    deadline = time.monotonic() + 60
    report = await compare_original_tests(files, _run, deadline=deadline, removed=removed)

    # The one file the run of all does not explain gets a run of its own.
    assert (report.status, report.failing, report.complete) == ("failed", ["tests/t0.py"], True)
    assert sorted(report.outdated) == sorted(files[1:])

    fails_alone = False
    report = await compare_original_tests(files, _run, deadline=deadline, removed=removed)
    assert (report.status, report.failing) == ("outdated", [])
