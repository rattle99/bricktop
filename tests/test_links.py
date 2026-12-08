"""Tests for the URLs of the pages that bricktop opens in the browser."""

from __future__ import annotations

import pytest

from bricktop.links import cluster_url, run_url
from tests.helpers import HOST, cluster_row, run_row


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
def test_cluster_url_is_the_compute_page_on_the_host(host):
    expected = "https://dbc.example/compute/clusters/0512-abc"
    assert cluster_url(cluster_row(), host) == expected


@pytest.mark.parametrize(
    "host", ["", "/", "ftp://dbc.example", "file:///tmp", "javascript:"]
)
def test_cluster_url_needs_an_http_or_https_host(host):
    assert cluster_url(cluster_row(), host) is None


def test_cluster_id_stays_within_its_path_segment():
    url = cluster_url(cluster_row("0512/../x?y#z"), HOST)
    assert url == "https://dbc.example/compute/clusters/0512%2F..%2Fx%3Fy%23z"
