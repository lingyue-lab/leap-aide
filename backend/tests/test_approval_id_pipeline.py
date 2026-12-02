"""approval_id pipeline tests (issue #92, scenarios 2/3)."""
import pathlib

REPO_ROOT = pathlib.Path(__file__).parent.parent.resolve()
import sys
sys.path.insert(0, str(REPO_ROOT))

from app.api.stream_manager import filter_replay_history
from app.api.streaming import (
    _pending_approval_entry,
    _stamp_pending_approval_id,
)

STREAMING_SRC = (REPO_ROOT / "app" / "api" / "streaming.py").read_text(encoding="utf-8")


def test_notify_cb_stamps_approval_id_before_put():
    start = STREAMING_SRC.find("def _approval_notify_cb")
    assert start != -1, "gateway notify callback must exist"
    block = STREAMING_SRC[start:start + 900]
    stamp = block.find("setdefault('approval_id'")
    if stamp == -1:
        stamp = block.find('setdefault("approval_id"')
    put = block.find("put('approval'")
    assert stamp != -1, "notify cb must setdefault approval_id"
    assert put != -1 and stamp < put, "id must be stamped before put"


def test_polling_fallback_stamps_approval_id_before_put():
    idx = STREAMING_SRC.find("p = dict(_pending.get(session_id, {}))")
    assert idx != -1, "polling fallback must still copy _pending"
    block = STREAMING_SRC[idx:idx + 700]
    stamp = block.find("approval_id")
    put = block.find("put('approval', p)")
    assert stamp != -1, "polling fallback must stamp approval_id"
    assert put != -1 and stamp < put, "stamp (incl. _pending backfill) before put"


def test_filter_drops_paired_approval_and_marker():
    history = [
        ("message", {"role": "user", "content": "hi"}),
        ("approval", {"approval_id": "a1", "command": "rm -rf /tmp/x"}),
        ("approval_resolved", {"approval_id": "a1", "reason": "timeout"}),
        ("token", {"t": "x"}),
    ]
    out = filter_replay_history(history)
    assert [e for e, _ in out] == ["message", "token"]


def test_filter_keeps_approval_without_id():
    history = [("approval", {"command": "ls"})]
    assert filter_replay_history(history) == history


# --- Runtime coverage of the two module-level pure helpers -------------------
# The four tests above are source-string ordering checks; these exercise the
# actual contract Tasks 2/3 consume: an approval event and its _pending entry
# must end up sharing ONE approval_id.


def _is_uuid4_hex(value):
    """True when *value* looks like uuid.uuid4().hex (32 lowercase hex chars)."""
    return (
        isinstance(value, str)
        and len(value) == 32
        and all(c in "0123456789abcdef" for c in value)
    )


def test_stamp_reuses_existing_matching_entry_id():
    """An entry that already carries an id is reused verbatim, never replaced."""
    entry = {"request_id": "r1", "approval_id": "prestamped-id", "command": "ls"}
    stored = [entry]
    # Selector picks the request_id match...
    selected = _pending_approval_entry(stored, "r1")
    assert selected is entry
    # ...and the stamper returns the id already on it, unchanged.
    assert _stamp_pending_approval_id(selected) == "prestamped-id"
    assert entry["approval_id"] == "prestamped-id"


def test_stamp_generates_and_backfills_absent_id():
    """A missing id is minted (uuid4 hex) AND written back onto the entry."""
    entry = {"request_id": "r1", "command": "ls"}
    assert "approval_id" not in entry
    aid = _stamp_pending_approval_id(entry)
    assert _is_uuid4_hex(aid)
    # Backfilled into the entry — this is the half respond/give-up/replay pair on.
    assert entry["approval_id"] == aid


def test_stamp_is_idempotent():
    """Calling again with the id already present never overwrites it."""
    entry = {}
    first = _stamp_pending_approval_id(entry)
    second = _stamp_pending_approval_id(entry)
    assert first == second == entry["approval_id"]
    # An externally pre-set id also survives a re-stamp.
    entry2 = {"approval_id": "keep-me"}
    assert _stamp_pending_approval_id(entry2) == "keep-me"
    assert entry2["approval_id"] == "keep-me"


def test_helpers_are_none_safe():
    """None/missing/non-dict inputs never raise; nothing to backfill is fine."""
    # Stamping a missing entry yields a fresh valid id and cannot backfill.
    fresh = _stamp_pending_approval_id(None)
    assert _is_uuid4_hex(fresh)
    assert _stamp_pending_approval_id("not-a-dict") != fresh  # fresh mint each call
    # Selector: no candidate -> None (dict shape passes through).
    assert _pending_approval_entry(None) is None
    assert _pending_approval_entry([]) is None
    assert _pending_approval_entry([{"approval_id": "all-stamped"}]) is None
    legacy = {"approval_id": "legacy"}
    assert _pending_approval_entry(legacy) is legacy


def test_event_data_and_pending_entry_share_the_same_id():
    """End-to-end parity: streamed event payload == stored _pending entry id.

    Mirrors the two put points: the notify callback (copy payload, select
    entry by request_id, stamp, setdefault) and the polling fallback
    (copy entry, stamp, write the same id into the copy).
    """
    # --- notify-callback shape: queue store, request_id match ---
    store = [{"request_id": "r1", "command": "ls"}]
    approval_data = {"request_id": "r1", "command": "ls"}  # module-owned payload
    data = dict(approval_data)  # callback copies first, never mutates owner
    entry = _pending_approval_entry(store, data.get("request_id"))
    data.setdefault("approval_id", _stamp_pending_approval_id(entry))
    assert data["approval_id"] == entry["approval_id"]
    assert "approval_id" not in approval_data  # module-owned dict untouched

    # --- polling-fallback shape: copy of a legacy dict entry ---
    stored_dict = {"command": "ls"}  # no id yet
    p = dict(stored_dict)
    entry2 = stored_dict if isinstance(stored_dict, dict) else None
    if p:
        p["approval_id"] = _stamp_pending_approval_id(entry2)
    assert p["approval_id"] == stored_dict["approval_id"]

    # Independent stores mint independent ids (no cross-session id leakage).
    assert data["approval_id"] != p["approval_id"]
