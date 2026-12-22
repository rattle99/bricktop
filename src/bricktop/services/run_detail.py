"""What one run did: its tasks, its parameters, its errors and its job's history.

load_run_detail is the only code that decides what a detail holds. A client
hands it three calls that return the SDK's own objects, so the SDK and the CLI
transport give the same answer. Imports nothing from the widgets or Textual.
"""

from __future__ import annotations

import dataclasses
import itertools
import logging
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Any

from databricks.sdk.service.jobs import (
    BaseRun,
    Run,
    RunOutput,
    RunTask,
    RunType,
    SqlTask,
)

from bricktop.services.databricks import (
    FAILED_RESULT_STATES,
    WAITING_LIFECYCLE_STATES,
    RunRow,
    to_run_row,
)

log = logging.getLogger(__name__)

# Each output is a request of its own, made while the user waits.
MAX_FAILED_OUTPUTS = 3

# A trace can be megabytes long, and the error is named at its end.
MAX_TRACE_CHARS = 20_000

HISTORY_RUNS = 10


@dataclass(frozen=True)
class TaskRow:
    """One task of a run.

    run_id is the run of the task itself, which its output is read by. kind
    and code say what the task runs and parameters holds its own, on one line.
    reason is set for a task that failed or waits. error and trace are set
    once the output of a failed task was read.
    """

    task_key: str
    run_id: int
    lifecycle_state: str
    result_state: str
    start_time_ms: int | None
    end_time_ms: int | None
    reason: str
    kind: str
    code: str
    parameters: str
    error: str = ""
    trace: str = ""

    @property
    def shown_state(self) -> str:
        """The result once the task has ended with one, else the lifecycle state."""
        ended = self.lifecycle_state in {"TERMINATED", "INTERNAL_ERROR"}
        if ended and self.result_state:
            return self.result_state
        return self.lifecycle_state

    @property
    def is_failed(self) -> bool:
        return (
            self.result_state in FAILED_RESULT_STATES
            or self.lifecycle_state == "INTERNAL_ERROR"
        )

    @property
    def duration_seconds(self) -> int | None:
        # End minus start: on a run of several tasks the API reports the setup,
        # execution and cleanup durations of a task as 0.
        if self.start_time_ms is None:
            return None
        end = self.end_time_ms or int(time.time() * 1000)
        return max(0, (end - self.start_time_ms) // 1000)


@dataclass(frozen=True)
class RunDetail:
    """A run with its tasks, in the order the run lists them.

    parameters are those of the run as a whole, as pairs of name and value.
    history holds the latest runs of the same job, newest first, and is empty
    when there is none. tasks_cut says that the run has more tasks than tasks
    holds.
    """

    run: RunRow
    tasks: list[TaskRow]
    parameters: list[tuple[str, str]]
    history: list[RunRow]
    tasks_cut: bool = False


def _text(*candidates: object) -> str:
    """The first candidate that has text in it, on one line, single-spaced."""
    for candidate in candidates:
        line = " ".join(str(candidate or "").split())
        if line:
            return line
    return ""


def _enum(value: Enum | None) -> str:
    # The SDK parses a value its enum does not know to None.
    return value.value if isinstance(value, Enum) else ""


def _sql_code(task: SqlTask) -> str:
    """The file a SQL task runs, else its query, dashboard or alert by id."""
    if task.file is not None:
        return task.file.path
    for name in ("query", "dashboard", "alert"):
        target = getattr(task, name)
        if target is not None:
            return f"{name} {getattr(target, name + '_id')}"
    return ""


# Each task object the detail knows: its field on a RunTask, the kind it is
# shown as and what it runs.
_TASK_KINDS: tuple[tuple[str, str, Callable[[Any], object]], ...] = (
    ("notebook_task", "notebook", lambda t: t.notebook_path),
    ("spark_python_task", "python", lambda t: t.python_file),
    ("python_wheel_task", "wheel", lambda t: f"{t.package_name}:{t.entry_point}"),
    ("sql_task", "sql", _sql_code),
    ("dbt_task", "dbt", lambda t: "; ".join(t.commands or [])),
    ("spark_jar_task", "jar", lambda t: t.main_class_name),
    ("spark_submit_task", "spark-submit", lambda t: " ".join(t.parameters or [])),
    ("pipeline_task", "pipeline", lambda t: t.pipeline_id),
    ("run_job_task", "job", lambda t: t.job_id),
    ("condition_task", "condition", lambda t: f"{t.left} {_enum(t.op)} {t.right}"),
    ("for_each_task", "for each", lambda t: t.inputs),
)

# The fields of a task object that hold the parameters of the task.
_PARAMETER_FIELDS = (
    "base_parameters",
    "parameters",
    "named_parameters",
    "job_parameters",
)


def _by_key(pairs: dict) -> list[tuple]:
    # The CLI prints a JSON object with its keys sorted and the SDK keeps the
    # order of the API, so only a sorted dict reads the same on both.
    return sorted(pairs.items())


def _items(value: object) -> list[str]:
    """A dict as k=v items by key and a list as its items; anything else has none."""
    if isinstance(value, dict):
        return [f"{k}={v}" for k, v in _by_key(value)]
    if isinstance(value, list):
        return [str(item) for item in value]
    return []


def _what_it_runs(task: RunTask) -> tuple[str, str, str]:
    """The kind of a task, what it runs and its parameters on one line."""
    for field, kind, code in _TASK_KINDS:
        work = getattr(task, field)
        if work is not None:
            items = [
                item
                for name in _PARAMETER_FIELDS
                for item in _items(getattr(work, name, None))
            ]
            return kind, _text(code(work)), _text(" ".join(items))
    return "", "", ""


def _task_row(task: RunTask) -> TaskRow:
    state = task.state
    kind, code, parameters = _what_it_runs(task)
    row = TaskRow(
        task_key=task.task_key or "",
        run_id=int(task.run_id or 0),
        lifecycle_state=_enum(state.life_cycle_state) if state else "",
        result_state=_enum(state.result_state) if state else "",
        # The API reports a time it does not have as 0.
        start_time_ms=task.start_time or None,
        end_time_ms=task.end_time or None,
        reason="",
        kind=kind,
        code=code,
        parameters=parameters,
    )
    if not (row.is_failed or row.lifecycle_state in WAITING_LIFECYCLE_STATES):
        return row
    ended = task.status.termination_details if task.status else None
    why = _text(
        _enum(ended.code) if ended else "",
        ended.message if ended else "",
        state.state_message if state else "",
    )
    return dataclasses.replace(row, reason=why)


def _plain(value: object) -> str:
    if isinstance(value, list):
        return " ".join(str(item) for item in value)
    return str(value)


def _run_parameters(run: Run) -> list[tuple[str, str]]:
    """The parameters of the job, then those the run was started with."""
    pairs = [
        (p.name or "", str((p.default or "") if p.value is None else p.value))
        for p in run.job_parameters or []
    ]
    overriding = run.overriding_parameters
    # as_dict leaves out the fields that are not set.
    for name, value in (overriding.as_dict() if overriding else {}).items():
        if isinstance(value, dict):
            pairs.extend((str(k), _plain(v)) for k, v in _by_key(value))
        else:
            pairs.append((name, _plain(value)))
    return pairs


# What a terminal obeys instead of showing. Textual passes ESC on, so the
# colours of a notebook traceback would repaint the card and any output could
# clear the screen. In turn: a CSI sequence; an OSC string up to its BEL or
# ST, and no further than its line, so one left open costs only that; any
# other escape; the control characters but newline and tab.
_NOT_SHOWN = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]?"
    r"|\x1b\][^\x07\x1b\n]*(?:\x07|\x1b\\)?"
    r"|\x1b[ -/]*[0-~]?"
    r"|[\x00-\x08\x0b-\x1f\x7f-\x9f]"
)


