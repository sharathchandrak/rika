"""Tests for Swarm schemas, allowed_paths prefix safety, and Kahn DAG validation."""

from __future__ import annotations

import json

import pytest

from rika.swarm_schemas import (
    WINDOWS_RESERVED_NAMES,
    SwarmPlanBlock,
    SwarmSchemaError,
    SwarmVerdictBlock,
    extract_swarm_plan,
    extract_swarm_verdict,
    path_within_allowed_prefixes,
    paths_conflict,
    validate_allowed_paths,
    validate_swarm_plan_against_state,
)


def test_allowed_paths_validation_windows_names_and_disjoint_boundaries() -> None:
    assert {"CON", "PRN", "AUX", "NUL", "COM1", "COM9", "LPT1", "LPT9"}.issubset(
        WINDOWS_RESERVED_NAMES
    )
    assert len(WINDOWS_RESERVED_NAMES) == 22

    bad_cases: list[list[str]] = [
        [],
        [""],
        ["."],
        ["./"],
        ["./src"],
        ["src/."],
        ["src//api"],
        ["src/*.py"],
        ["src/?"],
        ["src/[a]"],
        ["../etc"],
        ["src/../etc"],
        ["/abs/path"],
        ["src\\api"],
        ["C:/foo"],
        ["a\x00b"],
        ["src/api "],
        [" src/api"],
        [".git/config"],
        [".rika/BRIEF.md"],
        ["src/.git/hooks"],
        ["src/.RIKA/notes.md"],
        ["CON"],
        ["PRN"],
        ["AUX"],
        ["NUL"],
        ["src/com1.txt"],
        ["src/lpt9.py"],
        ["src/nul.tar.gz"],
        ["*", "src/"],
        ["src/", "*"],
        ["*", "*"],
        ["src/api", "src/API"],
    ]
    for bad in bad_cases:
        with pytest.raises(SwarmSchemaError, match=r".+"):
            validate_allowed_paths(bad)

    assert validate_allowed_paths(["*"]) == ["*"]
    assert validate_allowed_paths(["src/api/", "tests/test_api.py"]) == [
        "src/api",
        "tests/test_api.py",
    ]
    assert validate_allowed_paths(["src/console.py", "src/com10.py"]) == [
        "src/console.py",
        "src/com10.py",
    ]

    assert paths_conflict(["src/api"], ["src/api_v2"]) is False
    assert paths_conflict(["src/API"], ["src/api/routes.py"]) is True
    assert paths_conflict(["src/api/routes.py"], ["src/API"]) is True
    assert paths_conflict(["*"], ["tests"]) is True
    assert paths_conflict(["tests"], ["*"]) is True
    assert paths_conflict(["src/a.py"], ["src/b.py"]) is False

    assert path_within_allowed_prefixes("src/api_v2/app.py", ["src/api"]) is False
    assert path_within_allowed_prefixes("src/API/app.py", ["src/api"]) is True
    assert path_within_allowed_prefixes("src/api", ["src/api"]) is True
    assert path_within_allowed_prefixes("tests/test_api.py.bak", ["tests/test_api.py"]) is False
    assert path_within_allowed_prefixes(".git/config", ["*"]) is False
    assert path_within_allowed_prefixes(".rika/BRIEF.md", ["*"]) is False
    assert path_within_allowed_prefixes("../escape.py", ["*"]) is False
    assert path_within_allowed_prefixes("src/app.py", ["*"]) is True
    assert path_within_allowed_prefixes("src/app/[id]/page.tsx", ["src/app"]) is True


def _task_row(
    task_key: str,
    status: str = "QUEUED",
    depends_on: list[str] | None = None,
    allowed_paths: list[str] | None = None,
) -> dict[str, object]:
    return {
        "task_key": task_key,
        "status": status,
        "depends_on": depends_on or [],
        "allowed_paths": allowed_paths or ["src/"],
    }


