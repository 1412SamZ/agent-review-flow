"""A small, auditable worktree-based code-review demo.

The demo deliberately keeps the reviewer implementation deterministic.  The
``HeuristicReviewer`` and ``Challenger`` are adapters with the same contract a
model-backed reviewer will use later.  The important part of this slice is the
orchestration: immutable refs, isolated worktrees, structured findings,
cross-examination, evidence, and an explicit verdict.

Run it with::

    PYTHONPATH=src python3 -m agent_flow.review_demo run \
        --repo /path/to/repo --base HEAD~1 --head HEAD \
        --test-command 'python3 -m unittest discover -s tests -v'

The command executes only an explicitly supplied test/benchmark command.  It
does not load project Agent config, post comments, or modify the source tree.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import re
import shlex
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median
from typing import Any, Iterable, Sequence
from uuid import uuid4


class ReviewDemoError(RuntimeError):
    """Raised when the review run cannot safely proceed."""


# These are workflow states.  ``run_command`` intentionally keeps its lower
# case execution statuses (pass/fail/error) so callers can distinguish a
# process failure from a workflow decision.
PASS = "PASS"
REWORK = "REWORK"
BLOCKED = "BLOCKED"
NEEDS_HUMAN = "NEEDS_HUMAN"


def estimate_tokens(value: Any) -> int:
    """Return a conservative, dependency-free token estimate.

    A real model adapter should replace this with provider usage metadata.  A
    four-characters-per-token estimate is deliberately conservative enough to
    enforce a local hard budget before a model is called.
    """

    if value is None:
        return 0
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return (len(value) + 3) // 4


def budget_preflight(policy: "ReviewPolicy", diff: str, started: float) -> dict[str, Any]:
    """Check unavoidable input cost before starting reviewer or command lanes.

    The estimate is deliberately conservative: the frozen diff is the minimum
    payload any lane must receive.  A run that already cannot fit that payload
    is stopped before launching tests or benchmarks, while the final usage
    ledger still performs the full post-run accounting when preflight passes.
    """

    diff_tokens = estimate_tokens(diff)
    elapsed = time.perf_counter() - started
    token_exceeded = policy.max_tokens is not None and diff_tokens > policy.max_tokens
    wall_exceeded = policy.max_wall_seconds is not None and elapsed > policy.max_wall_seconds
    reasons: list[str] = []
    if token_exceeded:
        reasons.append(f"diff input estimate {diff_tokens} > token budget {policy.max_tokens}")
    if wall_exceeded:
        reasons.append(f"preflight elapsed {elapsed:.6f}s > wall budget {policy.max_wall_seconds}s")
    return {
        "status": BLOCKED if reasons else PASS,
        "diff_input_tokens": diff_tokens,
        "elapsed_seconds": round(elapsed, 6),
        "token_status": BLOCKED if token_exceeded else PASS,
        "wall_status": NEEDS_HUMAN if wall_exceeded else PASS,
        "reasons": reasons,
    }


def _truncate_output(value: str, limit: int) -> str:
    """Keep both the root cause and the tail of a noisy command output."""

    if limit <= 0 or len(value) <= limit:
        return value
    marker = "\n...[truncated]...\n"
    if limit <= len(marker):
        return value[:limit]
    available = max(0, limit - len(marker))
    head = available // 2
    tail = available - head
    return value[:head] + marker + value[-tail:]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _run(
    args: Sequence[str],
    *,
    cwd: Path,
    check: bool = True,
    timeout: float = 120,
) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            list(args),
            cwd=cwd,
            text=True,
            capture_output=True,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReviewDemoError(f"command failed: {shlex.join(args)}: {exc}") from exc
    if check and result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise ReviewDemoError(f"command failed ({result.returncode}): {shlex.join(args)}\n{detail}")
    return result


def git(repo: Path, *args: str, check: bool = True) -> str:
    return _run(("git", *args), cwd=repo, check=check).stdout.strip()


def resolve_ref(repo: Path, ref: str) -> str:
    return git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")


@dataclass(frozen=True)
class ReviewPolicy:
    """Deterministic constraints shared by every lane."""

    allowed_paths: tuple[str, ...] = ()
    max_changed_files: int | None = None
    max_changed_lines: int | None = None
    require_performance_evidence: bool = False
    performance_tolerance: float = 0.0
    parallel_benchmarks: bool = False
    max_fix_rounds: int = 2
    diff_context: int = 20
    command_timeout_seconds: int = 300
    max_command_output_chars: int = 4000
    max_tokens: int | None = None
    max_wall_seconds: float | None = None

    def __post_init__(self) -> None:
        if self.max_changed_files is not None and self.max_changed_files < 0:
            raise ValueError("max_changed_files must be >= 0")
        if self.max_changed_lines is not None and self.max_changed_lines < 0:
            raise ValueError("max_changed_lines must be >= 0")
        if self.performance_tolerance < 0:
            raise ValueError("performance_tolerance must be >= 0")
        if self.max_fix_rounds < 0:
            raise ValueError("max_fix_rounds must be >= 0")
        if self.diff_context < 0:
            raise ValueError("diff_context must be >= 0")
        if self.command_timeout_seconds <= 0:
            raise ValueError("command_timeout_seconds must be > 0")
        if self.max_command_output_chars <= 0:
            raise ValueError("max_command_output_chars must be > 0")
        if self.max_tokens is not None and self.max_tokens <= 0:
            raise ValueError("max_tokens must be > 0 when provided")
        if self.max_wall_seconds is not None and self.max_wall_seconds <= 0:
            raise ValueError("max_wall_seconds must be > 0 when provided")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AddedLine:
    path: str
    line: int
    text: str


@dataclass
class Finding:
    """A finding that can be challenged and verified without prose parsing."""

    lane: str
    severity: str
    confidence: str
    path: str
    line: int
    category: str
    title: str
    trigger: str
    evidence: list[str] = field(default_factory=list)
    proposed_fix: str = ""
    rule_id: str = ""
    finding_id: str = ""
    status: str = "pending"
    status_reason: str = ""

    def __post_init__(self) -> None:
        if not self.finding_id:
            raw = f"{self.path}:{self.line}:{self.rule_id}:{self.title}"
            self.finding_id = f"F-{hashlib.sha1(raw.encode()).hexdigest()[:10]}"

    @property
    def fingerprint(self) -> str:
        return f"{self.path}:{self.line}:{self.rule_id}"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class WorktreeManager:
    repo: Path
    root: Path
    paths: dict[str, Path] = field(default_factory=dict)

    def add(self, role: str, ref: str) -> Path:
        if role in self.paths:
            return self.paths[role]
        path = self.root / role
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            raise ReviewDemoError(f"worktree path already exists: {path}")
        _run(("git", "worktree", "add", "--detach", str(path), ref), cwd=self.repo)
        self.paths[role] = path
        return path

    def cleanup(self) -> None:
        for path in reversed(list(self.paths.values())):
            try:
                _run(("git", "worktree", "remove", "--force", str(path)), cwd=self.repo, check=False)
            except ReviewDemoError:
                # Cleanup runs from a finally block.  A failed cleanup must not
                # hide the original review error; callers still get the paths
                # in the manifest for manual recovery.
                continue


def parse_added_lines(diff: str) -> list[AddedLine]:
    """Parse added lines from a unified diff, retaining their current line."""

    result: list[AddedLine] = []
    path: str | None = None
    current = 0
    for raw in diff.splitlines():
        if raw.startswith("+++ b/"):
            path = raw[6:]
            continue
        match = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", raw)
        if match:
            current = int(match.group(1))
            continue
        if path is None or raw.startswith(("--- ", "diff ", "index ")):
            continue
        if raw.startswith("+"):
            result.append(AddedLine(path, current, raw[1:]))
            current += 1
        elif raw.startswith("-"):
            continue
        else:
            current += 1
    return result


def changed_paths(diff: str) -> list[str]:
    """Return changed paths, including files that only have deletions."""

    paths: set[str] = set()
    old_path: str | None = None
    for raw in diff.splitlines():
        if raw.startswith("--- a/"):
            old_path = raw[6:]
        elif raw.startswith("+++ b/"):
            paths.add(raw[6:])
        elif raw == "+++ /dev/null" and old_path:
            paths.add(old_path)
    return sorted(paths)


def diff_delta(previous_diff: str, current_diff: str) -> str:
    """Build a small diff containing only newly added lines.

    This is the deterministic part of a diff-of-diff review.  A model adapter
    can use it on a rework attempt together with the unresolved finding IDs;
    unchanged context does not need to be sent again.
    """

    previous = {(item.path, item.line, item.text) for item in parse_added_lines(previous_diff)}
    current_lines = parse_added_lines(current_diff)
    selected = [item for item in current_lines if (item.path, item.line, item.text) not in previous]
    if not selected:
        return ""
    grouped: dict[str, list[AddedLine]] = {}
    for item in selected:
        grouped.setdefault(item.path, []).append(item)
    chunks: list[str] = []
    for path, items in grouped.items():
        chunks.append(f"diff --git a/{path} b/{path}")
        chunks.append(f"--- a/{path}")
        chunks.append(f"+++ b/{path}")
        for item in items:
            chunks.append(f"@@ -{item.line},0 +{item.line},1 @@")
            chunks.append(f"+{item.text}")
    return "\n".join(chunks) + "\n"


def diff_stats(repo: Path, base_sha: str, head_sha: str) -> dict[str, int]:
    raw = git(repo, "diff", "--numstat", base_sha, head_sha)
    files = added = deleted = 0
    for line in raw.splitlines():
        fields = line.split("\t")
        if len(fields) < 3:
            continue
        files += 1
        added += int(fields[0]) if fields[0].isdigit() else 0
        deleted += int(fields[1]) if fields[1].isdigit() else 0
    return {"files": files, "added": added, "deleted": deleted, "changed_lines": added + deleted}


class HeuristicReviewer:
    """A deterministic stand-in for a model reviewer in the demo."""

    GENERIC_RULES = (
        (
            "security.shell_true",
            re.compile(r"\bshell\s*=\s*True\b"),
            "P1",
            "security",
            "Shell execution is enabled for a changed command path",
            "An input reaching this call can become command injection",
            "Use an argument list and keep shell execution disabled unless the boundary is trusted",
        ),
        (
            "correctness.bare_except",
            re.compile(r"^\s*except\s*:\s*(?:pass)?\s*$"),
            "P1",
            "correctness",
            "A bare exception handler hides every failure on the changed path",
            "The error is swallowed, so callers cannot distinguish success from failure",
            "Catch the expected exception and preserve a failure signal or explicit fallback",
        ),
        (
            "performance.sleep",
            re.compile(r"\btime\.sleep\s*\("),
            "P2",
            "performance",
            "A blocking sleep was added to a potentially hot or request path",
            "The caller is delayed by the sleep duration on every execution",
            "Use an event/timer or prove that this path is not latency-sensitive",
        ),
    )

    DOMAIN_RULES = (
        (
            "android.jni_thread_affinity",
            re.compile(r"\bJNIEnv\s*\*"),
            "P1",
            "lifecycle",
            "JNIEnv is introduced on a changed line without visible thread-affinity evidence",
            "JNIEnv is thread-local; using a pointer from another thread is invalid",
            "Acquire JNIEnv on the current thread and verify attach/detach and reference lifetime",
        ),
        (
            "android.acquire_release_pair",
            re.compile(r"\bacquire\s*\("),
            "P1",
            "display-lifecycle",
            "A buffer acquire was added; acquire/release pairing needs verification",
            "An early return or callback can leak or reuse a buffer when release is not paired",
            "Trace every success and failure path to a matching release and fence handoff",
        ),
    )

    def review(self, lane: str, diff: str) -> list[Finding]:
        lines = parse_added_lines(diff)
        # A domain lane is intentionally independent: it only runs domain
        # rules.  Running generic rules twice would be duplicate evidence, not
        # an independent reproduction.
        rules = self.GENERIC_RULES
        if lane == "domain":
            domain_tokens = ("Surface", "BufferQueue", "GraphicBuffer", "JNIEnv", "Binder", "fence", "EGL", "Vulkan", "HWC")
            if not any(token in diff for token in domain_tokens):
                return []
            rules = self.DOMAIN_RULES
        findings: list[Finding] = []
        seen: set[str] = set()
        for item in lines:
            for rule_id, pattern, severity, category, title, trigger, proposed_fix in rules:
                if not pattern.search(item.text):
                    continue
                key = f"{item.path}:{item.line}:{rule_id}"
                if key in seen:
                    continue
                seen.add(key)
                findings.append(
                    Finding(
                        lane=lane,
                        severity=severity,
                        confidence="probable",
                        path=item.path,
                        line=item.line,
                        category=category,
                        title=title,
                        trigger=trigger,
                        evidence=[f"changed-line:{item.path}:{item.line}", f"rule:{rule_id}"],
                        proposed_fix=proposed_fix,
                        rule_id=rule_id,
                    )
                )
        return findings

    def review_incremental(self, lane: str, previous_diff: str, current_diff: str) -> list[Finding]:
        """Review only additions that were not present in the previous version."""

        return self.review(lane, diff_delta(previous_diff, current_diff))


class Challenger:
    """Cross-examines findings against the immutable diff, not reviewer prose."""

    def challenge(self, findings: Iterable[Finding], diff: str) -> list[Finding]:
        added = {(line.path, line.line, line.text) for line in parse_added_lines(diff)}
        by_path_line = {(path, line) for path, line, _ in added}
        result: list[Finding] = []
        for finding in findings:
            copy = Finding(**finding.to_dict())
            if (copy.path, copy.line) not in by_path_line:
                copy.status = "rejected"
                copy.status_reason = "location is not an added line in the frozen diff"
            else:
                copy.status = "confirmed"
                copy.confidence = "confirmed"
                copy.status_reason = "challenger reproduced the changed-line evidence"
            result.append(copy)
        return result


def run_command(
    command: str,
    cwd: Path,
    *,
    runs: int = 1,
    timeout: float = 300,
    max_output_chars: int = 4000,
) -> dict[str, Any]:
    """Execute an explicitly supplied command without a shell.

    The returned ``status`` is an execution status (lower case).  The caller
    must map it to a workflow state; an ``error`` is never a successful gate.
    """

    try:
        argv = shlex.split(command)
    except ValueError as exc:
        return {
            "command": command,
            "status": "error",
            "error_kind": "syntax",
            "error": f"invalid command: {exc}",
            "runs": [],
        }
    if not argv:
        return {"command": command, "status": "error", "error_kind": "syntax", "error": "empty command", "runs": []}
    timings: list[float] = []
    outputs: list[dict[str, Any]] = []
    for _ in range(max(1, runs)):
        started = time.perf_counter()
        try:
            completed = subprocess.run(
                argv,
                cwd=cwd,
                shell=False,
                text=True,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            return {
                "command": command,
                "status": "error",
                "error_kind": "timeout",
                "error": str(exc),
                "runs": outputs,
            }
        except OSError as exc:
            return {
                "command": command,
                "status": "error",
                "error_kind": "os",
                "error": str(exc),
                "runs": outputs,
            }
        elapsed = time.perf_counter() - started
        timings.append(elapsed)
        outputs.append(
            {
                "returncode": completed.returncode,
                "elapsed_seconds": round(elapsed, 6),
                "stdout": _truncate_output(completed.stdout, max_output_chars),
                "stderr": _truncate_output(completed.stderr, max_output_chars),
            }
        )
    return {
        "command": command,
        "status": "pass" if all(item["returncode"] == 0 for item in outputs) else "fail",
        "runs": outputs,
        "median_seconds": round(median(timings), 6),
    }


def _path_allowed(path: str, patterns: Sequence[str]) -> bool:
    """Match repository-relative paths without ``Path.match``'s parent climb."""

    normalized = path.replace("\\", "/")
    if normalized.startswith("./"):
        normalized = normalized[2:]
    if normalized.startswith("/") or normalized == ".." or normalized.startswith("../"):
        return False
    for raw_pattern in patterns:
        pattern = raw_pattern.replace("\\", "/")
        if pattern.startswith("./"):
            pattern = pattern[2:]
        if not any(char in pattern for char in "*?["):
            if normalized == pattern:
                return True
            continue
        path_parts = normalized.split("/")
        pattern_parts = pattern.split("/")

        def match(part_index: int, pattern_index: int) -> bool:
            if pattern_index == len(pattern_parts):
                return part_index == len(path_parts)
            part_pattern = pattern_parts[pattern_index]
            if part_pattern == "**":
                return match(part_index, pattern_index + 1) or (
                    part_index < len(path_parts) and match(part_index + 1, pattern_index)
                )
            return (
                part_index < len(path_parts)
                and fnmatch.fnmatchcase(path_parts[part_index], part_pattern)
                and match(part_index + 1, pattern_index + 1)
            )

        if match(0, 0):
            return True
    return False