def _printable(text: str) -> str:
    """text without its escape sequences and control characters."""
    return _NOT_SHOWN.sub("", text)


def _trace_end(trace: str) -> str:
    """trace, or its last MAX_TRACE_CHARS under a line that says it was cut."""
    if len(trace) <= MAX_TRACE_CHARS:
        return trace
    kept = trace[-MAX_TRACE_CHARS:]
    return f"(cut to the last {MAX_TRACE_CHARS} characters)\n{kept}"


def load_run_detail(
    run_id: int,
    get_run: Callable[[int], Run | None],
    get_output: Callable[[int], RunOutput],
    list_job_runs: Callable[[int, int], Iterable[BaseRun]],
) -> RunDetail | None:
    """The detail of one run, or None when get_run has no such run.

    get_output takes the run id of a task, never that of the run, and is asked
    for the first MAX_FAILED_OUTPUTS failed tasks only; when it raises, that
    task stays without error and trace. list_job_runs(job_id, limit) lists the
    runs of a job newest first and is asked only for a run of a job; when it
    raises, the history is empty.
    """
    run = get_run(run_id)
    if run is None:
        return None
    tasks = [_task_row(task) for task in run.tasks or []]
    failed = [i for i, task in enumerate(tasks) if task.is_failed]
    for i in failed[:MAX_FAILED_OUTPUTS]:
        task = tasks[i]
        try:
            output = get_output(task.run_id)
        except Exception as exc:  # noqa: BLE001
            log.debug("output of task run %d failed: %s", task.run_id, exc)
            continue
        # Both are program output. The cap counts what is left to show.
        tasks[i] = dataclasses.replace(
            task,
            error=_printable(output.error or ""),
            trace=_trace_end(_printable(output.error_trace or "")),
        )
    listed: list[BaseRun] = []
    # A one-time run has no job to list the runs of.
    if run.run_type is RunType.JOB_RUN and run.job_id:
        try:
            runs = list_job_runs(run.job_id, HISTORY_RUNS)
            listed = list(itertools.islice(runs, HISTORY_RUNS))
        except Exception as exc:  # noqa: BLE001
            log.debug("history of job %d failed: %s", run.job_id, exc)
    return RunDetail(
        run=to_run_row(run),
        tasks=tasks,
        parameters=_run_parameters(run),
        history=[to_run_row(r) for r in listed],
        tasks_cut=bool(run.next_page_token),
    )
