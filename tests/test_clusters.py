"""Tests for the clusters fetch: the source filter each transport asks for."""

from __future__ import annotations

import copy
import json
import subprocess
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from databricks.sdk.service.compute import (
    ClustersAPI,
    ClusterSource,
    ListClustersFilterBy,
)

from bricktop.services import cli as cli_mod
from bricktop.services import databricks as databricks_mod
from bricktop.services.cli import CliCallError, CliDatabricksClient
from bricktop.services.databricks import ClusterRow, DatabricksClient
from bricktop.services.protocol import Client

LIST_PATH = "/api/2.1/clusters/list"
ALL_PURPOSE_QUERY = {"filter_by": {"cluster_sources": ["API", "UI"]}}
CLI_LIST_PATH = (
    f"{LIST_PATH}?filter_by.cluster_sources=API&filter_by.cluster_sources=UI"
    "&page_size=100"
)

Cluster = dict[str, Any]
Request = tuple[str, str, dict[str, Any], dict[str, str]]


def _cluster(cluster_id: str, source: str | None = "UI", **fields: Any) -> Cluster:
    """A cluster as the clusters API lists it, cut down to what the fetch reads."""
    cluster: Cluster = {"cluster_id": cluster_id, "state": "RUNNING", **fields}
    if source is not None:
        cluster["cluster_source"] = source
    return cluster


class _FakeApi:
    """Stand-in for the SDK's ApiClient: one page per request, requests recorded."""

    def __init__(
        self, pages: list[dict[str, Any]], workspace_id: str | None = None
    ) -> None:
        self.config = SimpleNamespace(workspace_id=workspace_id)
        # ClustersAPI.list reads the config under this name.
        self._cfg = self.config
        self._pages = list(pages)
        self.requests: list[Request] = []

    def do(
        self, method: str, path: str, *, query: dict[str, Any], headers: dict[str, str]
    ) -> dict[str, Any]:
        # ClustersAPI.list changes its one query dict from page to page.
        self.requests.append((method, path, copy.deepcopy(query), dict(headers)))
        assert self._pages, "a request was made after the last page"
        return self._pages.pop(0)


def _sdk_client(monkeypatch, api: _FakeApi) -> DatabricksClient:
    """A DatabricksClient over a fake workspace, so no request can leave it."""
    workspace = SimpleNamespace(config=api.config, api_client=api)
    monkeypatch.setattr(databricks_mod, "Config", lambda **kwargs: kwargs)
    monkeypatch.setattr(databricks_mod, "WorkspaceClient", lambda config: workspace)
    return DatabricksClient()


def _cli_client(
    monkeypatch, *outputs: dict[str, Any] | list[Cluster] | None
) -> tuple[CliDatabricksClient, list[list[str]]]:
    """A CLI client whose subprocess prints one output per call, and its argvs.

    None fails the call, and the last output repeats.
    """
    commands: list[list[str]] = []
    queue = list(outputs)

    def run(cmd: list[str], **_kwargs: Any) -> SimpleNamespace:
        commands.append(cmd)
        output = queue.pop(0) if len(queue) > 1 else queue[0]
        if output is None:
            return SimpleNamespace(stdout="", stderr="unknown command", returncode=1)
        return SimpleNamespace(stdout=json.dumps(output), stderr="", returncode=0)

    monkeypatch.setattr(subprocess, "run", run)
    return CliDatabricksClient(cli_path="databricks"), commands


@pytest.fixture(params=["sdk", "cli"])
def fetch(request, monkeypatch) -> Callable[[list[Cluster]], list[ClusterRow]]:
    """fetch_all_purpose_clusters on one transport, given what the listing answers."""

    def _fetch(clusters: list[Cluster]) -> list[ClusterRow]:
        client: Client
        if request.param == "sdk":
            client = _sdk_client(monkeypatch, _FakeApi([{"clusters": clusters}]))
        else:
            client, _ = _cli_client(monkeypatch, {"clusters": clusters})
        return client.fetch_all_purpose_clusters()

    return _fetch


def test_cluster_the_filter_let_through_is_still_dropped_by_its_source(fetch):
    listed = [
        _cluster("0512-ui", "UI"),
        _cluster("0512-job", "JOB"),
        _cluster("0512-api", "API"),
        _cluster("0512-new", "NOT_A_SOURCE"),
        _cluster("0512-none", None),
    ]

    rows = fetch(listed)

    assert [(r.cluster_id, r.source) for r in rows] == [
        ("0512-ui", "UI"),
        ("0512-api", "API"),
    ]


def test_last_activity_time_reaches_the_row(fetch):
    busy = _cluster("0512-busy", last_activity_time=1_700_000_900_000)

    rows = fetch([busy, _cluster("0512-fresh")])

    assert [(r.cluster_id, r.last_activity_ms) for r in rows] == [
        ("0512-busy", 1_700_000_900_000),
        ("0512-fresh", None),
    ]
    assert rows[0].idle_seconds is not None
    assert rows[1].idle_seconds is None


