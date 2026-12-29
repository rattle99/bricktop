"""The page of a cluster, a warehouse or a run in the workspace web UI, as a URL."""

from __future__ import annotations

from urllib.parse import quote, urlsplit

from bricktop.services.databricks import ClusterRow, RunRow, WarehouseRow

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


def _host_page(host: str, path: str, page_id: str) -> str | None:
    """The page under path named by page_id in the workspace at host, or None."""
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
    return _web_url(f"{host.rstrip('/')}/{path}/{quote(page_id, safe='')}")


def cluster_url(row: ClusterRow, host: str) -> str | None:
    """The page of the cluster in the workspace at host; None without a host."""
    return _host_page(host, "compute/clusters", row.cluster_id)


def warehouse_url(row: WarehouseRow, host: str) -> str | None:
    """The page of the warehouse in the workspace at host; None without a host."""
    return _host_page(host, "sql/warehouses", row.warehouse_id)


def page_of(
    row: ClusterRow | WarehouseRow | RunRow, host: str
) -> tuple[str, str | None]:
    """How a message names the row, and the URL of its page or None."""
    if isinstance(row, ClusterRow):
        return f"{row.kind} {row.cluster_id}", cluster_url(row, host)
    if isinstance(row, WarehouseRow):
        return f"{row.kind} {row.warehouse_id}", warehouse_url(row, host)
    return f"{row.kind} {row.run_id}", run_url(row)
