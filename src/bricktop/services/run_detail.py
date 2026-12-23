"""What one run did: its tasks, its parameters, its errors and its job's history.

load_run_detail is the only code that decides what a detail holds. A client
hands it three calls that return the SDK's own objects, so the SDK and the CLI
transport give the same answer. Imports nothing from the widgets or Textual.
"""

from __future__ import annotations

import dataclasses
import itertools
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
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
    WAITING_LIFECYCLE_STATES,
    RunLike,
    RunRow,
    enum_str,
    first_text,
    to_run_row,
)
from bricktop.services.text import printable, printable_row

log = logging.getLogger(__name__)

# Each output is a request of its own, made while the user waits.
MAX_FAILED_OUTPUTS = 3

# A trace can be megabytes long, and the error is named at its end.
MAX_TRACE_CHARS = 20_000

HISTORY_RUNS = 10

# How many details of runs that have ended are kept, to show again at once.
DETAILS_KEPT = 20


@dataclass(frozen=True)
class TaskRow(RunLike):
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


class KeptDetails:
    """The details of the latest DETAILS_KEPT runs that had ended when loaded."""

    def __init__(self) -> None:
        # By run id, oldest first.
        self._details: dict[int, RunDetail] = {}

    def get(self, run_id: int) -> RunDetail | None:
        return self._details.get(run_id)

    def keep(self, run_id: int, detail: RunDetail) -> None:
        """Keep detail as the latest of run_id, if its run had ended."""
        # Taken out first: the latest goes last, and a run that is active
        # again, after a repair, is not kept as it ended.
        self._details.pop(run_id, None)
        if not detail.run.is_active:
            self._details[run_id] = detail
            if len(self._details) > DETAILS_KEPT:
                del self._details[next(iter(self._details))]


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
    ("condition_task", "condition", lambda t: f"{t.left} {enum_str(t.op)} {t.right}"),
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
            return kind, first_text(code(work)), first_text(" ".join(items))
    return "", "", ""


def _task_row(task: RunTask) -> TaskRow:
    state = task.state
    kind, code, parameters = _what_it_runs(task)
    row = TaskRow(
        task_key=task.task_key or "",
        run_id=int(task.run_id or 0),
        lifecycle_state=enum_str(state.life_cycle_state) if state else "",
        result_state=enum_str(state.result_state) if state else "",
        # The API reports a time it does not have as 0.
        start_time_ms=task.start_time or None,
        end_time_ms=task.end_time or None,
        reason="",
        kind=kind,
        code=code,
        parameters=parameters,
    )
    if not (row.is_failed or row.lifecycle_state in WAITING_LIFECYCLE_STATES):
        return printable_row(row)
    ended = task.status.termination_details if task.status else None
    why = first_text(
        enum_str(ended.code) if ended else "",
        ended.message if ended else "",
        state.state_message if state else "",
    )
    return printable_row(dataclasses.replace(row, reason=why))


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
    return [(printable(name), printable(value)) for name, value in pairs]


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
    runs of a job newest first and is asked only for a run of a job; no more
    than limit of them are read, so it may hand over a lazy iterator. When it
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
            error=printable(output.error or ""),
            trace=_trace_end(printable(output.error_trace or "")),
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