@pytest.mark.parametrize(
    ("workspace_id", "headers"),
    [
        (None, {"Accept": "application/json"}),
        ("42", {"Accept": "application/json", "X-Databricks-Org-Id": "42"}),
    ],
)
def test_sdk_sends_the_requests_the_typed_list_method_sends(
    monkeypatch, workspace_id, headers
):
    pages = [
        {"clusters": [_cluster("0512-a")], "next_page_token": "page-2"},
        {"clusters": [_cluster("0512-b", "API")]},
    ]
    sources = [ClusterSource.API, ClusterSource.UI]
    typed = _FakeApi(pages, workspace_id)
    listed = ClustersAPI(typed).list(
        filter_by=ListClustersFilterBy(cluster_sources=sources)
    )
    assert [c.cluster_id for c in listed] == ["0512-a", "0512-b"]
    api = _FakeApi(pages, workspace_id)

    rows = _sdk_client(monkeypatch, api).fetch_all_purpose_clusters()

    assert [r.cluster_id for r in rows] == ["0512-a", "0512-b"]
    assert api.requests == typed.requests
    assert api.requests == [
        ("GET", LIST_PATH, ALL_PURPOSE_QUERY, headers),
        ("GET", LIST_PATH, {**ALL_PURPOSE_QUERY, "page_token": "page-2"}, headers),
    ]


@pytest.mark.parametrize("last_page", [{}, {"next_page_token": ""}])
def test_sdk_follows_next_page_token_until_a_page_has_none(monkeypatch, last_page):
    api = _FakeApi(
        [
            {"clusters": [_cluster("0512-a")], "next_page_token": "page-2"},
            # A page can name a next page without listing a cluster itself.
            {"next_page_token": "page-3"},
            {"clusters": [_cluster("0512-c")], **last_page},
        ]
    )

    rows = _sdk_client(monkeypatch, api).fetch_all_purpose_clusters()

    assert [r.cluster_id for r in rows] == ["0512-a", "0512-c"]
    assert [query.get("page_token") for _, _, query, _ in api.requests] == [
        None,
        "page-2",
        "page-3",
    ]


@pytest.mark.parametrize(
    ("pages", "calls"),
    [
        ([{"next_page_token": "a/b+c="}, {}], 2),
        ([{"next_page_token": "a/b+c="}, {"next_page_token": ""}], 2),
        # A server that keeps naming a next page is not followed forever.
        ([{"next_page_token": "a/b+c="}], 20),
    ],
)
def test_cli_follows_next_page_token_until_a_page_has_none(monkeypatch, pages, calls):
    listed = [{"clusters": [_cluster(f"0512-{i}")], **p} for i, p in enumerate(pages)]
    client, commands = _cli_client(monkeypatch, *listed)

    rows = client.fetch_all_purpose_clusters()

    assert len(commands) == len(rows) == calls
    assert [cmd[3] for cmd in commands[1:]] == [
        f"{CLI_LIST_PATH}&page_token=a%2Fb%2Bc%3D"
    ] * (calls - 1)


# `clusters list` prints either a bare list or a dict with the list under a key.
@pytest.mark.parametrize(
    "listed", [[_cluster("0512-a")], {"clusters": [_cluster("0512-a")]}]
)
def test_cli_lists_with_clusters_list_for_the_session_once_api_get_fails(
    monkeypatch, caplog, listed
):
    # The first fallback fails too, which leaves api get in use.
    client, commands = _cli_client(monkeypatch, None, None, None, listed)

    with pytest.raises(CliCallError):
        client.fetch_all_purpose_clusters()
    for _ in range(2):
        assert [r.cluster_id for r in client.fetch_all_purpose_clusters()] == ["0512-a"]

    assert [cmd[1] for cmd in commands] == ["api", "clusters", "api"] + ["clusters"] * 2
    assert commands[-1] == [
        "databricks",
        "clusters",
        "list",
        "--cluster-sources",
        "API,UI",
        "--output",
        "json",
    ]
    assert [r.levelname for r in caplog.records] == ["WARNING"]


@pytest.mark.parametrize(
    "sources",
    [(ClusterSource.UI, ClusterSource.API), (ClusterSource.API, ClusterSource.UI)],
)
def test_sources_are_asked_for_in_one_order_however_the_set_iterates(
    monkeypatch, sources
):
    # A set of enums iterates in an order that changes from run to run; a
    # tuple stands in for each order it can take.
    monkeypatch.setattr(databricks_mod, "ALL_PURPOSE_SOURCES", sources)
    monkeypatch.setattr(cli_mod, "ALL_PURPOSE_SOURCES", sources)
    api = _FakeApi([{}])
    cli, commands = _cli_client(monkeypatch, {"next_page_token": ""})

    assert _sdk_client(monkeypatch, api).fetch_all_purpose_clusters() == []
    assert cli.fetch_all_purpose_clusters() == []

    assert [query for _, _, query, _ in api.requests] == [ALL_PURPOSE_QUERY]
    assert commands == [["databricks", "api", "get", CLI_LIST_PATH, "--output", "json"]]