def test_extract_swarm_plan_and_kahn_dag_validation() -> None:
    md = (
        "> ```rika-swarm-plan\n"
        '> {"action": "FINISH", "summary": "ignored blockquote"}\n'
        "> ```\n\n"
        "````markdown\n"
        "```rika-swarm-plan\n"
        '{"action": "FINISH", "summary": "ignored nested"}\n'
        "```\n"
        "````\n\n"
        "```rika-swarm-plan\n"
        "{\n"
        '  "action": "PLAN",\n'
        '  "summary": "Initial split",\n'
        '  "tasks": [\n'
        "    {\n"
        '      "key": "t1",\n'
        '      "title": "Build core",\n'
        '      "allowed_paths": ["src/core/"]\n'
        "    },\n"
        "    {\n"
        '      "task_key": "t2",\n'
        '      "title": "Add tests",\n'
        '      "allowed_paths": ["tests/"],\n'
        '      "depends_on": ["t1"],\n'
        '      "preferred_agent": "codex",\n'
        '      "priority": 50\n'
        "    }\n"
        "  ]\n"
        "}\n"
        "```\n"
    )
    plan = extract_swarm_plan(md)
    assert isinstance(plan, SwarmPlanBlock)
    assert plan.action == "PLAN"
    assert [t.key for t in plan.tasks] == ["t1", "t2"]
    assert plan.tasks[0].allowed_paths == ["src/core"]
    assert plan.tasks[1].depends_on == ["t1"]
    assert plan.tasks[1].priority == 50

    validate_swarm_plan_against_state(plan, [], cycle_no=0, max_total_tasks=24)

    for bad_md in (
        "No fenced block here",
        "```rika-swarm-plan\n{\"action\": \"PLAN\"\n",
        "```rika-swarm-plan\n{bad json}\n```",
        "```rika-swarm-plan\n[]\n```",
        '```rika-swarm-plan\n{"action": "PLAN", "extra": 1}\n```',
        '```rika-swarm-plan\n{"action": "PLAN", "tasks": [{"key": "t1", "title": "Bad", "allowed_paths": ["../evil"]}]}\n```',
    ):
        with pytest.raises(SwarmSchemaError):
            extract_swarm_plan(bad_md)

    # Empty Cycle 0 PLAN rejected
    empty_plan = SwarmPlanBlock(action="PLAN", summary="empty", tasks=[])
    with pytest.raises(SwarmSchemaError):
        validate_swarm_plan_against_state(empty_plan, [], cycle_no=0, max_total_tasks=24)

    # PLAN rejected when active tasks exist at cycle_no > 0
    non_empty_plan = SwarmPlanBlock(
        action="PLAN",
        tasks=[
            {
                "key": "t3",
                "title": "T3",
                "allowed_paths": ["src/c"],
            }
        ],
    )
    with pytest.raises(SwarmSchemaError):
        validate_swarm_plan_against_state(
            non_empty_plan,
            [_task_row("t1", "QUEUED")],
            cycle_no=1,
            max_total_tasks=24,
        )

    # Virtual overlay: REDO/UNFINISHED with status=None rejected; explicit status accepted
    for bad_target_status in ("REDO", "UNFINISHED"):
        upd_no_status = SwarmPlanBlock.model_validate(
            {
                "action": "CONTINUE",
                "task_updates": [{"task_key": "t1", "notes": "keep going"}],
            }
        )
        with pytest.raises(SwarmSchemaError):
            validate_swarm_plan_against_state(
                upd_no_status,
                [_task_row("t1", bad_target_status)],
                cycle_no=1,
                max_total_tasks=24,
            )

    # QUEUED with status=None stays QUEUED and keeps CONTINUE alive
    upd_queued_keep = SwarmPlanBlock.model_validate(
        {
            "action": "CONTINUE",
            "task_updates": [{"key": "t1", "title": "Refined title"}],
        }
    )
    validate_swarm_plan_against_state(
        upd_queued_keep,
        [_task_row("t1", "QUEUED")],
        cycle_no=1,
        max_total_tasks=24,
    )

    # Virtual overlay BEFORE FINISH allows finishing when UNFINISHED/REDO transitions to CANCELLED/INVALID
    finish_with_cancel = SwarmPlanBlock.model_validate(
        {
            "action": "FINISH",
            "task_updates": [
                {"task_key": "t2", "status": "CANCELLED", "notes": "obsolete"},
                {"task_key": "t3", "status": "INVALID", "notes": "bad spec"},
            ],
        }
    )
    validate_swarm_plan_against_state(
        finish_with_cancel,
        [
            _task_row("t1", "FINISHED"),
            _task_row("t2", "UNFINISHED"),
            _task_row("t3", "REDO"),
        ],
        cycle_no=2,
        max_total_tasks=24,
    )

    # FINISH rejected when any QUEUED | RUNNING | VERIFYING | REDO | UNFINISHED remain
    for blocking_status in ("QUEUED", "RUNNING", "VERIFYING", "REDO", "UNFINISHED"):
        with pytest.raises(SwarmSchemaError):
            validate_swarm_plan_against_state(
                SwarmPlanBlock(action="FINISH", summary="done"),
                [_task_row("t1", "FINISHED"), _task_row("t2", blocking_status)],
                cycle_no=1,
                max_total_tasks=24,
            )

    # No-op CONTINUE rejected when tasks=[] leaves 0 QUEUED | RUNNING | VERIFYING | REDO
    with pytest.raises(SwarmSchemaError):
        validate_swarm_plan_against_state(
            SwarmPlanBlock(action="CONTINUE", tasks=[]),
            [_task_row("t1", "FINISHED"), _task_row("t2", "UNFINISHED")],
            cycle_no=1,
            max_total_tasks=24,
        )

    # task_updates targeting immutable statuses or duplicate keys rejected
    for immutable_status in ("RUNNING", "VERIFYING", "FINISHED", "CANCELLED", "INVALID"):
        bad_upd = SwarmPlanBlock.model_validate(
            {
                "action": "CONTINUE",
                "tasks": [{"key": "t_new", "title": "New", "allowed_paths": ["src/new"]}],
                "task_updates": [{"task_key": "t1", "status": "CANCELLED"}],
            }
        )
        with pytest.raises(SwarmSchemaError):
            validate_swarm_plan_against_state(
                bad_upd,
                [_task_row("t1", immutable_status)],
                cycle_no=1,
                max_total_tasks=24,
            )

    dup_upd = SwarmPlanBlock.model_validate(
        {
            "action": "CONTINUE",
            "task_updates": [
                {"task_key": "t1", "status": "QUEUED"},
                {"key": "t1", "status": "CANCELLED"},
            ],
        }
    )
    with pytest.raises(SwarmSchemaError):
        validate_swarm_plan_against_state(
            dup_upd,
            [_task_row("t1", "REDO")],
            cycle_no=1,
            max_total_tasks=24,
        )

    # Duplicate task_key (existing vs new, and new vs new)
    dup_existing = SwarmPlanBlock.model_validate(
        {
            "action": "CONTINUE",
            "tasks": [{"key": "t1", "title": "Dup", "allowed_paths": ["src/a"]}],
        }
    )
    with pytest.raises(SwarmSchemaError):
        validate_swarm_plan_against_state(
            dup_existing,
            [_task_row("t1", "FINISHED")],
            cycle_no=1,
            max_total_tasks=24,
        )

    dup_new = SwarmPlanBlock.model_validate(
        {
            "action": "PLAN",
            "tasks": [
                {"key": "t1", "title": "One", "allowed_paths": ["src/a"]},
                {"key": "t1", "title": "Two", "allowed_paths": ["src/b"]},
            ],
        }
    )
    with pytest.raises(SwarmSchemaError):
        validate_swarm_plan_against_state(dup_new, [], cycle_no=0, max_total_tasks=24)

    # max_total_tasks overflow
    with pytest.raises(SwarmSchemaError):
        validate_swarm_plan_against_state(plan, [], cycle_no=0, max_total_tasks=1)

    # Kahn DAG checks: cycle, dangling dep, dep onto INVALID/CANCELLED
    cycle_plan = SwarmPlanBlock.model_validate(
        {
            "action": "PLAN",
            "tasks": [
                {"key": "t1", "title": "A", "allowed_paths": ["src/a"], "depends_on": ["t2"]},
                {"key": "t2", "title": "B", "allowed_paths": ["src/b"], "depends_on": ["t1"]},
            ],
        }
    )
    with pytest.raises(SwarmSchemaError, match="(?i)cycle"):
        validate_swarm_plan_against_state(cycle_plan, [], cycle_no=0, max_total_tasks=24)

    missing_dep_plan = SwarmPlanBlock.model_validate(
        {
            "action": "PLAN",
            "tasks": [
                {"key": "t1", "title": "A", "allowed_paths": ["src/a"], "depends_on": ["missing"]},
            ],
        }
    )
    with pytest.raises(SwarmSchemaError):
        validate_swarm_plan_against_state(missing_dep_plan, [], cycle_no=0, max_total_tasks=24)

    for dead_dep_status in ("INVALID", "CANCELLED"):
        dead_dep_plan = SwarmPlanBlock.model_validate(
            {
                "action": "CONTINUE",
                "tasks": [
                    {"key": "t2", "title": "B", "allowed_paths": ["src/b"], "depends_on": ["t1"]},
                ],
            }
        )
        with pytest.raises(SwarmSchemaError):
            validate_swarm_plan_against_state(
                dead_dep_plan,
                [_task_row("t1", dead_dep_status)],
                cycle_no=1,
                max_total_tasks=24,
            )

    # Self-dependency and 3-node cycle rejected
    for cyclic_tasks in (
        [{"key": "t1", "title": "Self", "allowed_paths": ["src/a"], "depends_on": ["t1"]}],
        [
            {"key": "t1", "title": "A", "allowed_paths": ["src/a"], "depends_on": ["t3"]},
            {"key": "t2", "title": "B", "allowed_paths": ["src/b"], "depends_on": ["t1"]},
            {"key": "t3", "title": "C", "allowed_paths": ["src/c"], "depends_on": ["t2"]},
        ],
    ):
        with pytest.raises(SwarmSchemaError, match="(?i)cycle"):
            validate_swarm_plan_against_state(
                SwarmPlanBlock.model_validate({"action": "PLAN", "tasks": cyclic_tasks}),
                [],
                cycle_no=0,
                max_total_tasks=24,
            )

    # Virtual overlay turning dependency CANCELLED breaks dependent QUEUED task unless updated
    with pytest.raises(SwarmSchemaError):
        validate_swarm_plan_against_state(
            SwarmPlanBlock.model_validate(
                {
                    "action": "CONTINUE",
                    "task_updates": [{"task_key": "t1", "status": "CANCELLED"}],
                }
            ),
            [_task_row("t1", "REDO"), _task_row("t2", "QUEUED", depends_on=["t1"])],
            cycle_no=1,
            max_total_tasks=24,
        )

    # Updating both dependency status and dependent's depends_on passes cleanly
    validate_swarm_plan_against_state(
        SwarmPlanBlock.model_validate(
            {
                "action": "CONTINUE",
                "task_updates": [
                    {"task_key": "t1", "status": "CANCELLED"},
                    {"task_key": "t2", "depends_on": []},
                ],
            }
        ),
        [_task_row("t1", "REDO"), _task_row("t2", "QUEUED", depends_on=["t1"])],
        cycle_no=1,
        max_total_tasks=24,
    )

    # CONTINUE reviving UNFINISHED -> QUEUED with tasks=[] is not a no-op
    validate_swarm_plan_against_state(
        SwarmPlanBlock.model_validate(
            {
                "action": "CONTINUE",
                "task_updates": [{"task_key": "t1", "status": "QUEUED"}],
            }
        ),
        [_task_row("t1", "UNFINISHED")],
        cycle_no=1,
        max_total_tasks=24,
    )

    # CONTINUE cancelling last QUEUED task with tasks=[] becomes a no-op -> rejected
    with pytest.raises(SwarmSchemaError):
        validate_swarm_plan_against_state(
            SwarmPlanBlock.model_validate(
                {
                    "action": "CONTINUE",
                    "task_updates": [{"task_key": "t1", "status": "CANCELLED"}],
                }
            ),
            [_task_row("t1", "QUEUED")],
            cycle_no=1,
            max_total_tasks=24,
        )

    # Reject bool priority, empty depends_on items, and invalid task_update statuses
    for bad_plan_dict in (
        {
            "action": "PLAN",
            "tasks": [{"key": "t1", "title": "T1", "allowed_paths": ["src/"], "priority": True}],
        },
        {
            "action": "PLAN",
            "tasks": [{"key": "t1", "title": "T1", "allowed_paths": ["src/"], "depends_on": [""]}],
        },
        {
            "action": "CONTINUE",
            "task_updates": [{"task_key": "t1", "status": "FINISHED"}],
        },
    ):
        with pytest.raises(SwarmSchemaError):
            extract_swarm_plan(
                "```rika-swarm-plan\n" + json.dumps(bad_plan_dict) + "\n```"
            )


