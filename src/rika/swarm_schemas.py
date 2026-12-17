"""Swarm schemas, allowed_paths prefix safety, and Kahn DAG validation."""

from __future__ import annotations

import json
import re
from collections import deque
from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, ValidationError, field_validator

from rika.compiler import _extract_first_fenced_block

WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

_GLOB_CHARS = frozenset("*?[]")
_TASK_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")
_FORBIDDEN_SEGMENTS = frozenset({"", ".", ".."})
_FORBIDDEN_META_SEGMENTS = frozenset({".git", ".rika"})

_MUTABLE_UPDATE_STATUSES = frozenset({"QUEUED", "REDO", "UNFINISHED"})
_ACTIVE_BLOCKING_FINISH_STATUSES = frozenset(
    {"QUEUED", "RUNNING", "VERIFYING", "REDO", "UNFINISHED"}
)
_RUNNABLE_OR_ACTIVE_STATUSES = frozenset({"QUEUED", "RUNNING", "VERIFYING", "REDO"})
_DEAD_TERMINAL_STATUSES = frozenset({"INVALID", "CANCELLED"})


class SwarmSchemaError(ValueError):
    """Raised when swarm allowed_paths, JSON schemas, or task DAG constraints fail."""


def _validate_rel_posix_segments(norm_path: str) -> bool:
    """Return True if all segments of `norm_path` are safe cross-platform path segments."""
    if not norm_path:
        return False
    for seg in norm_path.split("/"):
        if seg != seg.strip():
            return False
        if seg in _FORBIDDEN_SEGMENTS:
            return False
        if seg.casefold() in _FORBIDDEN_META_SEGMENTS:
            return False
        if seg.split(".", 1)[0].rstrip(" ").upper() in WINDOWS_RESERVED_NAMES:
            return False
    return True


def _normalize_single_rel_path(raw: str) -> str | None:
    """Validate basic POSIX safety of a relative non-wildcard path and strip trailing `/`."""
    if not isinstance(raw, str) or not raw or raw != raw.strip():
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        return None
    if "\\" in raw or ":" in raw or "`" in raw:
        return None
    if raw.startswith("/") or "//" in raw:
        return None
    norm = raw[:-1] if raw.endswith("/") else raw
    if not _validate_rel_posix_segments(norm):
        return None
    return norm


def validate_allowed_paths(paths: list[str]) -> list[str]:
    """Validate and normalize task `allowed_paths` prefixes."""
    if not isinstance(paths, list) or not paths:
        raise SwarmSchemaError("allowed_paths must be a non-empty list of paths")

    normalized: list[str] = []
    seen_folded: set[str] = set()

    for raw in paths:
        if not isinstance(raw, str):
            raise SwarmSchemaError(f"allowed_paths entry must be a string, got {type(raw).__name__}")
        if raw == "*":
            norm = "*"
        else:
            if any(ch in raw for ch in _GLOB_CHARS):
                raise SwarmSchemaError(
                    f"Glob characters (*, ?, [, ]) are forbidden in allowed_paths: {raw!r}"
                )
            norm = _normalize_single_rel_path(raw)
            if norm is None:
                raise SwarmSchemaError(f"Invalid or unsafe allowed_path: {raw!r}")

        folded = norm.casefold()
        if folded in seen_folded:
            raise SwarmSchemaError(f"Duplicate allowed_path (case-insensitive): {raw!r}")
        seen_folded.add(folded)
        normalized.append(norm)

    if "*" in seen_folded and len(normalized) > 1:
        raise SwarmSchemaError("Wildcard '*' in allowed_paths cannot be combined with other paths")

    return normalized


def path_within_allowed_prefixes(rel_posix_path: str, allowed_paths: list[str]) -> bool:
    """Return True if `rel_posix_path` is safe and matches any prefix in `allowed_paths`."""
    norm_rel = _normalize_single_rel_path(rel_posix_path)
    if norm_rel is None or not allowed_paths:
        return False

    rel_folded = norm_rel.casefold()
    for raw_prefix in allowed_paths:
        if raw_prefix == "*":
            return True
        norm_prefix = _normalize_single_rel_path(raw_prefix)
        if norm_prefix is None:
            continue
        prefix_folded = norm_prefix.casefold()
        if rel_folded == prefix_folded or rel_folded.startswith(prefix_folded + "/"):
            return True
    return False