def evaluate_minimality(policy: ReviewPolicy, stats: dict[str, int], paths: list[str]) -> dict[str, Any]:
    violations: list[str] = []
    if policy.allowed_paths:
        for path in paths:
            if not _path_allowed(path, policy.allowed_paths):
                violations.append(f"path outside allowlist: {path}")
    if policy.max_changed_files is not None and stats["files"] > policy.max_changed_files:
        violations.append(f"changed files {stats['files']} > {policy.max_changed_files}")
    if policy.max_changed_lines is not None and stats["changed_lines"] > policy.max_changed_lines:
        violations.append(f"changed lines {stats['changed_lines']} > {policy.max_changed_lines}")
    return {
        "status": BLOCKED if violations else PASS,
        "violations": violations,
        "note": "This demo gates the reviewed diff; a fix candidate should be gated again after patching.",
    }


def evaluate_performance(
    policy: ReviewPolicy,
    base_worktree: Path | None,
    head_worktree: Path,
    benchmark_command: str | None,
    benchmark_runs: int,
    *,
    timeout: float = 300,
    max_output_chars: int = 4000,
) -> dict[str, Any]:
    if not policy.require_performance_evidence and not benchmark_command:
        return {"status": PASS, "execution_status": "not_required"}
    if not benchmark_command or base_worktree is None:
        return {"status": BLOCKED, "execution_status": "not_run", "reason": "performance evidence was required but no benchmark was supplied"}
    command_args = {
        "runs": benchmark_runs,
        "timeout": timeout,
        "max_output_chars": max_output_chars,
    }
    if policy.parallel_benchmarks:
        # Parallel execution is an explicit opt-in.  It lowers wall time, but
        # can introduce resource contention and noisy comparisons on small
        # hosts.
        with ThreadPoolExecutor(max_workers=2) as executor:
            base_future = executor.submit(run_command, benchmark_command, base_worktree, **command_args)
            head_future = executor.submit(run_command, benchmark_command, head_worktree, **command_args)
            base = base_future.result()
            head = head_future.result()
        execution_mode = "parallel"
    else:
        # Serial is the reproducible default: base and head do not compete for
        # CPU, IO, cache, or thermal headroom while being compared.
        base = run_command(benchmark_command, base_worktree, **command_args)
        head = run_command(benchmark_command, head_worktree, **command_args)
        execution_mode = "serial"
    if base.get("status") != "pass" or head.get("status") != "pass":
        return {
            "status": BLOCKED,
            "execution_status": "fail",
            "execution_mode": execution_mode,
            "reason": "benchmark command failed",
            "base": base,
            "head": head,
        }
    base_time = float(base["median_seconds"])
    head_time = float(head["median_seconds"])
    if base_time <= 0:
        return {
            "status": NEEDS_HUMAN,
            "execution_status": "conditional",
            "execution_mode": execution_mode,
            "reason": "baseline duration is too small to compare",
            "base": base,
            "head": head,
        }
    delta = (head_time - base_time) / base_time
    status = BLOCKED if delta > policy.performance_tolerance else PASS
    return {
        "status": status,
        "execution_status": "fail" if status == BLOCKED else "pass",
        "execution_mode": execution_mode,
        "baseline_seconds": base_time,
        "candidate_seconds": head_time,
        "relative_delta": round(delta, 6),
        "tolerance": policy.performance_tolerance,
        "base": base,
        "head": head,
        "note": "The demo uses wall-clock median; production should use a controlled benchmark and p95/p99.",
    }


