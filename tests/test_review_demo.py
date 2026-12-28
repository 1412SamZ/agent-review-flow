import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_flow.review_demo import (
    BLOCKED,
    NEEDS_HUMAN,
    PASS,
    REWORK,
    Challenger,
    HeuristicReviewer,
    ReplayStateMachine,
    ReviewDemoError,
    ReviewPolicy,
    changed_paths,
    diff_delta,
    evaluate_minimality,
    parse_added_lines,
    run_command,
    run_demo,
    select_review_route,
    _truncate_output,
)


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


def make_repo(initial: str = "value = 1\n", candidate: str = "value = 2\n") -> tuple[Path, tempfile.TemporaryDirectory]:
    directory = tempfile.TemporaryDirectory()
    repo = Path(directory.name) / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "demo@example.com")
    git(repo, "config", "user.name", "Review Demo")
    (repo / "app.py").write_text(initial, encoding="utf-8")
    git(repo, "add", "app.py")
    git(repo, "commit", "-qm", "base")
    (repo / "app.py").write_text(candidate, encoding="utf-8")
    git(repo, "add", "app.py")
    git(repo, "commit", "-qm", "candidate")
    return repo, directory


class ReviewDemoTests(unittest.TestCase):
    def test_added_line_parser_challenger_and_domain_independence(self) -> None:
        diff = """diff --git a/app.py b/app.py
index 0000000..1111111 100644
--- a/app.py
+++ b/app.py
@@ -1,1 +1,3 @@
 safe = True
+subprocess.run(command, shell=True)
+JNIEnv *env = nullptr;
"""
        lines = parse_added_lines(diff)
        self.assertEqual([(item.path, item.line) for item in lines], [("app.py", 2), ("app.py", 3)])
        generic = HeuristicReviewer().review("generic", diff)
        domain = HeuristicReviewer().review("domain", diff)
        self.assertEqual({finding.rule_id for finding in generic}, {"security.shell_true"})
        self.assertEqual({finding.rule_id for finding in domain}, {"android.jni_thread_affinity"})
        self.assertEqual(Challenger().challenge(generic, diff)[0].status, "confirmed")

        invalid = generic[0]
        invalid.line = 99
        self.assertEqual(Challenger().challenge([invalid], diff)[0].status, "rejected")

        deletion = """diff --git a/obsolete.py b/obsolete.py
--- a/obsolete.py
+++ /dev/null
@@ -1,1 +0,0 @@
-old = True
"""
        self.assertEqual(changed_paths(deletion), ["obsolete.py"])

    def test_run_creates_report_and_blocks_confirmed_p1(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "repo"
            repo.mkdir()
            git(repo, "init", "-q")
            git(repo, "config", "user.email", "demo@example.com")
            git(repo, "config", "user.name", "Review Demo")
            (repo / "app.py").write_text("command = ['echo', 'ok']\n", encoding="utf-8")
            git(repo, "add", "app.py")
            git(repo, "commit", "-qm", "base")
            (repo / "app.py").write_text("import subprocess\n\nsubprocess.run(command, shell=True)\n", encoding="utf-8")
            git(repo, "add", "app.py")
            git(repo, "commit", "-qm", "candidate")

            report = run_demo(
                repo=repo,
                out=Path(directory) / "runs",
                policy=ReviewPolicy(allowed_paths=("app.py",)),
                test_command="python3 -m py_compile app.py",
                keep_worktrees=False,
            )

            self.assertEqual(report["verdict"], BLOCKED)
            self.assertEqual(report["gates"]["tests"]["status"], PASS)
            self.assertTrue(report["findings"])
            self.assertEqual(report["findings"][0]["status"], "confirmed")
            report_dir = Path(report["worktrees"]["generic"]).parent.parent
            self.assertTrue((report_dir / "manifest.json").exists())
            self.assertTrue((report_dir / "findings.json").exists())
            self.assertTrue((report_dir / "report.md").exists())
            self.assertTrue((report_dir / "plan.json").exists())
            self.assertTrue((report_dir / "state.json").exists())
            self.assertTrue((report_dir / "events.jsonl").exists())
            self.assertFalse(Path(report["worktrees"]["generic"]).exists())
            self.assertNotIn("domain", report["worktrees"])
            self.assertTrue(report["routing"]["domain_short_circuited"])

    def test_command_syntax_missing_and_timeout_are_errors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cwd = Path(directory)
            syntax = run_command("'unterminated", cwd)
            missing = run_command("definitely-not-a-command", cwd)
            timeout = run_command("python3 -c 'import time; time.sleep(1)'", cwd, timeout=0.05)  # type: ignore[arg-type]
        self.assertEqual(syntax["status"], "error")
        self.assertEqual(syntax["error_kind"], "syntax")
        self.assertEqual(missing["status"], "error")
        self.assertEqual(timeout["status"], "error")
        self.assertEqual(timeout["error_kind"], "timeout")

    def test_run_command_error_cannot_become_pass(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo, owner = make_repo()
            try:
                report = run_demo(repo=repo, out=Path(directory) / "runs", test_command="definitely-not-a-command", keep_worktrees=False)
            finally:
                owner.cleanup()
        self.assertEqual(report["gates"]["tests"]["execution_status"], "error")
        self.assertEqual(report["gates"]["tests"]["status"], BLOCKED)
        self.assertEqual(report["verdict"], BLOCKED)

    def test_required_performance_without_benchmark_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo, owner = make_repo()
            try:
                report = run_demo(
                    repo=repo,
                    out=Path(directory) / "runs",
                    policy=ReviewPolicy(require_performance_evidence=True),
                    test_command="true",
                    keep_worktrees=False,
                )
            finally:
                owner.cleanup()
        self.assertEqual(report["gates"]["performance"]["status"], BLOCKED)
        self.assertEqual(report["verdict"], BLOCKED)

    def test_missing_test_evidence_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo, owner = make_repo()
            try:
                report = run_demo(repo=repo, out=Path(directory) / "runs", keep_worktrees=False)
            finally:
                owner.cleanup()
        self.assertEqual(report["gates"]["tests"]["status"], BLOCKED)
        self.assertEqual(report["verdict"], BLOCKED)

    def test_benchmark_regression_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo, owner = make_repo(initial="print('base')\n", candidate="import time\ntime.sleep(0.2)\n")
            try:
                report = run_demo(
                    repo=repo,
                    out=Path(directory) / "runs",
                    policy=ReviewPolicy(performance_tolerance=0.0),
                    benchmark_command="python3 app.py",
                    benchmark_runs=1,
                    test_command="true",
                    keep_worktrees=False,
                )
            finally:
                owner.cleanup()
        self.assertEqual(report["gates"]["performance"]["status"], BLOCKED)
        self.assertEqual(report["verdict"], BLOCKED)

    def test_max_changed_lines_and_strict_allowlist(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo, owner = make_repo(initial="value = 1\n", candidate="value = 2\nextra = 3\n")
            try:
                report = run_demo(
                    repo=repo,
                    out=Path(directory) / "runs",
                    policy=ReviewPolicy(allowed_paths=("app.py",), max_changed_lines=1),
                    test_command="true",
                    keep_worktrees=False,
                )
            finally:
                owner.cleanup()
        self.assertEqual(report["gates"]["minimality"]["status"], BLOCKED)
        self.assertNotEqual(evaluate_minimality(ReviewPolicy(allowed_paths=("app.py",)), {"files": 1, "changed_lines": 1}, ["src/app.py"])["status"], PASS)
        self.assertEqual(evaluate_minimality(ReviewPolicy(allowed_paths=("src/*.py",)), {"files": 1, "changed_lines": 1}, ["src/nested/app.py"])["status"], BLOCKED)

    def test_empty_diff_and_deleted_file_are_handled(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo, owner = make_repo()
            git(repo, "commit", "--allow-empty", "-qm", "empty")
            try:
                empty = run_demo(repo=repo, base_ref="HEAD~1", out=Path(directory) / "empty", test_command="true", keep_worktrees=False)
            finally:
                owner.cleanup()
        self.assertEqual(empty["diff_stats"]["files"], 0)
        self.assertEqual(empty["changed_paths"], [])

        deletion = """diff --git a/obsolete.py b/obsolete.py
--- a/obsolete.py
+++ /dev/null
@@ -1,1 +0,0 @@
-old = True
"""
        self.assertEqual(parse_added_lines(deletion), [])
        self.assertEqual(changed_paths(deletion), ["obsolete.py"])

        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "delete-repo"
            repo.mkdir()
            git(repo, "init", "-q")
            git(repo, "config", "user.email", "demo@example.com")
            git(repo, "config", "user.name", "Review Demo")
            (repo / "obsolete.py").write_text("old = True\n", encoding="utf-8")
            git(repo, "add", "obsolete.py")
            git(repo, "commit", "-qm", "base")
            (repo / "obsolete.py").unlink()
            git(repo, "add", "-u")
            git(repo, "commit", "-qm", "delete")
            report = run_demo(
                repo=repo,
                out=Path(directory) / "delete-runs",
                policy=ReviewPolicy(allowed_paths=("obsolete.py",)),
                test_command="true",
                keep_worktrees=False,
            )
        self.assertEqual(report["changed_paths"], ["obsolete.py"])
        self.assertEqual(report["verdict"], PASS)

    def test_cleanup_runs_when_review_raises_after_worktree_creation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo, owner = make_repo()
            try:
                with patch("agent_flow.review_demo.evaluate_performance", side_effect=ReviewDemoError("boom")):
                    with patch("agent_flow.review_demo.WorktreeManager.cleanup") as cleanup:
                        with self.assertRaises(ReviewDemoError):
                            run_demo(repo=repo, out=Path(directory) / "runs", benchmark_command="true", keep_worktrees=False)
                        cleanup.assert_called_once()
            finally:
                owner.cleanup()

    def test_replay_state_machine_acceptance_scenarios(self) -> None:
        replay = ReplayStateMachine(max_fix_rounds=1)
        state = replay.replay([
            {"type": "candidate_submitted", "version": "v1"},
            {"type": "review_complete", "version": "v1", "checks": [{"id": "C2", "hard": True, "status": "PASS", "evidence": []}]},
        ])
        self.assertEqual(state["status"], BLOCKED)

        replay = ReplayStateMachine(max_fix_rounds=1)
        state = replay.replay([
            {"type": "candidate_submitted", "version": "v1"},
            {"type": "cross_examination", "version": "v1", "finding_id": "Q1", "resolution": "retracted", "evidence": ["E2"]},
            {"type": "review_complete", "version": "v1", "checks": [{"id": "C2", "hard": True, "status": "PASS", "evidence": ["E3"]}]},
        ])
        self.assertEqual(state["status"], PASS)
        self.assertTrue(any(event["type"] == "finding_withdrawn" for event in replay.events))

        replay = ReplayStateMachine(max_fix_rounds=1)
        replay.apply({"type": "candidate_submitted", "version": "v1"})
        replay.apply({"type": "candidate_submitted", "version": "v2"})
        state = replay.apply({"type": "review_complete", "version": "v1", "checks": [{"id": "C1", "hard": True, "status": "PASS", "evidence": ["old"]}]})
        self.assertEqual(state["current_version"], "v2")
        self.assertEqual(state["status"], "PENDING")
        self.assertIn("v1", state["archived_versions"])

        replay = ReplayStateMachine(max_fix_rounds=0)
        state = replay.replay([
            {"type": "candidate_submitted", "version": "v1"},
            {"type": "review_complete", "version": "v1", "checks": [{"id": "C1", "hard": True, "status": "FAIL", "evidence": ["E1"]}]},
        ])
        self.assertEqual(state["status"], "NEEDS_HUMAN")
        self.assertFalse(state["dependencies_unlocked"])

        replay = ReplayStateMachine(max_fix_rounds=1)
        state = replay.replay([
            {"type": "candidate_submitted", "version": "v1"},
            {"type": "review_complete", "version": "v1", "checks": [{"id": "C1", "hard": True, "status": "FAIL", "evidence": ["E1"]}]},
        ])
        self.assertEqual(state["status"], REWORK)

        replay = ReplayStateMachine()
        state = replay.replay([
            {"type": "candidate_submitted", "version": "v1"},
            {"type": "review_complete", "version": "v1", "checks": [{"id": "C1", "hard": True, "status": "PASS", "evidence": ["E1"]}], "opinions": [{"kind": "preference"}]},
        ])
        self.assertEqual(state["status"], PASS)

    def test_diff_delta_only_contains_new_lines(self) -> None:
        old = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1,0 +1,1 @@
+old = True
"""
        new = old.replace("@@ -1,0 +1,1 @@", "@@ -1,0 +1,2 @@").replace("+old = True\n", "+old = True\n+new = True\n")
        delta = diff_delta(old, new)
        self.assertIn("new = True", delta)
        self.assertNotIn("+old = True", delta)

    def test_budget_accounting_and_output_truncation(self) -> None:
        output = _truncate_output("ROOT-CAUSE " + "x" * 100 + " TAIL", 40)
        self.assertIn("ROOT-CAUSE", output)
        self.assertIn("TAIL", output)
        self.assertEqual(select_review_route({"files": 1, "changed_lines": 1}, hard_failure=False)["route"], "rules")
        self.assertEqual(select_review_route({"files": 1, "changed_lines": 1}, hard_failure=True)["route"], "rules-hard-stop")

        with tempfile.TemporaryDirectory() as directory:
            repo, owner = make_repo()
            try:
                report = run_demo(
                    repo=repo,
                    out=Path(directory) / "runs",
                    policy=ReviewPolicy(max_tokens=1),
                    test_command="true",
                    keep_worktrees=False,
                )
            finally:
                owner.cleanup()
        self.assertEqual(report["usage"]["budget_status"], BLOCKED)
        self.assertEqual(report["usage"]["preflight"]["status"], BLOCKED)
        self.assertEqual(report["gates"]["tests"]["execution_status"], "not_run")
        self.assertEqual(report["verdict"], NEEDS_HUMAN)
        self.assertEqual(report["workflow_state"]["status"], NEEDS_HUMAN)
        self.assertFalse(report["workflow_state"]["dependencies_unlocked"])

    def test_replay_artifacts_reconstruct_final_decision(self) -> None:
        replay = ReplayStateMachine()
        replay.apply({"type": "candidate_submitted", "version": "v1"})
        replay.apply(
            {
                "type": "review_complete",
                "version": "v1",
                "verdict": NEEDS_HUMAN,
                "checks": [{"id": "budget", "hard": True, "status": "PASS", "evidence": ["manifest.json"]}],
            }
        )

        reconstructed = ReplayStateMachine().replay(replay.events)
        self.assertEqual(reconstructed["status"], NEEDS_HUMAN)
        self.assertFalse(reconstructed["dependencies_unlocked"])

    def test_parallel_benchmarks_are_explicit_opt_in(self) -> None:
        self.assertFalse(ReviewPolicy().parallel_benchmarks)
        self.assertTrue(ReviewPolicy(parallel_benchmarks=True).parallel_benchmarks)

    def test_wall_budget_preflight_skips_command_lanes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo, owner = make_repo()
            try:
                report = run_demo(
                    repo=repo,
                    out=Path(directory) / "runs",
                    policy=ReviewPolicy(max_wall_seconds=1e-9),
                    test_command="definitely-not-a-command",
                    keep_worktrees=False,
                )
            finally:
                owner.cleanup()
        self.assertEqual(report["usage"]["preflight"]["wall_status"], NEEDS_HUMAN)
        self.assertEqual(report["gates"]["tests"]["execution_status"], "not_run")
        self.assertEqual(report["verdict"], NEEDS_HUMAN)


if __name__ == "__main__":
    unittest.main()