def paths_conflict(paths_a: list[str], paths_b: list[str]) -> bool:
    """Return True if any prefix in `paths_a` overlaps any prefix in `paths_b`."""
    if not paths_a or not paths_b:
        return False

    norm_a_list: list[str] = []
    for raw_a in paths_a:
        if raw_a == "*":
            norm_a_list.append("*")
        else:
            norm_a = _normalize_single_rel_path(raw_a)
            if norm_a is not None:
                norm_a_list.append(norm_a.casefold())

    norm_b_list: list[str] = []
    for raw_b in paths_b:
        if raw_b == "*":
            norm_b_list.append("*")
        else:
            norm_b = _normalize_single_rel_path(raw_b)
            if norm_b is not None:
                norm_b_list.append(norm_b.casefold())

    for a in norm_a_list:
        for b in norm_b_list:
            if a == "*" or b == "*":
                return True
            if a == b or b.startswith(a + "/") or a.startswith(b + "/"):
                return True
    return False


def _clean_non_empty_str_list(items: list[str], *, field_name: str) -> list[str]:
    cleaned: list[str] = []
    for item in items:
        s = item.strip()
        if not s:
            raise ValueError(f"{field_name} items must be non-empty strings")
        cleaned.append(s)
    return list(dict.fromkeys(cleaned))


class SwarmPlanTask(BaseModel):
    """Single task entry inside an Orchestrator `rika-swarm-plan` JSON block."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(validation_alias=AliasChoices("key", "task_key"))
    title: str
    description: str = ""
    acceptance_criteria: list[str] = Field(default_factory=list)
    allowed_paths: list[str]
    depends_on: list[str] = Field(default_factory=list)
    preferred_agent: str | None = None
    priority: int = 100

    @field_validator("key")
    @classmethod
    def _validate_key(cls, value: str) -> str:
        cleaned = value.strip()
        if _TASK_KEY_RE.fullmatch(cleaned) is None:
            raise ValueError(
                "task key must match ^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$"
            )
        return cleaned

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("task title must be non-empty")
        return cleaned

    @field_validator("allowed_paths")
    @classmethod
    def _validate_paths(cls, value: list[str]) -> list[str]:
        return validate_allowed_paths(value)

    @field_validator("depends_on")
    @classmethod
    def _validate_depends_on(cls, value: list[str]) -> list[str]:
        return _clean_non_empty_str_list(value, field_name="depends_on")

    @field_validator("acceptance_criteria")
    @classmethod
    def _validate_acceptance(cls, value: list[str]) -> list[str]:
        return [item.strip() for item in value if item.strip()]

    @field_validator("preferred_agent")
    @classmethod
    def _normalize_preferred_agent(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("priority", mode="before")
    @classmethod
    def _reject_bool_priority(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("priority must be an integer")
        return value


class SwarmTaskUpdate(BaseModel):
    """Existing-task update entry inside an Orchestrator `rika-swarm-plan` JSON block."""

    model_config = ConfigDict(extra="forbid")

    task_key: str = Field(validation_alias=AliasChoices("task_key", "key"))
    status: Literal["QUEUED", "INVALID", "CANCELLED"] | None = None
    title: str | None = None
    description: str | None = None
    acceptance_criteria: list[str] | None = None
    allowed_paths: list[str] | None = None
    depends_on: list[str] | None = None
    notes: str | None = None

    @field_validator("task_key")
    @classmethod
    def _validate_task_key(cls, value: str) -> str:
        cleaned = value.strip()
        if _TASK_KEY_RE.fullmatch(cleaned) is None:
            raise ValueError(
                "task_key must match ^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$"
            )
        return cleaned

    @field_validator("title")
    @classmethod
    def _validate_optional_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("task title must be non-empty when provided")
        return cleaned

    @field_validator("allowed_paths")
    @classmethod
    def _validate_optional_paths(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return validate_allowed_paths(value)

    @field_validator("depends_on")
    @classmethod
    def _validate_optional_deps(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return _clean_non_empty_str_list(value, field_name="depends_on")

    @field_validator("acceptance_criteria")
    @classmethod
    def _validate_optional_acceptance(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return [item.strip() for item in value if item.strip()]


class SwarmPlanBlock(BaseModel):
    """Structured Orchestrator output parsed from a top-level `rika-swarm-plan` fence."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["PLAN", "CONTINUE", "FINISH"]
    summary: str = ""
    tasks: list[SwarmPlanTask] = Field(default_factory=list)
    task_updates: list[SwarmTaskUpdate] = Field(default_factory=list)


