"""Tests for the loader of a run's detail: tasks, parameters, errors, history.

And for the details the app keeps to show again.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest
from databricks.sdk.service.jobs import BaseRun, Run, RunOutput

from bricktop.services.databricks import to_run_row
from bricktop.services.run_detail import (
    HISTORY_RUNS,
    MAX_TRACE_CHARS,
    KeptDetails,
    RunDetail,
    load_run_detail,
)
from tests.helpers import CLEAR, run_row

FAILED = {"life_cycle_state": "TERMINATED", "result_state": "FAILED"}
OF_JOB = {"run_type": "JOB_RUN", "job_id": 42}


def _load(
    run: dict[str, Any] | None, outputs: dict[int, Any] | None = None, history: Any = ()
) -> tuple[RunDetail | None, list[int], list[tuple[int, int]]]:
    """The detail of run, the task runs whose output was asked for, the history calls.

    An exception among outputs, or as history, is raised by that call.
    """
    output_calls: list[int] = []
    history_calls: list[tuple[int, int]] = []

    def get_output(task_run_id: int) -> RunOutput:
        output_calls.append(task_run_id)
        answer = (outputs or {}).get(task_run_id, {})
        if isinstance(answer, Exception):
            raise answer
        return RunOutput.from_dict(answer)

    def list_job_runs(job_id: int, limit: int) -> list[BaseRun]:
        history_calls.append((job_id, limit))
        if isinstance(history, Exception):
            raise history
        return [BaseRun.from_dict(item) for item in history]

    detail = load_run_detail(
        7, lambda _: Run.from_dict(run) if run else None, get_output, list_job_runs
    )
    return detail, output_calls, history_calls


def _detail(*args: Any, **kwargs: Any) -> RunDetail:
    detail = _load(*args, **kwargs)[0]
    assert detail is not None
    return detail


@pytest.mark.parametrize(
    ("work", "kind", "code", "parameters"),
    [
        (
            {
                "notebook_task": {
                    "notebook_path": "/Workspace/Shared/etl/load",
                    "base_parameters": {"day": "mon", "mode": "full"},
                }
            },
            "notebook",
            "/Workspace/Shared/etl/load",
            "day=mon mode=full",
        ),
        (
            {
                "spark_python_task": {
                    "python_file": "/Workspace/Shared/etl/load.py",
                    "parameters": ["--day", "mon"],
                }
            },
            "python",
            "/Workspace/Shared/etl/load.py",
            "--day mon",
        ),
        (
            {
                "python_wheel_task": {
                    "package_name": "etl",
                    "entry_point": "load",
                    "parameters": ["fast"],
                    "named_parameters": {"day": "mon"},
                }
            },
            "wheel",
            "etl:load",
            "fast day=mon",
        ),
        # A dict goes by its keys, whatever order it came in; a list stays.
        (
            {
                "python_wheel_task": {
                    "package_name": "etl",
                    "entry_point": "load",
                    "parameters": ["z", "a"],
                    "named_parameters": {"mode": "full", "day": "mon"},
                }
            },
            "wheel",
            "etl:load",
            "z a day=mon mode=full",
        ),
        (
            {
                "sql_task": {
                    "file": {"path": "/Workspace/Shared/etl/marts.sql"},
                    "parameters": {"day": "mon"},
                }
            },
            "sql",
            "/Workspace/Shared/etl/marts.sql",
            "day=mon",
        ),
        ({"sql_task": {"query": {"query_id": "q1"}}}, "sql", "query q1", ""),
        ({"sql_task": {"dashboard": {"dashboard_id": "d"}}}, "sql", "dashboard d", ""),
        ({"sql_task": {"alert": {"alert_id": "a1"}}}, "sql", "alert a1", ""),
        (
            {"dbt_task": {"commands": ["dbt deps", "dbt run"]}},
            "dbt",
            "dbt deps; dbt run",
            "",
        ),
        (
            {
                "spark_jar_task": {
                    "main_class_name": "org.example.Load",
                    "parameters": ["mon", "full"],
                }
            },
            "jar",
            "org.example.Load",
            "mon full",
        ),
        # Its parameters are all there is to say what it runs.
        (
            {"spark_submit_task": {"parameters": ["--class", "org.example.Load"]}},
            "spark-submit",
            "--class org.example.Load",
            "--class org.example.Load",
        ),
        ({"pipeline_task": {"pipeline_id": "p1"}}, "pipeline", "p1", ""),
        (
            {"run_job_task": {"job_id": 42, "job_parameters": {"day": "mon"}}},
            "job",
            "42",
            "day=mon",
        ),
        (
            {"condition_task": {"left": "{{day}}", "op": "EQUAL_TO", "right": "mon"}},
            "condition",
            "{{day}} EQUAL_TO mon",
            "",
        ),
        (
            {"for_each_task": {"inputs": "[1, 2]", "task": {"task_key": "inner"}}},
            "for each",
            "[1, 2]",
            "",
        ),
        # A task object the loader does not know.
        ({"dashboard_task": {"dashboard_id": "d1"}}, "", "", ""),
        # Without what a terminal would obey.
        (
            {
                "task_key": f"t{CLEAR}",
                "notebook_task": {
                    "notebook_path": f"/Workspace/{CLEAR}Shared/etl/load",
                    "base_parameters": {"day": f"mon{CLEAR}"},
                },
            },
            "notebook",
            "/Workspace/Shared/etl/load",
            "day=mon",
        ),
    ],
)
def test_task_says_what_it_runs_and_with_which_parameters(work, kind, code, parameters):
    (task,) = _detail({"tasks": [{"task_key": "t", **work}]}).tasks

    assert task.task_key == "t"
    assert (task.kind, task.code, task.parameters) == (kind, code, parameters)


def test_tasks_keep_their_order_and_only_the_failed_one_gets_its_output():
    run = {
        "run_id": 7,
        "tasks": [
            {
                "task_key": "extract",
                "run_id": 71,
                "start_time": 1_000,
                "end_time": 61_000,
                "state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"},
                "status": {"termination_details": {"code": "SUCCESS"}},
            },
            {
                "task_key": "load",
                "run_id": 72,
                "state": {**FAILED, "state_message": "Workload failed"},
                "status": {"termination_details": {"code": "RUN_EXECUTION_ERROR"}},
            },
            {
                "task_key": "publish",
                "run_id": 73,
                "start_time": 0,
                "state": {"life_cycle_state": "BLOCKED", "state_message": "Upstream"},
            },
        ],
    }
    # Coloured as a notebook traceback is, under a window title and with a CR:
    # only the text and its line breaks are kept.
    output = {
        "error": "\x1b[31mValueError: no rows\x1b[0m",
        "error_trace": "\x1b]0;t\x07\x1b[0;31mTraceback\x1b[0m\r\n\x1bcValueError",
    }

    detail, output_calls, _ = _load(run, {72: output})

    assert detail is not None and detail.run == to_run_row(Run.from_dict(run))
    assert [
        (t.task_key, t.run_id, t.shown_state, t.is_failed, t.reason)
        for t in detail.tasks
    ] == [
        ("extract", 71, "SUCCESS", False, ""),
        ("load", 72, "FAILED", True, "RUN_EXECUTION_ERROR"),
        ("publish", 73, "BLOCKED", False, "Upstream"),
    ]
    # The parent run has no output of its own: only the task's run id will do.
    assert output_calls == [72]
    assert [(t.error, t.trace) for t in detail.tasks] == [
        ("", ""),
        ("ValueError: no rows", "Traceback\nValueError"),
        ("", ""),
    ]
    # The API reports a time it does not have as 0.
    assert [t.duration_seconds for t in detail.tasks] == [60, None, None]
    assert not detail.tasks_cut


def test_output_is_read_for_three_failed_tasks_and_one_that_raises_costs_only_its_own(
    caplog,
):
    # Each failed task says why in another place.
    whys = [
        {"state": FAILED, "status": {"termination_details": {"message": "No rows"}}},
        {"state": {**FAILED, "state_message": "Timed  out\nafter 1h"}},
        {"state": {"life_cycle_state": "INTERNAL_ERROR"}},
        {"state": FAILED},
        {"state": FAILED},
    ]
    tasks = [{"task_key": "t", "run_id": 70 + n, **why} for n, why in enumerate(whys)]
    outputs = {70: RuntimeError("boom"), 71: {"error": "one"}, 72: {"error": "two"}}

    with caplog.at_level(logging.DEBUG, logger="bricktop.services.run_detail"):
        detail, output_calls, _ = _load({"tasks": tasks}, outputs)

    assert output_calls == [70, 71, 72]
    assert detail is not None
    assert [t.error for t in detail.tasks] == ["", "one", "two", "", ""]
    assert [t.reason for t in detail.tasks[:3]] == ["No rows", "Timed out after 1h", ""]
    assert [r.levelno for r in caplog.records] == [logging.DEBUG]


@pytest.mark.parametrize(
    ("run", "history", "asked", "listed"),
    [
        (OF_JOB, [9, 8, 7], True, [9, 8, 7]),
        # A one-time run belongs to no job that has other runs.
        ({**OF_JOB, "run_type": "SUBMIT_RUN"}, [9], False, []),
        ({"run_type": "JOB_RUN"}, [9], False, []),
        (OF_JOB, OSError("boom"), True, []),
    ],
)
def test_history_is_asked_only_for_a_run_of_a_job(run, history, asked, listed):
    if isinstance(history, list):
        history = [{"run_id": run_id, "job_id": 42} for run_id in history]

    detail, _, history_calls = _load(run, history=history)

    assert history_calls == ([(42, HISTORY_RUNS)] if asked else [])
    assert detail is not None and [r.run_id for r in detail.history] == listed


def test_run_parameters_are_those_of_the_job_and_then_the_overrides():
    run = {
        "job_parameters": [
            {"name": "day", "default": "mon", "value": "tue"},
            # Without what a terminal would obey.
            {"name": "mode", "default": f"full{CLEAR}"},
        ],
        "overriding_parameters": {
            # A dict goes by its keys, whatever order it came in.
            "notebook_params": {"limit": "5", "after": "mon"},
            "python_params": ["--fast", "now"],
        },
    }

    assert _detail(run).parameters == [
        ("day", "tue"),
        ("mode", "full"),
        ("after", "mon"),
        ("limit", "5"),
        ("python_params", "--fast now"),
    ]


def test_trace_over_the_cap_keeps_its_end_under_a_line_that_says_so():
    at_cap = "e" * MAX_TRACE_CHARS
    tasks = [{"task_key": "t", "run_id": n, "state": FAILED} for n in (71, 72)]
    # The cap counts what is shown, so a colour code does not put a trace over it.
    coloured = {"error_trace": "\x1b[0m" + at_cap}
    outputs = {71: coloured, 72: {"error_trace": "s" + at_cap}}

    whole, cut = (t.trace for t in _detail({"tasks": tasks}, outputs).tasks)

    assert whole == at_cap
    said, _, kept = cut.partition("\n")
    assert said and kept == at_cap


def test_run_that_does_not_exist_gives_none_and_asks_nothing_else():
    assert _load(None) == (None, [], [])


def test_page_token_left_on_the_run_says_its_tasks_were_cut():
    assert _detail({"tasks": [], "next_page_token": "more"}).tasks_cut


def test_kept_details_are_the_latest_twenty_of_runs_that_had_ended():
    def ended(run_id: int) -> RunDetail:
        return RunDetail(run_row(run_id, "TERMINATED", "SUCCESS"), [], [], [])

    kept = KeptDetails()
    for run_id in range(20):
        kept.keep(run_id, ended(run_id))
    # Read, run 0 stays the oldest; kept again, run 1 is the latest.
    assert kept.get(0) is not None
    kept.keep(1, ended(1))
    kept.keep(20, ended(20))
    kept.keep(21, ended(21))
    # A run that is active again, after a repair, is no longer kept.
    kept.keep(3, RunDetail(run_row(3), [], [], []))
    held = [run_id for run_id in range(22) if kept.get(run_id) is not None]
    assert held == [1, *range(4, 22)]