def _tests_gate(execution: dict[str, Any]) -> dict[str, Any]:
    """Map a command execution result to the canonical workflow vocabulary."""

    raw = execution.get("status", "error")
    if raw == "pass":
        status = PASS
    elif raw in {"fail", "error"}:
        status = BLOCKED
    elif raw == "not_run":
        status = BLOCKED
    else:
        status = NEEDS_HUMAN
    return {**execution, "execution_status": raw, "status": status}


def select_review_route(stats: dict[str, int], *, hard_failure: bool) -> dict[str, str]:
    """Select a cost-aware adapter tier before a model-backed lane is added."""

    if hard_failure:
        return {"risk": "high", "route": "rules-hard-stop"}
    if stats["changed_lines"] > 200 or stats["files"] > 20:
        return {"risk": "high", "route": "strong-model"}
    if stats["changed_lines"] > 50 or stats["files"] > 5:
        return {"risk": "medium", "route": "small-model"}
    return {"risk": "low", "route": "rules"}


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


class ReplayStateMachine:
    """Small deterministic state machine for the workflow replay contract.

    Events are plain JSON objects so the same implementation can consume
    ``events.jsonl`` after a process restart.  A late event for an old version
    is archived and never changes the current version.
    """

    def __init__(self, *, max_fix_rounds: int = 2, node: str = "review") -> None:
        if max_fix_rounds < 0:
            raise ValueError("max_fix_rounds must be >= 0")
        self.max_fix_rounds = max_fix_rounds
        self.state: dict[str, Any] = {
            "node": node,
            "current_version": None,
            "attempt": 0,
            "phase": "idle",
            "status": "PENDING",
            "rework_count": 0,
            "dependencies_unlocked": False,
            "archived_versions": [],
            "feedback": [],
        }
        self.events: list[dict[str, Any]] = []

    def _record(self, event: dict[str, Any]) -> None:
        self.events.append({"recorded_at": utc_now(), **event})

    def record(self, event: dict[str, Any]) -> None:
        """Append a controller-owned event that does not change state."""

        self._record(event)

    def _archive_stale(self, event: dict[str, Any]) -> None:
        version = event.get("version")
        if version and version not in self.state["archived_versions"]:
            self.state["archived_versions"].append(version)
        self._record({"type": "stale_event_archived", "version": version, "source": event.get("type")})

    def apply(self, event: dict[str, Any]) -> dict[str, Any]:
        event_type = event.get("type")
        version = event.get("version")
        if event_type == "candidate_submitted":
            if not version:
                raise ValueError("candidate_submitted requires version")
            self.state.update(
                {
                    "current_version": version,
                    "attempt": int(event.get("attempt", self.state["attempt"] + 1)),
                    "phase": "verification",
                    "status": "PENDING",
                    "feedback": [],
                    "dependencies_unlocked": False,
                }
            )
            self._record(event)
            return self.state

        if self.state["current_version"] is None or version != self.state["current_version"]:
            self._archive_stale(event)
            return self.state

        if event_type == "cross_examination":
            self._record(event)
            if event.get("resolution") in {"retracted", "rejected"}:
                self._record(
                    {
                        "type": "finding_withdrawn",
                        "version": version,
                        "finding_id": event.get("finding_id"),
                        "evidence": event.get("evidence", []),
                    }
                )
            return self.state

        if event_type == "decision":
            status = event.get("status")
            if status not in {PASS, REWORK, BLOCKED, NEEDS_HUMAN}:
                self._record(event)
                return self.state
            self.state["status"] = status
            self.state["phase"] = "decided"
            self.state["dependencies_unlocked"] = status == PASS
            self.state["feedback"] = list(event.get("feedback", []))
            self._record(event)
            return self.state

        if event_type != "review_complete":
            self._record(event)
            return self.state

        checks = event.get("checks", [])
        controller_verdict = event.get("verdict")
        hard_checks = [check for check in checks if check.get("hard", True)]
        hard_failures = [check for check in hard_checks if check.get("status") == "FAIL"]
        missing_evidence = [
            check
            for check in hard_checks
            if check.get("status") != "PASS" or not check.get("evidence")
        ]
        if controller_verdict == NEEDS_HUMAN:
            self.state["status"] = NEEDS_HUMAN
            self.state["dependencies_unlocked"] = False
            self.state["feedback"] = ["controller verdict requires human decision"]
        elif not hard_checks:
            self.state["status"] = BLOCKED
            self.state["feedback"] = ["no hard acceptance criterion was independently verified"]
        elif hard_failures:
            if self.state["rework_count"] < self.max_fix_rounds:
                self.state["rework_count"] += 1
                self.state["status"] = REWORK
                self.state["feedback"] = [
                    f"resolve hard failures: {', '.join(str(item.get('id', 'unknown')) for item in hard_failures)}"
                ]
            else:
                self.state["status"] = NEEDS_HUMAN
                self.state["feedback"] = ["rework budget exhausted; human decision required"]
        elif missing_evidence:
            self.state["status"] = BLOCKED
            self.state["feedback"] = [
                "missing independent evidence for: "
                + ", ".join(
                    f"{item.get('id', 'unknown')} (owner: {item.get('evidence_owner', 'evidence-owner')})"
                    for item in missing_evidence
                )
            ]
        else:
            self.state["status"] = PASS
            self.state["feedback"] = []
            self.state["dependencies_unlocked"] = True
            preferences = [item for item in event.get("opinions", []) if item.get("kind") == "preference"]
            if preferences:
                self.state["feedback"] = ["preference recorded without reopening an accepted candidate"]
        self.state["phase"] = "decided"
        self._record(
            {
                "type": "decision",
                "version": version,
                "status": self.state["status"],
                "dependencies_unlocked": self.state["dependencies_unlocked"],
                "feedback": self.state["feedback"],
            }
        )
        return self.state

    def replay(self, events: Iterable[dict[str, Any]]) -> dict[str, Any]:
        for event in events:
            self.apply(event)
        return self.state


