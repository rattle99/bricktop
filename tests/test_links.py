"""Tests for the URLs of the pages that bricktop opens in the browser."""

from __future__ import annotations

import pytest

from bricktop.links import cluster_url, page_of, run_url, warehouse_url
from tests.helpers import HOST, cluster_row, run_row, warehouse_row

# The page of each kind of compute, made from a row with the id given.
PAGES = [
    pytest.param(cluster_url, cluster_row, "compute/clusters", id="cluster"),
    pytest.param(warehouse_url, warehouse_row, "sql/warehouses", id="warehouse"),
]


@pytest.mark.parametrize(
    "url",
    [
        "https://dbc.example/?o=1#job/42/run/884213",
        "http://dbc.example/run/884213",
        "HTTPS://dbc.example/run/884213",
    ],
)
def test_run_url_is_the_page_the_workspace_reports(url):
    assert run_url(run_row(run_page_url=url)) == url


@pytest.mark.parametrize(
    "url",
    [
        # No page at all.
        "",
        "javascript:alert(1)",
        "file:///etc/hosts",
        "ftp://dbc.example/run/884213",
        "/usr/bin/true",
        # Not a web URL without its scheme or its host.
        "dbc.example/run/884213",
        "//dbc.example/run/884213",
        "https:///run/884213",
        "https://[dbc.example/run/884213",
        # Blanks and control characters, wherever they are.
        " https://dbc.example/run/884213",
        "https://dbc.example/run/884213\n",
        "https://dbc.example/run 884213",
        "java\tscript:alert(1)",
        "https://dbc.example/run/\x00884213",
    ],
)
def test_run_url_refuses_what_is_not_a_plain_web_url(url):
    assert run_url(run_row(run_page_url=url)) is None


@pytest.mark.parametrize(("page", "row", "path"), PAGES)
@pytest.mark.parametrize(
    "host",
    [
        HOST,
        f"{HOST}/",
        f"{HOST}//",
        # The SDK takes a host without a scheme to be an https one.
        "dbc.example",
    ],
)
def test_compute_url_is_its_page_on_the_host(page, row, path, host):
    assert page(row("0512-abc"), host) == f"https://dbc.example/{path}/0512-abc"


@pytest.mark.parametrize(("page", "row", "path"), PAGES)
@pytest.mark.parametrize(
    "host", ["", "/", "ftp://dbc.example", "file:///tmp", "javascript:"]
)
def test_compute_url_needs_an_http_or_https_host(page, row, path, host):
    assert page(row("0512-abc"), host) is None


@pytest.mark.parametrize(("page", "row", "path"), PAGES)
def test_compute_id_stays_within_its_path_segment(page, row, path):
    url = page(row("0512/../x?y#z"), HOST)
    assert url == f"https://dbc.example/{path}/0512%2F..%2Fx%3Fy%23z"


@pytest.mark.parametrize(
    ("row", "host", "expected"),
    [
        (cluster_row("c-1"), HOST, ("cluster c-1", f"{HOST}/compute/clusters/c-1")),
        (warehouse_row("w-1"), HOST, ("warehouse w-1", f"{HOST}/sql/warehouses/w-1")),
        # A run brings its page along, so it needs no host.
        (run_row(7), "", ("run 7", f"{HOST}/#job/42/run/7")),
        # A row without a page still has its name.
        (cluster_row("c-1"), "", ("cluster c-1", None)),
    ],
)
def test_page_of_names_the_row_and_gives_its_page(row, host, expected):
    assert page_of(row, host) == expected
