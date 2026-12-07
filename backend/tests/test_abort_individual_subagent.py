"""Unit tests for aborting one delegate child by subagent id (issue #121).

The WebUI relays every delegate child event with both the child's session
id and the SDK's subagent id, so the backend can keep them paired and hand
the subagent id to the SDK's single-child interrupt primitive.

No server fixture: the registry is a plain module-level dict and the SDK
call is monkeypatched, so every case runs synchronously.
"""
import ast
import inspect

import pytest

from app.api import streaming

CHILD_ID = "child-sess-1"
OTHER_CHILD_ID = "child-sess-2"
SUBAGENT_ID = "sa-0-abcdef12"
OTHER_SUBAGENT_ID = "sa-1-99887766"


@pytest.fixture(autouse=True)
def clean_registry():
    streaming.forget_child_subagent(CHILD_ID)
    streaming.forget_child_subagent(OTHER_CHILD_ID)
    yield
    streaming.forget_child_subagent(CHILD_ID)
    streaming.forget_child_subagent(OTHER_CHILD_ID)


# ── mapping writes ─────────────────────────────────────────────────────────

def test_record_stores_the_pairing():
    """A recorded child -> subagent pairing reads back unchanged."""
    streaming.record_child_subagent(CHILD_ID, SUBAGENT_ID)

    assert streaming.lookup_child_subagent(CHILD_ID) == SUBAGENT_ID


def test_record_overwrites_a_reused_child_session_id():
    """A repeated child_session_id overwrites the previous value."""
    streaming.record_child_subagent(CHILD_ID, SUBAGENT_ID)
    streaming.record_child_subagent(CHILD_ID, OTHER_SUBAGENT_ID)

    assert streaming.lookup_child_subagent(CHILD_ID) == OTHER_SUBAGENT_ID


def test_record_ignores_a_missing_child_session_id():
    '''No mapping is written when child_session_id is missing or 'unknown'.'''
    streaming.record_child_subagent("", SUBAGENT_ID)
    streaming.record_child_subagent(None, SUBAGENT_ID)
    streaming.record_child_subagent("unknown", SUBAGENT_ID)

    assert streaming.lookup_child_subagent("") is None
    assert streaming.lookup_child_subagent(None) is None
    assert streaming.lookup_child_subagent("unknown") is None


def test_record_ignores_a_missing_subagent_id():
    """No mapping is written when subagent_id is None or an empty string."""
    streaming.record_child_subagent(CHILD_ID, None)
    streaming.record_child_subagent(CHILD_ID, "")

    assert streaming.lookup_child_subagent(CHILD_ID) is None


def test_lookup_of_an_unknown_child_returns_none():
    """Looking up an unknown child returns None instead of raising."""
    assert streaming.lookup_child_subagent("never-seen") is None


# ── the spawn_requested anchor the SDK never forwards ──────────────────────

def test_spawn_requested_event_is_never_relayed():
    """`subagent.spawn_requested` must not appear as a literal in streaming.

    The SDK's relay callback drops that event type before it reaches the
    WebUI (it is neither a legacy-mapped event nor a DelegateEvent
    member), so any branch on it in this module would be dead code. The
    spec's original mapping anchor was spawn_requested; this guards it
    from creeping back in -- the anchor is subagent.start.
    """
    tree = ast.parse(inspect.getsource(streaming))
    literals = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }

    assert "subagent.spawn_requested" not in literals


# ── degrade when the SDK is unavailable ─────────────────────────────────────

def test_abort_returns_false_when_the_sdk_is_unavailable(monkeypatch):
    """A missing SDK module degrades quietly: False, no exception."""

    def _boom():
        raise ImportError("No module named 'requests'")

    monkeypatch.setattr(streaming, "_import_interrupt_subagent", _boom)

    streaming.record_child_subagent(CHILD_ID, SUBAGENT_ID)

    assert streaming.abort_subagent_session(CHILD_ID) is False