def test_extract_swarm_verdict_validation() -> None:
    md = (
        "> ```rika-verdict\n"
        '> {"verdict": "INVALID", "summary": "ignored"}\n'
        "> ```\n\n"
        "```rika-verdict\n"
        '{"verdict": "REDO", "summary": "Missing 404 handler", "fix_instructions": "Return 404 JSON"}\n'
        "```\n"
    )
    verdict = extract_swarm_verdict(md)
    assert isinstance(verdict, SwarmVerdictBlock)
    assert verdict.verdict == "REDO"
    assert verdict.summary == "Missing 404 handler"
    assert verdict.fix_instructions == "Return 404 JSON"

    for allowed in ("FINISHED", "REDO", "INVALID", "UNFINISHED"):
        parsed = extract_swarm_verdict(
            f'```rika-verdict\n{{"verdict": "{allowed}", "summary": "Checked"}}\n```'
        )
        assert parsed.verdict == allowed

    for bad_md in (
        '```rika-verdict\n{"verdict": "UNKNOWN", "summary": "Bad"}\n```',
        '```rika-verdict\n{"verdict": "FINISHED", "summary": "   "}\n```',
        '```rika-verdict\n{"verdict": "FINISHED", "summary": "Ok", "extra": true}\n```',
        "No verdict block",
    ):
        with pytest.raises(SwarmSchemaError):
            extract_swarm_verdict(bad_md)


