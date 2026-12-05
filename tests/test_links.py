"""Tests for the URLs of the pages that bricktop opens in the browser."""

from __future__ import annotations

import dataclasses

import pytest

from bricktop.links import cluster_url, run_url
from bricktop.services.databricks import ClusterRow, RunRow
from tests import test_app

HOST = "https://dbc.example"


def _run(run_page_url: str) -> RunRow:
    (run,) = test_app._sample_runs()
    return dataclasses.replace(run, run_page_url=run_page_url)


def _cluster(cluster_id: str = "0512-abc") -> ClusterRow:
    cluster, _ = test_app._sample_clusters()
    return dataclasses.replace(cluster, cluster_id=cluster_id)


@pytest.mark.parametrize(
    "url",
    [
        "https://dbc.example/?o=1#job/42/run/884213",
        "http://dbc.example/run/884213",
        "HTTPS://dbc.example/run/884213",
    ],
)
def test_run_url_is_the_page_the_workspace_reports(url):
    assert run_url(_run(url)) == url


def test_run_without_a_page_has_no_url():
    assert run_url(_run("")) is None


@pytest.mark.parametrize(
    "url",
    [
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
    assert run_url(_run(url)) is None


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
    assert cluster_url(_cluster(), host) == expected


@pytest.mark.parametrize("host", ["", "/"])
def test_cluster_without_a_host_has_no_url(host):
    assert cluster_url(_cluster(), host) is None


@pytest.mark.parametrize("host", ["ftp://dbc.example", "file:///tmp", "javascript:"])
def test_cluster_url_refuses_a_host_that_is_not_http_or_https(host):
    assert cluster_url(_cluster(), host) is None


def test_cluster_id_stays_within_its_path_segment():
    url = cluster_url(_cluster("0512/../x?y#z"), HOST)
    assert url == "https://dbc.example/compute/clusters/0512%2F..%2Fx%3Fy%23z"
