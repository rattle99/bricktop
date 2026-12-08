"""The page of a cluster or a run in the workspace web UI, as a URL to open."""

from __future__ import annotations

from urllib.parse import quote, urlsplit

from bricktop.services.databricks import ClusterRow, RunRow

WEB_SCHEMES = frozenset({"http", "https"})


def _web_url(url: str) -> str | None:
    """Return url when it is a plain http or https URL, else None.

    The browser is launched with whatever it is handed, and part of every URL
    here comes from the workspace, so a file path or another scheme must not
    get that far.
    """
    # No real URL holds blanks or control characters, and one that does can
    # read differently to the launcher than it does to urlsplit.
    if any(ch.isspace() or not ch.isprintable() for ch in url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    return url if parts.scheme in WEB_SCHEMES and parts.hostname else None


def run_url(row: RunRow) -> str | None:
    """The page the workspace reports for the run; None when it has none."""
    return _web_url(row.run_page_url)


def cluster_url(row: ClusterRow, host: str) -> str | None:
    """The page of the cluster in the workspace at host; None without a host."""
    if not host:
        return None
    try:
        scheme = urlsplit(host).scheme
    except ValueError:
        return None
    if not scheme:
        # The SDK takes a host without a scheme to be an https one.
        host = f"https://{host}"
    # Quoted, so that an id cannot name anything beyond its own path segment.
    cluster_id = quote(row.cluster_id, safe="")
    return _web_url(f"{host.rstrip('/')}/compute/clusters/{cluster_id}")