def write_replay_artifacts(root: Path, policy: ReviewPolicy, state: dict[str, Any], events: Iterable[dict[str, Any]]) -> None:
    """Persist the controller contract alongside every review run."""

    _write_json(
        root / "plan.json",
        {
            "max_fix_rounds": policy.max_fix_rounds,
            "max_tokens": policy.max_tokens,
            "max_wall_seconds": policy.max_wall_seconds,
            "nodes": [{"id": "review", "dependencies": [], "write_scope": "artifacts/review"}],
        },
    )
    _write_json(root / "state.json", state)
    events_path = root / "events.jsonl"
    events_path.write_text(
        "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events),
        encoding="utf-8",
    )


def render_report(report: dict[str, Any]) -> str:
    verdict = report["verdict"]
    lines = [
        f"# Review Demo `{report['run_id']}`",
        "",
        f"- Verdict: **{verdict}**",
        f"- Base: `{report['base_sha']}`",
        f"- Head: `{report['head_sha']}`",
        f"- Mode: `{report['mode']}`",
        f"- Workflow state: `{report['workflow_state']['status']}`",
        "",
        "## Gates",
        "",
        f"- Minimality: `{report['gates']['minimality']['status']}`",
        f"- Performance: `{report['gates']['performance']['status']}`",
        f"- Tests: `{report['gates']['tests']['status']}`",
        "",
        "## Routing and budget",
        "",
        f"- Route: `{report['routing']['route']}` ({report['routing']['risk']})",
        f"- Domain lane short-circuited: `{report['routing']['domain_short_circuited']}`",
        f"- Estimated tokens: `{report['usage']['total_tokens']}`",
        f"- Token budget: `{report['usage']['budget_tokens']}` ({report['usage']['budget_status']})",
        f"- Wall budget: `{report['usage']['budget_wall_seconds']}` ({report['usage']['wall_budget_status']})",
        "",
        "## Findings",
        "",
    ]
    findings = report["findings"]
    if not findings:
        lines.append("No findings.")
    else:
        for finding in findings:
            lines.extend(
                [
                    f"### [{finding['severity']}] {finding['title']} — `{finding['path']}:{finding['line']}`",
                    "",
                    f"- Status: `{finding['status']}` ({finding['confidence']})",
                    f"- Trigger: {finding['trigger']}",
                    f"- Evidence: {', '.join(finding['evidence'])}",
                    f"- Minimal fix: {finding['proposed_fix']}",
                    "",
                ]
            )
    lines.extend(
        [
            "## Limits",
            "",
            "This demo uses deterministic heuristics as reviewer adapters. Replace them with read-only model lanes only after the worktree, schema, evidence, and verdict gates are stable.",
            "",
        ]
    )
    return "\n".join(lines)