class SwarmVerdictBlock(BaseModel):
    """Structured Tier 2 Verifier output parsed from a top-level `rika-verdict` fence."""

    model_config = ConfigDict(extra="forbid")

    verdict: Literal["FINISHED", "REDO", "INVALID", "UNFINISHED"]
    summary: str
    fix_instructions: str = ""

    @field_validator("summary")
    @classmethod
    def _validate_summary(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("verdict summary must be non-empty")
        return cleaned


def _extract_fenced_model[ModelT: BaseModel](
    raw_md: str,
    info_name: str,
    model_cls: type[ModelT],
) -> ModelT:
    found_opener, block_body, _ = _extract_first_fenced_block(raw_md, info_name)
    if not found_opener or block_body is None:
        raise SwarmSchemaError(f"Missing or unclosed ```{info_name}``` block")

    try:
        parsed = json.loads(block_body)
    except json.JSONDecodeError as exc:
        raise SwarmSchemaError(f"Invalid JSON in ```{info_name}``` block: {exc}") from exc

    if not isinstance(parsed, dict):
        raise SwarmSchemaError(f"Expected JSON object in ```{info_name}``` block")

    try:
        return model_cls.model_validate(parsed)
    except ValidationError as exc:
        raise SwarmSchemaError(f"Invalid ```{info_name}``` schema: {exc}") from exc


def extract_swarm_plan(raw_md: str) -> SwarmPlanBlock:
    """Extract and validate the first top-level `rika-swarm-plan` JSON block."""
    return _extract_fenced_model(raw_md, "rika-swarm-plan", SwarmPlanBlock)


def extract_swarm_verdict(raw_md: str) -> SwarmVerdictBlock:
    """Extract and validate the first top-level `rika-verdict` JSON block."""
    return _extract_fenced_model(raw_md, "rika-verdict", SwarmVerdictBlock)


def _snapshot_existing_task(row: dict[str, Any]) -> dict[str, Any]:
    raw_key = row.get("task_key") if "task_key" in row else row.get("key")
    if not isinstance(raw_key, str) or not raw_key.strip():
        raise SwarmSchemaError("Existing task row missing valid task_key")
    task_key = raw_key.strip()

    status = row.get("status")
    if not isinstance(status, str) or not status:
        raise SwarmSchemaError(f"Existing task '{task_key}' missing status")

    if "depends_on" in row and row["depends_on"] is not None:
        raw_deps = row["depends_on"]
        if not isinstance(raw_deps, list):
            raise SwarmSchemaError(f"Existing task '{task_key}' has invalid depends_on")
        deps = [str(item).strip() for item in raw_deps]
    else:
        raw_json = row.get("depends_on_json") or "[]"
        try:
            parsed = json.loads(raw_json) if isinstance(raw_json, str) else []
        except json.JSONDecodeError as exc:
            raise SwarmSchemaError(
                f"Existing task '{task_key}' has invalid depends_on_json: {exc}"
            ) from exc
        if not isinstance(parsed, list):
            raise SwarmSchemaError(
                f"Existing task '{task_key}' depends_on_json must decode to a list"
            )
        deps = [str(item).strip() for item in parsed]

    return {
        "task_key": task_key,
        "status": status,
        "depends_on": deps,
    }


def _apply_virtual_task_updates(
    virtual_tasks: dict[str, dict[str, Any]],
    updates: list[SwarmTaskUpdate],
) -> None:
    seen_update_keys: set[str] = set()
    for upd in updates:
        tkey = upd.task_key
        if tkey in seen_update_keys:
            raise SwarmSchemaError(f"Duplicate task_update for task_key '{tkey}'")
        seen_update_keys.add(tkey)

        target = virtual_tasks.get(tkey)
        if target is None:
            raise SwarmSchemaError(f"task_update targets unknown task_key '{tkey}'")

        cur_status = target["status"]
        if cur_status not in _MUTABLE_UPDATE_STATUSES:
            raise SwarmSchemaError(
                f"Cannot update task '{tkey}' in status '{cur_status}'; "
                "only QUEUED, REDO, or UNFINISHED tasks may be updated"
            )
        if cur_status in ("REDO", "UNFINISHED") and upd.status is None:
            raise SwarmSchemaError(
                f"task_update targeting {cur_status} task '{tkey}' must explicitly set "
                "status to QUEUED, INVALID, or CANCELLED"
            )

        if upd.status is not None:
            target["status"] = upd.status
        if upd.depends_on is not None:
            target["depends_on"] = list(upd.depends_on)


def _validate_plan_action_state(
    plan: SwarmPlanBlock,
    virtual_tasks: dict[str, dict[str, Any]],
    *,
    cycle_no: int,
) -> None:
    active_blocking_finish = [
        k
        for k, t in virtual_tasks.items()
        if t["status"] in _ACTIVE_BLOCKING_FINISH_STATUSES
    ]

    if plan.action == "PLAN":
        if cycle_no == 0 and not plan.tasks:
            raise SwarmSchemaError("Cycle 0 PLAN must define at least one task")
        if cycle_no > 0 and active_blocking_finish:
            raise SwarmSchemaError(
                "PLAN action is forbidden while active tasks exist "
                f"({', '.join(active_blocking_finish)}); use CONTINUE"
            )
        if not plan.tasks:
            raise SwarmSchemaError("PLAN action must define at least one task")
    elif plan.action == "FINISH":
        if plan.tasks:
            raise SwarmSchemaError("FINISH action cannot add new tasks")
        if active_blocking_finish:
            raise SwarmSchemaError(
                "Cannot FINISH while active/unfinished tasks remain: "
                f"{', '.join(active_blocking_finish)}"
            )
    elif plan.action == "CONTINUE":
        has_runnable = any(
            t["status"] in _RUNNABLE_OR_ACTIVE_STATUSES
            for t in virtual_tasks.values()
        )
        if not plan.tasks and not has_runnable:
            raise SwarmSchemaError(
                "No-op CONTINUE rejected: tasks=[] leaves zero "
                "QUEUED, RUNNING, VERIFYING, or REDO tasks"
            )


def _validate_kahn_dag(all_tasks: dict[str, dict[str, Any]]) -> None:
    dag_tasks = {
        k: t
        for k, t in all_tasks.items()
        if t["status"] not in _DEAD_TERMINAL_STATUSES
    }
    adj: dict[str, list[str]] = {k: [] for k in dag_tasks}
    in_degree: dict[str, int] = {k: 0 for k in dag_tasks}

    for tkey, task in dag_tasks.items():
        seen_deps: set[str] = set()
        for dep in task["depends_on"]:
            if dep not in all_tasks:
                raise SwarmSchemaError(
                    f"Task '{tkey}' depends on missing task '{dep}'"
                )
            dep_status = all_tasks[dep]["status"]
            if dep_status in _DEAD_TERMINAL_STATUSES:
                raise SwarmSchemaError(
                    f"Task '{tkey}' cannot depend on {dep_status} task '{dep}'"
                )
            if dep == tkey:
                raise SwarmSchemaError(
                    f"Self-dependency cycle detected: task '{tkey}' cannot depend on itself"
                )
            if dep not in seen_deps:
                seen_deps.add(dep)
                adj[dep].append(tkey)
                in_degree[tkey] += 1

    queue: deque[str] = deque(k for k, deg in in_degree.items() if deg == 0)
    visited = 0
    while queue:
        node = queue.popleft()
        visited += 1
        for nxt in adj[node]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)

    if visited != len(dag_tasks):
        cyclic = sorted(k for k, deg in in_degree.items() if deg > 0)
        raise SwarmSchemaError(
            f"Dependency cycle detected involving tasks: {', '.join(cyclic)}"
        )