def test_backtick_rejected_and_bracketed_routes_allowed_and_task_key_pattern() -> None:
    from pydantic import ValidationError
    from rika.swarm_schemas import (
        SwarmPlanTask,
        SwarmSchemaError,
        SwarmTaskUpdate,
        _normalize_single_rel_path,
        validate_allowed_paths,
    )

    assert _normalize_single_rel_path("src/app/`id`/page.tsx") is None
    with pytest.raises(SwarmSchemaError):
        validate_allowed_paths(["src/`bad`"])
    with pytest.raises(SwarmSchemaError, match="Glob"):
        validate_allowed_paths(["src/app/[id]/page.tsx"])
    assert _normalize_single_rel_path("src/app/[id]/page.tsx") == "src/app/[id]/page.tsx"

    with pytest.raises(ValidationError):
        SwarmPlanTask(key="bad key with space", title="T", allowed_paths=["src"])
    with pytest.raises(ValidationError):
        SwarmTaskUpdate(task_key="bad/slash", status="QUEUED")
    with pytest.raises(ValidationError):
        SwarmPlanTask(key="-leading-dash", title="T", allowed_paths=["src"])
    with pytest.raises(ValidationError):
        SwarmPlanTask(key="a" * 81, title="T", allowed_paths=["src"])
    ok = SwarmPlanTask(key="task_1.v2:core-a", title="T", allowed_paths=["src"])
    assert ok.key == "task_1.v2:core-a"

