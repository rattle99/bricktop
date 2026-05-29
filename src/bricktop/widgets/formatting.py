"""Display helpers shared across widgets."""

from __future__ import annotations

from bricktop.services.databricks import ClusterRow


def fmt_duration(seconds: int | None) -> str:
    if seconds is None:
        return "-"
    if seconds < 60:
        return f"{seconds}s"
    m, s = divmod(seconds, 60)
    if m < 60:
        return f"{m}m{s:02d}s"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h}h{m:02d}m"
    d, h = divmod(h, 24)
    return f"{d}d{h:02d}h"


def fmt_workers(row: ClusterRow) -> str:
    if row.min_workers is not None and row.max_workers is not None:
        return f"{row.workers} ({row.min_workers}-{row.max_workers})"
    return str(row.workers)