def validate_swarm_plan_against_state(
    plan: SwarmPlanBlock,
    existing_tasks: list[dict[str, Any]],
    *,
    cycle_no: int,
    max_total_tasks: int,
) -> None:
    """Validate `plan` against `existing_tasks` via overlay, action checks, caps, and Kahn DAG sort."""
    if cycle_no < 0:
        raise SwarmSchemaError(f"cycle_no must be >= 0, got {cycle_no}")
    if max_total_tasks < 1:
        raise SwarmSchemaError(f"max_total_tasks must be >= 1, got {max_total_tasks}")

    virtual_tasks: dict[str, dict[str, Any]] = {}
    for row in existing_tasks:
        snap = _snapshot_existing_task(row)
        tkey = snap["task_key"]
        if tkey in virtual_tasks:
            raise SwarmSchemaError(f"Duplicate existing task_key: {tkey!r}")
        virtual_tasks[tkey] = snap

    # 1. Virtually overlay task_updates onto QUEUED | REDO | UNFINISHED targets.
    _apply_virtual_task_updates(virtual_tasks, plan.task_updates)

    # 2. Enforce Cycle 0 PLAN, active-task PLAN/FINISH, and no-op CONTINUE invariants.
    _validate_plan_action_state(plan, virtual_tasks, cycle_no=cycle_no)

    # 3. Check duplicate task_key and max_total_tasks cap.
    for new_task in plan.tasks:
        if new_task.key in virtual_tasks:
            raise SwarmSchemaError(
                f"Duplicate task_key '{new_task.key}' already exists or appears twice in plan"
            )
        virtual_tasks[new_task.key] = {
            "task_key": new_task.key,
            "status": "QUEUED",
            "depends_on": list(new_task.depends_on),
        }

    if len(virtual_tasks) > max_total_tasks:
        raise SwarmSchemaError(
            f"Total tasks ({len(virtual_tasks)}) exceeds max_total_tasks ({max_total_tasks})"
        )

    # 4. Run Kahn topological sort over non-INVALID / non-CANCELLED tasks.
    _validate_kahn_dag(virtual_tasks)
