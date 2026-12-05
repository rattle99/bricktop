"""Tests for the scope: the rows each one keeps and the order of the cycle."""

from __future__ import annotations

import dataclasses

import pytest

from bricktop.scope import SCOPES, Scope, next_scope
from tests import test_app

ME = "me@example.com"
BOT = "bot@example.com"
OTHER = "other@example.com"

# The name and the creator of a run or a cluster.
ROWS = {
    "mine": ("nightly", ME),
    "prefixed": ("ci-build", OTHER),
    "by the tag user": ("adhoc", BOT),
    "theirs": ("adhoc", OTHER),
    "nobody's": ("adhoc", ""),
}


@pytest.mark.parametrize(
    ("name", "tag_prefix", "tag_user", "kept"),
    [
        ("mine", "ci-", BOT, {"mine"}),
        ("tagged", "ci-", BOT, {"prefixed", "by the tag user"}),
        # A setting left empty matches nothing, not everything.
        ("tagged", "ci-", "", {"prefixed"}),
        ("tagged", "", BOT, {"by the tag user"}),
        ("everyone", "ci-", BOT, set(ROWS)),
    ],
)
def test_scope_keeps_the_same_runs_and_clusters(name, tag_prefix, tag_user, kept):
    scope = Scope(name, ME, tag_prefix, tag_user)
    (run,) = test_app._sample_runs()
    cluster = test_app._sample_clusters()[0]

    runs = {
        key
        for key, (run_name, creator) in ROWS.items()
        if scope.matches_run(
            dataclasses.replace(run, run_name=run_name, creator=creator)
        )
    }
    clusters = {
        key
        for key, (cluster_name, creator) in ROWS.items()
        if scope.matches_cluster(
            dataclasses.replace(cluster, name=cluster_name, creator=creator)
        )
    }

    assert runs == kept
    assert clusters == kept


@pytest.mark.parametrize(
    ("tagged_available", "cycle"),
    [(True, [*SCOPES, "mine"]), (False, ["mine", "everyone", "mine"])],
)
def test_next_scope_cycles_and_leaves_tagged_out_when_it_is_not_available(
    tagged_available, cycle
):
    assert SCOPES == ("mine", "tagged", "everyone")
    assert [next_scope(name, tagged_available) for name in cycle[:-1]] == cycle[1:]