def run_demo(
    *,
    repo: Path,
    base_ref: str = "HEAD~1",
    head_ref: str = "HEAD",
    out: Path,
    policy: ReviewPolicy | None = None,
    spec: str = "",
    test_command: str | None = None,
    benchmark_command: str | None = None,
    benchmark_runs: int = 3,
    keep_worktrees: bool = True,
) -> dict[str, Any]:
    repo = repo.resolve()
    if not (repo / ".git").exists() and not (repo / "HEAD").exists():
        raise ReviewDemoError(f"not a Git worktree: {repo}")
    base_sha = resolve_ref(repo, base_ref)
    head_sha = resolve_ref(repo, head_ref)
    if base_sha == head_sha:
        raise ReviewDemoError("base and head resolve to the same commit")
    policy = policy or ReviewPolicy()
    run_id = f"review-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex[:6]}"
    out = out.resolve() / run_id
    out.mkdir(parents=True, exist_ok=True)
    manager = WorktreeManager(repo, out / "worktrees")
    started = time.perf_counter()
    try:
        diff = git(repo, "diff", f"--unified={policy.diff_context}", base_sha, head_sha)
        paths = changed_paths(diff)
        stats = diff_stats(repo, base_sha, head_sha)

        # Only create worktrees that are actually consumed by this run.
        manager.add("generic", head_sha)
        preflight = budget_preflight(policy, diff, started)
        base_worktree = None
        if preflight["status"] == PASS:
            base_worktree = manager.add("baseline", base_sha) if benchmark_command else None
            # Worktree creation itself can consume a tight wall budget, so
            # re-check immediately before launching any reviewer or command.
            preflight = budget_preflight(policy, diff, started)

        if preflight["status"] == PASS:
            heuristic = HeuristicReviewer()
            generic_findings = heuristic.review("generic", diff)
            hard_generic_failure = any(item.severity in {"P0", "P1"} for item in generic_findings)
            if hard_generic_failure:
                # Evidence layering short-circuit: a deterministic hard failure is
                # enough to block this candidate, so do not spend another lane on
                # lower-value refinement.  Challenger still checks locations.
                domain_findings: list[Finding] = []
                domain_short_circuited = True
            else:
                domain_findings = heuristic.review("domain", diff)
                domain_short_circuited = False
            candidate_findings = generic_findings + domain_findings
            challenged = Challenger().challenge(candidate_findings, diff)

            # De-duplicate only if genuinely independent rules report the same
            # fingerprint.  The domain lane no longer repeats generic rules.
            merged: dict[str, Finding] = {}
            for finding in challenged:
                existing = merged.get(finding.fingerprint)
                if existing is None:
                    merged[finding.fingerprint] = finding
                    continue
                existing.evidence = sorted(set(existing.evidence + finding.evidence + [f"independent-lane:{finding.lane}"]))
                existing.status_reason = "same finding reproduced by independent rules"
                existing.confidence = "confirmed"
                existing.status = "confirmed"
            findings = sorted(merged.values(), key=lambda item: (item.severity, item.path, item.line))
        else:
            # The generic worktree is still created so the output contract and
            # CLI report path remain stable, but no reviewer or command lane is
            # launched after a failed preflight.
            findings = []
            hard_generic_failure = False
            domain_short_circuited = True

        if preflight["status"] == PASS:
            tests_execution: dict[str, Any] = {"status": "not_run", "command": test_command}
            if test_command:
                tests_execution = run_command(
                    test_command,
                    manager.paths["generic"],
                    timeout=policy.command_timeout_seconds,
                    max_output_chars=policy.max_command_output_chars,
                )
            tests = _tests_gate(tests_execution)
            minimality = evaluate_minimality(policy, stats, paths)
            performance = evaluate_performance(
                policy,
                base_worktree,
                manager.paths["generic"],
                benchmark_command,
                benchmark_runs,
                timeout=policy.command_timeout_seconds,
                max_output_chars=policy.max_command_output_chars,
            )
        else:
            reason = "budget preflight stopped reviewer and command lanes"
            tests = {"command": test_command, "execution_status": "not_run", "status": NEEDS_HUMAN, "reason": reason}
            minimality = {"status": NEEDS_HUMAN, "violations": [], "note": reason}
            performance = {"status": NEEDS_HUMAN, "execution_status": "not_run", "reason": reason}

        command_output = {"tests": tests, "performance": performance}
        usage = {
            "diff_input_tokens": estimate_tokens(diff),
            "finding_output_tokens": estimate_tokens([finding.to_dict() for finding in findings]),
            "command_output_tokens": estimate_tokens(command_output),
            "preflight": preflight,
        }
        usage["total_tokens"] = sum(
            value for key, value in usage.items() if key != "preflight" and isinstance(value, int)
        )
        usage["budget_tokens"] = policy.max_tokens
        usage["budget_status"] = (
            BLOCKED
            if preflight["token_status"] == BLOCKED
            or (policy.max_tokens is not None and usage["total_tokens"] > policy.max_tokens)
            else PASS
        )
        elapsed = time.perf_counter() - started
        usage["wall_seconds"] = round(elapsed, 6)
        usage["budget_wall_seconds"] = policy.max_wall_seconds
        usage["wall_budget_status"] = (
            NEEDS_HUMAN
            if preflight["wall_status"] == NEEDS_HUMAN
            or (policy.max_wall_seconds is not None and elapsed > policy.max_wall_seconds)
            else PASS
        )

        if any(item.status == "confirmed" and item.severity in {"P0", "P1"} for item in findings):
            verdict = BLOCKED
        elif minimality["status"] == BLOCKED or performance["status"] == BLOCKED or tests["status"] == BLOCKED:
            verdict = BLOCKED
        elif usage["budget_status"] == BLOCKED or usage["wall_budget_status"] == NEEDS_HUMAN:
            verdict = NEEDS_HUMAN
        elif performance["status"] == NEEDS_HUMAN or tests["status"] == NEEDS_HUMAN:
            verdict = NEEDS_HUMAN
        else:
            verdict = PASS

        routing = select_review_route(stats, hard_failure=hard_generic_failure)
        if preflight["status"] != PASS:
            routing_reason = "budget preflight stopped execution"
        elif domain_short_circuited:
            routing_reason = "confirmed hard finding"
        else:
            routing_reason = "normal evidence path"
        # Feed the same decision into the replay controller.  A review run is
        # read-only, so a hard failure becomes REWORK while fix rounds remain;
        # the externally reported verdict stays BLOCKED until a patched
        # candidate is actually submitted and verified.
        replay_controller = ReplayStateMachine(max_fix_rounds=policy.max_fix_rounds)
        replay_controller.record({"type": "run_started", "version": head_sha, **routing})
        replay_controller.apply({"type": "candidate_submitted", "version": head_sha, "attempt": 1})
        hard_gate_failure = any(
            gate.get("status") == BLOCKED for gate in (minimality, performance, tests)
        )
        if any(item.status == "confirmed" and item.severity in {"P0", "P1"} for item in findings) or hard_gate_failure:
            replay_checks = [{"id": "hard-gate", "hard": True, "status": "FAIL", "evidence": ["manifest.json"]}]
        else:
            replay_checks = [{"id": "review-gates", "hard": True, "status": "PASS", "evidence": ["manifest.json"]}]
        replay_state = replay_controller.apply(
            {"type": "review_complete", "version": head_sha, "checks": replay_checks, "verdict": verdict}
        ).copy()
        replay_events = replay_controller.events
        report: dict[str, Any] = {
            "run_id": run_id,
            "created_at": utc_now(),
            "repo": str(repo),
            "base_ref": base_ref,
            "head_ref": head_ref,
            "base_sha": base_sha,
            "head_sha": head_sha,
            "spec": spec,
            "mode": "deterministic-demo",
            "policy": policy.to_dict(),
            "diff_stats": stats,
            "changed_paths": paths,
            "worktrees": {role: str(path) for role, path in manager.paths.items()},
            "findings": [finding.to_dict() for finding in findings],
            "gates": {"minimality": minimality, "performance": performance, "tests": tests},
            "routing": {
                **routing,
                "domain_short_circuited": domain_short_circuited,
                "reason": routing_reason,
                "budget_preflight": preflight["status"],
            },
            "usage": usage,
            "workflow_state": replay_state,
            "verdict": verdict,
        }
        _write_json(out / "manifest.json", report)
        _write_json(out / "findings.json", report["findings"])
        (out / "report.md").write_text(render_report(report), encoding="utf-8")
        write_replay_artifacts(out, policy, replay_state, replay_events)
        return report
    finally:
        if not keep_worktrees:
            manager.cleanup()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the isolated worktree code-review demo")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="review a Git diff with deterministic demo lanes")
    run.add_argument("--repo", type=Path, required=True)
    run.add_argument("--base", default="HEAD~1")
    run.add_argument("--head", default="HEAD")
    run.add_argument("--out", type=Path, default=Path(".stark-review/runs"))
    run.add_argument("--spec", default="")
    run.add_argument("--allow-path", action="append", default=[])
    run.add_argument("--max-changed-files", type=int)
    run.add_argument("--max-changed-lines", type=int)
    run.add_argument("--require-performance-evidence", action="store_true")
    run.add_argument("--performance-tolerance", type=float, default=0.0)
    run.add_argument(
        "--parallel-benchmarks",
        action="store_true",
        help="run base/head benchmarks concurrently (faster, but less reproducible)",
    )
    run.add_argument("--test-command")
    run.add_argument("--benchmark-command")
    run.add_argument("--benchmark-runs", type=int, default=3)
    run.add_argument("--diff-context", type=int, default=20, help="unified diff context lines (default: 20)")
    run.add_argument("--command-timeout", type=int, default=300)
    run.add_argument("--max-command-output-chars", type=int, default=4000)
    run.add_argument("--max-fix-rounds", type=int, default=2)
    run.add_argument("--max-tokens", type=int)
    run.add_argument("--max-wall-seconds", type=float)
    run.add_argument("--remove-worktrees", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command != "run":
        return 2
    try:
        policy = ReviewPolicy(
            allowed_paths=tuple(args.allow_path),
            max_changed_files=args.max_changed_files,
            max_changed_lines=args.max_changed_lines,
            require_performance_evidence=args.require_performance_evidence,
            performance_tolerance=args.performance_tolerance,
            parallel_benchmarks=args.parallel_benchmarks,
            max_fix_rounds=args.max_fix_rounds,
            diff_context=args.diff_context,
            command_timeout_seconds=args.command_timeout,
            max_command_output_chars=args.max_command_output_chars,
            max_tokens=args.max_tokens,
            max_wall_seconds=args.max_wall_seconds,
        )
        report = run_demo(
            repo=args.repo,
            base_ref=args.base,
            head_ref=args.head,
            out=args.out,
            policy=policy,
            spec=args.spec,
            test_command=args.test_command,
            benchmark_command=args.benchmark_command,
            benchmark_runs=args.benchmark_runs,
            keep_worktrees=not args.remove_worktrees,
        )
    except (ReviewDemoError, ValueError) as exc:
        print(f"review demo failed: {exc}", file=sys.stderr)
        return 2
    run_dir = Path(report["worktrees"]["generic"]).parent.parent
    print(f"verdict: {report['verdict']}")
    print(f"report: {run_dir / 'report.md'}")
    print(f"manifest: {run_dir / 'manifest.json'}")
    # CI must not silently treat missing evidence or a command error as a pass.
    return 0 if report["verdict"] == PASS else 1


if __name__ == "__main__":
    raise SystemExit(main())
