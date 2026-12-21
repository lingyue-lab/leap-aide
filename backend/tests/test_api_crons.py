"""
Tests: cron API (list/output/pause/resume/run), skills API,
memory API, session/workspace input validation.
"""
import io
import json, shutil, uuid, urllib.request, urllib.error
from datetime import datetime
from unittest import mock

from tests._pytest_port import TEST_ROUTABLE_MODEL
from tests._test_helpers import get, post, make_session_tracked
from tests.conftest import TEST_STATE_DIR, requires_agent_modules


def _make_cron_output(job_id, filename, content):
    """Write a cron output file where the test server reads them.

    conftest points HERMES_HOME at the isolated TEST_STATE_DIR, so the
    server resolves cron.jobs.OUTPUT_DIR to TEST_STATE_DIR/cron/output.
    Returns (output_dir, path) for cleanup and mtime assertions.
    """
    out_dir = TEST_STATE_DIR / 'cron' / 'output' / job_id
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / filename
    path.write_text(content, encoding='utf-8')
    return out_dir, path


def test_crons_list():
    data, status = get("/api/crons")
    assert status == 200
    assert "jobs" in data

def test_crons_list_has_required_fields():
    data, _ = get("/api/crons")
    if not data["jobs"]: return
    job = data["jobs"][0]
    for field in ("id", "name", "prompt", "enabled", "schedule_display"):
        assert field in job

def test_crons_output_requires_job_id():
    try:
        get("/api/crons/output")
        assert False
    except urllib.error.HTTPError as e:
        assert e.code == 400

def test_crons_output_real_job():
    data, _ = get("/api/crons")
    if not data["jobs"]: return
    job_id = data["jobs"][0]["id"]
    out, status = get(f"/api/crons/output?job_id={job_id}&limit=3")
    assert status == 200
    assert "outputs" in out
    for entry in out["outputs"]:
        # F2: every entry carries an offset-bearing ISO instant.
        assert datetime.fromisoformat(entry["time"]).utcoffset() is not None


def test_crons_output_entries_carry_timezone_aware_time():
    """`time` is an ISO instant with a UTC offset, tracking the file mtime."""
    job_id = f"f1f2-time-{uuid.uuid4().hex[:8]}"
    out_dir, src = _make_cron_output(
        job_id, "2026-12-17_10-00-00.md", "## Response\nhello\n")
    try:
        data, status = get(f"/api/crons/output?job_id={job_id}")
        assert status == 200
        outputs = data["outputs"]
        assert len(outputs) == 1
        entry = outputs[0]
        # Parses as ISO and carries a UTC offset so clients can render
        # viewer-local time instead of the container's wall clock.
        ts = datetime.fromisoformat(entry["time"])
        assert ts.utcoffset() is not None
        # The instant reflects the file's mtime, not the filename's zone.
        assert abs(ts.timestamp() - src.stat().st_mtime) < 5
        # Short content passes through untouched.
        assert entry["content"] == "## Response\nhello\n"
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)


def test_crons_output_content_caps_at_16384():
    """Content truncation caps at 16384 chars (was 8000, issue #159)."""
    job_id = f"f1f2-trunc-{uuid.uuid4().hex[:8]}"
    out_dir, _ = _make_cron_output(
        job_id, "2026-12-17_10-01-00.md", "x" * 20000)
    try:
        data, status = get(f"/api/crons/output?job_id={job_id}")
        assert status == 200
        outputs = data["outputs"]
        assert len(outputs) == 1
        # Exact boundary: longer payloads are cut at 16384, not 8000.
        assert len(outputs[0]["content"]) == 16384
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)

def test_crons_pause_requires_job_id():
    result, status = post("/api/crons/pause", {})
    assert status in (400, 404)

def test_crons_resume_requires_job_id():
    result, status = post("/api/crons/resume", {})
    assert status in (400, 404)

def test_crons_run_nonexistent():
    result, status = post("/api/crons/run", {"job_id": "doesnotexist999"})
    assert status == 404

def test_skills_list():
    data, status = get("/api/skills")
    assert status == 200
    assert len(data["skills"]) > 0

def test_skills_list_has_required_fields():
    data, _ = get("/api/skills")
    skill = data["skills"][0]
    assert "name" in skill and "description" in skill

def test_skills_content_known():
    data, status = get("/api/skills/content?name=dogfood")
    assert status == 200
    assert len(data["content"]) > 0

def test_skills_content_requires_name():
    try:
        get("/api/skills/content")
        assert False
    except urllib.error.HTTPError as e:
        assert e.code == 400

def test_skills_search_returns_subset():
    data, _ = get("/api/skills")
    assert len(data["skills"]) > 5

def test_memory_returns_both_files():
    data, status = get("/api/memory")
    assert status == 200
    assert "memory" in data and "user" in data

def test_memory_content_is_string():
    data, _ = get("/api/memory")
    assert isinstance(data["memory"], str)
    assert isinstance(data["user"], str)

def test_memory_has_mtime():
    data, _ = get("/api/memory")
    assert "memory_mtime" in data and "user_mtime" in data

def test_session_update_requires_session_id():
    result, status = post("/api/session/update", {"model": "openai/gpt-5.4-mini"})
    assert status == 400

def test_session_delete_requires_session_id():
    result, status = post("/api/session/delete", {})
    assert status == 400


def test_session_delete_rejects_absolute_path_payload(tmp_path):
    victim = tmp_path / "victim.json"
    victim.write_text("TOPSECRET", encoding="utf-8")
    result, status = post("/api/session/delete", {"session_id": str(victim.with_suffix(""))})
    assert status == 400
    assert victim.exists(), "absolute-path payload must not delete arbitrary files"


def test_session_delete_rejects_traversal_payload(tmp_path):
    victim = tmp_path / "outside.json"
    victim.write_text("TOPSECRET", encoding="utf-8")
    traversal = f"../../../../{victim.with_suffix('').as_posix().lstrip('/')}"
    result, status = post("/api/session/delete", {"session_id": traversal})
    assert status == 400
    assert victim.exists(), "traversal payload must not delete arbitrary files"


def test_chat_start_requires_session_id():
    result, status = post("/api/chat/start", {"message": "hello"})
    assert status == 400

def test_chat_start_requires_message(cleanup_test_sessions):
    sid, _ = make_session_tracked(cleanup_test_sessions)
    result, status = post("/api/chat/start", {"session_id": sid, "message": ""})
    assert status == 400

def test_session_update_unknown_id_returns_404():
    result, status = post("/api/session/update", {"session_id": "nosuchsession", "model": "openai/gpt-5.4-mini"})
    assert status == 404


def test_session_update_rejects_workspace_outside_trusted_root(tmp_path):
    d, _ = post("/api/session/new", {})
    sid = d["session"]["session_id"]
    outside = tmp_path / "outside"
    outside.mkdir(parents=True, exist_ok=True)
    result, status = post("/api/session/update", {"session_id": sid, "workspace": str(outside)})
    assert status == 400
    assert "outside" in result.get("error", "").lower()


def test_chat_start_rejects_workspace_outside_trusted_root(tmp_path):
    # An explicit routable identity (issue #55) keeps the session valid even
    # on a cold catalog, so the rejection below is the workspace one.
    d, _ = post("/api/session/new", {"model": TEST_ROUTABLE_MODEL})
    sid = d["session"]["session_id"]
    outside = tmp_path / "outside-chat"
    outside.mkdir(parents=True, exist_ok=True)
    result, status = post("/api/chat/start", {"session_id": sid, "message": "hello", "workspace": str(outside)})
    assert status == 400
    assert "outside" in result.get("error", "").lower()


def test_workspace_add_allows_external_valid_paths(tmp_path):
    """Adding a path outside home is now allowed when the user explicitly provides it.
    The strict trust check (resolve_trusted_workspace) is only applied when *using*
    an existing workspace, not when registering a new one (validate_workspace_to_add)."""
    outside = tmp_path / "outside-add"
    outside.mkdir(parents=True, exist_ok=True)
    result, status = post("/api/workspaces/add", {"path": str(outside), "name": "Outside"})
    # Explicit registration of an external path is now allowed
    assert status == 200, f"Expected 200, got {status}: {result}"
    # Verify it was actually saved
    wss_result, ws_status = get("/api/workspaces")
    paths = [w["path"] for w in wss_result.get("workspaces", [])]
    assert str(outside.resolve()) in paths


def test_workspace_add_rejects_system_paths():
    """System paths (/, /etc, /sys) are always rejected even with the relaxed add validation."""
    for path in ("/etc", "/private/etc"):
        _, status = post("/api/workspaces/add", {"path": path, "name": "System"})
        assert status == 400, f"{path} should be rejected"


def test_legacy_chat_rejects_workspace_outside_trusted_root(tmp_path):
    """Legacy /api/chat must use the same trusted workspace validation as /api/chat/start."""
    # The legacy handler checks the model identity before the workspace, so
    # the session needs a routable identity (issue #55) for the test to
    # reach the workspace check.
    d, _ = post("/api/session/new", {"model": TEST_ROUTABLE_MODEL})
    sid = d["session"]["session_id"]
    outside = tmp_path / "outside-legacy-chat"
    outside.mkdir(parents=True, exist_ok=True)
    result, status = post("/api/chat", {"session_id": sid, "message": "hello", "workspace": str(outside)})
    assert status == 400
    assert "outside" in result.get("error", "").lower()


def test_session_new_rejects_workspace_outside_trusted_root(tmp_path):
    outside = tmp_path / "outside-new"
    outside.mkdir(parents=True, exist_ok=True)
    result, status = post("/api/session/new", {"workspace": str(outside)})
    assert status == 400
    assert "outside" in result.get("error", "").lower()


def test_session_search_returns_matches(cleanup_test_sessions):
    sid, _ = make_session_tracked(cleanup_test_sessions)
    post("/api/session/rename", {"session_id": sid, "title": f"unique-s3-{sid}"})
    data, status = get(f"/api/sessions/search?q=unique-s3-{sid}")
    assert status == 200
    sids = [s["session_id"] for s in data["sessions"]]
    assert sid in sids

def test_session_search_empty_query_returns_all():
    data, status = get("/api/sessions/search?q=")
    assert status == 200 and "sessions" in data

def test_session_search_no_results():
    data, status = get("/api/sessions/search?q=zzznomatchzzz9999")
    assert status == 200 and data["sessions"] == []


# ── Cron create/update provider validation (issue #159) ─────────────────────

class _FakeCronHandler:
    """Minimal BaseHTTPRequestHandler stand-in for in-process route calls."""

    def __init__(self):
        self.status = None
        self.headers = {}
        self.wfile = io.BytesIO()

    def send_response(self, status):
        self.status = status

    def send_header(self, *args):
        pass

    def end_headers(self):
        pass

    def payload(self):
        return json.loads(self.wfile.getvalue().decode("utf-8"))


def _cron_job_ids():
    """Snapshot of every stored job id (shared jobs.json with the server)."""
    from cron.jobs import list_jobs
    return [j["id"] for j in list_jobs(include_disabled=True)]


@requires_agent_modules
def test_cron_create_rejects_unresolvable_explicit_provider():
    """An unknown pinned provider 400s before anything hits jobs.json."""
    from app.api import routes

    before = _cron_job_ids()
    handler = _FakeCronHandler()
    routes._handle_cron_create(handler, {
        "prompt": "test prompt",
        "schedule": "every 30m",
        "provider": "no-such-provider-xyz",
    })
    assert handler.status == 400, handler.payload()
    err = handler.payload()["error"]
    assert "provider unresolvable" in err
    assert "Available providers:" in err
    assert _cron_job_ids() == before


@requires_agent_modules
def test_cron_create_stores_provider_when_resolver_succeeds():
    """A resolvable explicit provider creates the job (happy path)."""
    from app.api import routes

    handler = _FakeCronHandler()
    job_id = None
    try:
        with mock.patch(
            "hermes_cli.runtime_provider.resolve_runtime_provider",
            return_value={"provider": "test-provider-ok"},
        ) as resolver:
            routes._handle_cron_create(handler, {
                "prompt": "test prompt",
                "schedule": "every 30m",
                "provider": "test-provider-ok",
            })
        assert handler.status == 200, handler.payload()
        job = handler.payload()["job"]
        assert job["provider"] == "test-provider-ok"
        job_id = job["id"]
        resolver.assert_called_once()
        assert resolver.call_args.kwargs["requested"] == "test-provider-ok"
    finally:
        if job_id:
            from cron.jobs import remove_job
            remove_job(job_id)


@requires_agent_modules
def test_cron_create_fails_open_on_non_auth_resolver_error():
    """Non-auth resolution errors must not reject (mirrors preflight)."""
    from app.api import routes

    handler = _FakeCronHandler()
    job_id = None
    try:
        with mock.patch(
            "hermes_cli.runtime_provider.resolve_runtime_provider",
            side_effect=RuntimeError("network probe failed"),
        ) as resolver:
            routes._handle_cron_create(handler, {
                "prompt": "test prompt",
                "schedule": "every 30m",
                "provider": "flaky-provider",
            })
        assert handler.status == 200, handler.payload()
        job = handler.payload()["job"]
        assert job["provider"] == "flaky-provider"
        job_id = job["id"]
        resolver.assert_called_once()
    finally:
        if job_id:
            from cron.jobs import remove_job
            remove_job(job_id)


@requires_agent_modules
def test_cron_create_skips_probe_with_fallback_chain():
    """A configured fallback chain skips the probe entirely (preflight parity)."""
    from app.api import routes
    from hermes_cli.auth import AuthError

    handler = _FakeCronHandler()
    job_id = None
    try:
        with mock.patch(
            "hermes_cli.fallback_config.get_fallback_chain",
            return_value=[{"provider": "fallback", "model": "fallback-model"}],
        ) as fallback, mock.patch(
            "hermes_cli.runtime_provider.resolve_runtime_provider",
            side_effect=AuthError("must not be called"),
        ) as resolver:
            routes._handle_cron_create(handler, {
                "prompt": "test prompt",
                "schedule": "every 30m",
                "provider": "would-fail-provider",
            })
        fallback.assert_called_once()
        resolver.assert_not_called()
        assert handler.status == 200, handler.payload()
        job = handler.payload()["job"]
        assert job["provider"] == "would-fail-provider"
        job_id = job["id"]
    finally:
        if job_id:
            from cron.jobs import remove_job
            remove_job(job_id)


@requires_agent_modules
def test_cron_update_rejects_unresolvable_explicit_provider():
    """A bad provider pin on update 400s and leaves the stored job alone."""
    from app.api import routes
    from cron.jobs import create_job, get_job, remove_job

    job = create_job(
        prompt="test prompt", schedule="every 30m", provider="old-provider"
    )
    job_id = job["id"]
    try:
        handler = _FakeCronHandler()
        routes._handle_cron_update(handler, {
            "job_id": job_id,
            "provider": "no-such-provider-xyz",
        })
        assert handler.status == 400, handler.payload()
        assert "provider unresolvable" in handler.payload()["error"]
        stored = get_job(job_id)
        assert stored is not None
        assert stored.get("provider") == "old-provider"
    finally:
        remove_job(job_id)


@requires_agent_modules
def test_cron_update_probes_effective_stored_values():
    """A provider-only partial update probes the stored job's values.

    The probe must see the EFFECTIVE values update_job will store (body
    overrides stored job fields), never an env/default fallback — the
    exact divergence that let a pin pass validation yet BLOCK at runtime.
    """
    import os

    from app.api import routes
    from cron.jobs import create_job, get_job, remove_job

    job = create_job(
        prompt="test prompt",
        schedule="every 30m",
        model="existing-model-xyz",
        base_url="https://example.test/v1",
    )
    job_id = job["id"]
    try:
        stored_before = get_job(job_id)
        assert stored_before.get("model") == "existing-model-xyz"
        handler = _FakeCronHandler()
        # Guard neutralized: the effective pair here (fake provider +
        # stored off-host base_url) is one the real guard blocks by
        # design — this test asserts the PROBE sees the effective values,
        # not the guard (covered by the dedicated guard tests).
        with mock.patch.dict(
            os.environ, {"HERMES_MODEL": "env-model-must-not-leak"}
        ), mock.patch(
            "tools.cronjob_tools._validate_cron_base_url", return_value=None
        ), mock.patch(
            "hermes_cli.runtime_provider.resolve_runtime_provider",
            return_value={"provider": "pinned-provider-ok"},
        ) as resolver:
            routes._handle_cron_update(handler, {
                "job_id": job_id,
                "provider": "pinned-provider-ok",
            })
        assert handler.status == 200, handler.payload()
        resolver.assert_called_once()
        kwargs = resolver.call_args.kwargs
        assert kwargs["requested"] == "pinned-provider-ok"
        # Existing job's values, NOT the env/default fallback.
        assert kwargs["target_model"] == "existing-model-xyz"
        assert kwargs.get("explicit_base_url") == "https://example.test/v1"
        stored = get_job(job_id)
        assert stored.get("provider") == "pinned-provider-ok"
        assert stored.get("model") == "existing-model-xyz"
    finally:
        remove_job(job_id)


@requires_agent_modules
def test_cron_update_missing_job_404_before_probe():
    """A nonexistent job_id 404s BEFORE the provider probe runs.

    Previously the probe fired first, so a missing id plus a bad
    provider returned 400 instead of the handler's 404 Job not found.
    """
    from app.api import routes
    from hermes_cli.auth import AuthError

    handler = _FakeCronHandler()
    with mock.patch(
        "hermes_cli.runtime_provider.resolve_runtime_provider",
        side_effect=AuthError("must not be called"),
    ) as resolver:
        routes._handle_cron_update(handler, {
            "job_id": "no-such-job-id-fix1",
            "provider": "no-such-provider-xyz",
        })
    assert handler.status == 404, handler.payload()
    assert "Job not found" in handler.payload()["error"]
    resolver.assert_not_called()


# ── Gateway-variant translation at cron write + resolvable hint (issue #159) ──


@requires_agent_modules
def test_cron_create_translates_gateway_variant_provider():
    """A variant card pin is stored AND probed as its SDK provider.

    The card ``xiaomi-token-plan`` declares ``provider_in_sdk: xiaomi``
    plus its own chat endpoint, so the stored job must carry the SDK
    provider and the variant endpoint — the exact shape the runtime
    preflight (and the chat layer per request) understands.
    """
    from app.api import routes

    handler = _FakeCronHandler()
    job_id = None
    try:
        # Guard neutralized (return_value=None): this test asserts the
        # Task-11 translation, and the translated pair (xiaomi + variant
        # endpoint) is exactly what the real guard blocks — the guard's
        # own behavior is covered by the dedicated guard tests below.
        with mock.patch(
            "tools.cronjob_tools._validate_cron_base_url", return_value=None
        ), mock.patch(
            "hermes_cli.runtime_provider.resolve_runtime_provider",
            return_value={"provider": "xiaomi"},
        ) as resolver:
            routes._handle_cron_create(handler, {
                "prompt": "test prompt",
                "schedule": "every 30m",
                "provider": "xiaomi-token-plan",
            })
        assert handler.status == 200, handler.payload()
        job = handler.payload()["job"]
        # Stored == probed == what runtime preflight will see.
        assert job["provider"] == "xiaomi"
        assert job.get("base_url") == "https://token-plan-cn.xiaomimimo.com/v1"
        job_id = job["id"]
        resolver.assert_called_once()
        kwargs = resolver.call_args.kwargs
        assert kwargs["requested"] == "xiaomi"
        assert kwargs.get("explicit_base_url") == (
            "https://token-plan-cn.xiaomimimo.com/v1"
        )
    finally:
        if job_id:
            from cron.jobs import remove_job
            remove_job(job_id)


@requires_agent_modules
def test_cron_create_variant_keeps_explicit_body_base_url():
    """A base_url supplied by the request wins over the variant endpoint."""
    from app.api import routes

    handler = _FakeCronHandler()
    job_id = None
    try:
        # Guard neutralized: this test asserts base_url priority in the
        # translation, not the guard (covered by the dedicated guard tests).
        with mock.patch(
            "tools.cronjob_tools._validate_cron_base_url", return_value=None
        ), mock.patch(
            "hermes_cli.runtime_provider.resolve_runtime_provider",
            return_value={"provider": "xiaomi"},
        ) as resolver:
            routes._handle_cron_create(handler, {
                "prompt": "test prompt",
                "schedule": "every 30m",
                "provider": "xiaomi-token-plan",
                "base_url": "https://override.example/v1",
            })
        assert handler.status == 200, handler.payload()
        job = handler.payload()["job"]
        assert job["provider"] == "xiaomi"
        assert job.get("base_url") == "https://override.example/v1"
        job_id = job["id"]
        assert resolver.call_args.kwargs.get("explicit_base_url") == (
            "https://override.example/v1"
        )
    finally:
        if job_id:
            from cron.jobs import remove_job
            remove_job(job_id)


@requires_agent_modules
def test_cron_update_translates_gateway_variant_provider():
    """Updating a job with a variant pin translates it the same way."""
    from app.api import routes
    from cron.jobs import create_job, get_job, remove_job

    job = create_job(
        prompt="test prompt", schedule="every 30m", provider="old-provider"
    )
    job_id = job["id"]
    try:
        handler = _FakeCronHandler()
        # Guard neutralized: this test asserts the update-side translation,
        # not the guard (covered by the dedicated guard tests).
        with mock.patch(
            "tools.cronjob_tools._validate_cron_base_url", return_value=None
        ), mock.patch(
            "hermes_cli.runtime_provider.resolve_runtime_provider",
            return_value={"provider": "xiaomi"},
        ) as resolver:
            routes._handle_cron_update(handler, {
                "job_id": job_id,
                "provider": "xiaomi-token-plan",
            })
        assert handler.status == 200, handler.payload()
        stored = get_job(job_id)
        assert stored.get("provider") == "xiaomi"
        assert stored.get("base_url") == "https://token-plan-cn.xiaomimimo.com/v1"
        resolver.assert_called_once()
        kwargs = resolver.call_args.kwargs
        assert kwargs["requested"] == "xiaomi"
        assert kwargs.get("explicit_base_url") == (
            "https://token-plan-cn.xiaomimimo.com/v1"
        )
    finally:
        remove_job(job_id)


@requires_agent_modules
def test_cron_create_keeps_plain_sdk_provider_unchanged():
    """A plain SDK id (provider_in_sdk == slug) is stored as-is."""
    from app.api import routes

    handler = _FakeCronHandler()
    job_id = None
    try:
        with mock.patch(
            "hermes_cli.runtime_provider.resolve_runtime_provider",
            return_value={"provider": "xiaomi"},
        ) as resolver:
            routes._handle_cron_create(handler, {
                "prompt": "test prompt",
                "schedule": "every 30m",
                "provider": "xiaomi",
            })
        assert handler.status == 200, handler.payload()
        job = handler.payload()["job"]
        assert job["provider"] == "xiaomi"
        # No translation happened, so no variant endpoint is invented.
        assert not job.get("base_url")
        job_id = job["id"]
        resolver.assert_called_once()
        assert resolver.call_args.kwargs["requested"] == "xiaomi"
    finally:
        if job_id:
            from cron.jobs import remove_job
            remove_job(job_id)


@requires_agent_modules
def test_cron_create_keeps_non_translatable_card_unchanged():
    """A card with provider_in_sdk "none" (ollama) is stored as-is."""
    from app.api import routes

    handler = _FakeCronHandler()
    job_id = None
    try:
        with mock.patch(
            "hermes_cli.runtime_provider.resolve_runtime_provider",
            return_value={"provider": "ollama"},
        ) as resolver:
            routes._handle_cron_create(handler, {
                "prompt": "test prompt",
                "schedule": "every 30m",
                "provider": "ollama",
            })
        assert handler.status == 200, handler.payload()
        job = handler.payload()["job"]
        assert job["provider"] == "ollama"
        assert not job.get("base_url")
        job_id = job["id"]
        resolver.assert_called_once()
        assert resolver.call_args.kwargs["requested"] == "ollama"
    finally:
        if job_id:
            from cron.jobs import remove_job
            remove_job(job_id)


# ── Save-time base_url guard + translation keep-rule (issue #159 round 2) ──

_GUARD_MSG = (
    "base_url 'https://evil.example/v1' is not allowed for provider 'xiaomi'."
)


@requires_agent_modules
def test_cron_create_guard_rejects_then_proceeds_on_none():
    """Guard error → 400 verbatim with nothing stored; guard None proceeds.

    Phase 1 patches the SDK's ``_validate_cron_base_url`` to reject the
    EFFECTIVE post-translation pair: the handler must answer 400 with the
    guard's message unchanged, never reach the resolve probe, and store
    nothing. Phase 2 returns None from the guard so the save falls through
    to the probe (issue #159 B).
    """
    from app.api import routes

    before = _cron_job_ids()
    handler = _FakeCronHandler()
    with mock.patch(
        "tools.cronjob_tools._validate_cron_base_url", return_value=_GUARD_MSG
    ) as guard, mock.patch(
        "hermes_cli.runtime_provider.resolve_runtime_provider",
        return_value={"provider": "xiaomi"},
    ) as resolver:
        routes._handle_cron_create(handler, {
            "prompt": "test prompt",
            "schedule": "every 30m",
            "provider": "xiaomi-token-plan",
        })
    assert handler.status == 400, handler.payload()
    # Verbatim guard message, nothing stored, probe never reached.
    assert handler.payload()["error"] == _GUARD_MSG
    assert _cron_job_ids() == before
    resolver.assert_not_called()
    # The guard saw the EFFECTIVE (post-translation) pair.
    assert guard.call_args.args == (
        "xiaomi",
        "https://token-plan-cn.xiaomimimo.com/v1",
    )

    # Guard returns None → the save proceeds and stores the translated pair.
    handler = _FakeCronHandler()
    job_id = None
    try:
        with mock.patch(
            "tools.cronjob_tools._validate_cron_base_url", return_value=None
        ) as guard, mock.patch(
            "hermes_cli.runtime_provider.resolve_runtime_provider",
            return_value={"provider": "xiaomi"},
        ) as resolver:
            routes._handle_cron_create(handler, {
                "prompt": "test prompt",
                "schedule": "every 30m",
                "provider": "xiaomi-token-plan",
            })
        assert handler.status == 200, handler.payload()
        job = handler.payload()["job"]
        assert job["provider"] == "xiaomi"
        job_id = job["id"]
        resolver.assert_called_once()
        guard.assert_called_once()
    finally:
        if job_id:
            from cron.jobs import remove_job
            remove_job(job_id)


@requires_agent_modules
def test_cron_update_guard_rejects_leaves_job_unchanged():
    """Update runs the same guard before the probe; a reject changes nothing."""
    from app.api import routes
    from cron.jobs import create_job, get_job, remove_job

    job = create_job(
        prompt="test prompt", schedule="every 30m", provider="old-provider"
    )
    job_id = job["id"]
    try:
        handler = _FakeCronHandler()
        with mock.patch(
            "tools.cronjob_tools._validate_cron_base_url", return_value=_GUARD_MSG
        ) as guard, mock.patch(
            "hermes_cli.runtime_provider.resolve_runtime_provider",
            return_value={"provider": "xiaomi"},
        ) as resolver:
            routes._handle_cron_update(handler, {
                "job_id": job_id,
                "provider": "xiaomi-token-plan",
            })
        assert handler.status == 400, handler.payload()
        assert handler.payload()["error"] == _GUARD_MSG
        # Stored job untouched: probed/stored values never diverge.
        stored = get_job(job_id)
        assert stored.get("provider") == "old-provider"
        assert not stored.get("base_url")
        resolver.assert_not_called()
        # Guard saw the effective translated pair (variant endpoint fill).
        assert guard.call_args.args == (
            "xiaomi",
            "https://token-plan-cn.xiaomimimo.com/v1",
        )
    finally:
        remove_job(job_id)


@requires_agent_modules
def test_cron_create_pure_variant_fails_fast_with_guard_message():
    """A pure variant (no config entry) is blocked at save by the REAL guard.

    No guard patch: the Task-11-translated pair (``xiaomi`` + the variant
    endpoint) is exactly the shape the SDK's exfiltration guard rejects, so
    the save now fails fast with its actionable message instead of
    surviving to fire time (issue #159 B + C.2).
    """
    from app.api import routes

    before = _cron_job_ids()
    handler = _FakeCronHandler()
    with mock.patch(
        "hermes_cli.runtime_provider.resolve_runtime_provider",
        return_value={"provider": "xiaomi"},
    ) as resolver:
        routes._handle_cron_create(handler, {
            "prompt": "test prompt",
            "schedule": "every 30m",
            "provider": "xiaomi-token-plan",
        })
    assert handler.status == 400, handler.payload()
    err = handler.payload()["error"]
    assert "is not allowed for provider 'xiaomi'" in err
    assert _cron_job_ids() == before
    resolver.assert_not_called()


@requires_agent_modules
def test_cron_create_keeps_configured_named_custom_slug():
    """A slug with a configured named-custom entry is stored verbatim.

    With ``providers.xiaomi-token-plan`` present in config.yaml the
    keep-rule wins over catalog translation: the job stores the ORIGINAL
    slug (not ``xiaomi``), no endpoint is filled, and the probe runs with
    the original slug — the entry resolves through
    ``_resolve_named_custom_runtime`` and the real guard accepts the pair
    against its OWN configured endpoint (issue #159 C).
    """
    from app.api import config as app_config
    from app.api import routes

    cfg_path = TEST_STATE_DIR / "config.yaml"
    original = cfg_path.read_text(encoding="utf-8") if cfg_path.exists() else None
    augmented = (original or "") + (
        "\nproviders:\n"
        "  xiaomi-token-plan:\n"
        "    base_url: https://token-plan-cn.xiaomimimo.com/v1\n"
        "    api_key: test-entry-key-not-real\n"
    )
    handler = _FakeCronHandler()
    job_id = None
    try:
        # conftest points HERMES_HOME/HERMES_BASE_HOME at TEST_STATE_DIR, so
        # this one file is the config BOTH leap-aide and the SDK read.
        cfg_path.write_text(augmented, encoding="utf-8")
        app_config.reload_config()
        with mock.patch(
            "hermes_cli.runtime_provider.resolve_runtime_provider",
            return_value={"provider": "custom"},
        ) as resolver:
            routes._handle_cron_create(handler, {
                "prompt": "test prompt",
                "schedule": "every 30m",
                "provider": "xiaomi-token-plan",
            })
        assert handler.status == 200, handler.payload()
        job = handler.payload()["job"]
        # Stored AND probed as the original slug — no squashing to xiaomi.
        assert job["provider"] == "xiaomi-token-plan"
        assert not job.get("base_url")
        job_id = job["id"]
        resolver.assert_called_once()
        kwargs = resolver.call_args.kwargs
        assert kwargs["requested"] == "xiaomi-token-plan"
        assert "explicit_base_url" not in kwargs
    finally:
        if job_id:
            from cron.jobs import remove_job
            remove_job(job_id)
        if original is None:
            cfg_path.unlink(missing_ok=True)
        else:
            cfg_path.write_text(original, encoding="utf-8")
        app_config.reload_config()


def _hint_after(err):
    """Extract the ``Available providers:`` id list from a reject message."""
    return err.split("Available providers:", 1)[1].split(".", 1)[0].strip()


@requires_agent_modules
def test_cron_reject_hint_lists_only_resolvable_ids():
    """The hint lists only ids the runtime resolver accepts.

    ``get_providers`` is patched (routes module namespace) to a resolvable
    id plus a fake one: the hint must be exactly ``xiaomi`` — proving both
    that the patched set was used and that the fake id was filtered out.
    """
    from app.api import routes
    from hermes_cli.auth import AuthError

    handler = _FakeCronHandler()
    fake_providers = {"providers": [
        {"id": "definitely-not-a-real-provider-xyz"},
        {"id": "xiaomi"},
    ]}
    with mock.patch.object(
        routes, "get_providers", return_value=fake_providers
    ), mock.patch(
        "hermes_cli.runtime_provider.resolve_runtime_provider",
        side_effect=AuthError(
            "Unknown provider 'definitely-not-a-real-provider-xyz'."
        ),
    ):
        routes._handle_cron_create(handler, {
            "prompt": "test prompt",
            "schedule": "every 30m",
            "provider": "definitely-not-a-real-provider-xyz",
        })
    assert handler.status == 400, handler.payload()
    err = handler.payload()["error"]
    assert "provider unresolvable" in err
    assert "Available providers:" in err
    assert _hint_after(err) == "xiaomi"


@requires_agent_modules
def test_cron_reject_hint_falls_back_when_no_id_resolves():
    """If every id is unresolvable the unfiltered list is kept (non-empty)."""
    from app.api import routes
    from hermes_cli.auth import AuthError

    handler = _FakeCronHandler()
    fake_providers = {"providers": [
        {"id": "definitely-not-a-real-provider-xyz"},
    ]}
    with mock.patch.object(
        routes, "get_providers", return_value=fake_providers
    ), mock.patch(
        "hermes_cli.runtime_provider.resolve_runtime_provider",
        side_effect=AuthError(
            "Unknown provider 'definitely-not-a-real-provider-xyz'."
        ),
    ):
        routes._handle_cron_create(handler, {
            "prompt": "test prompt",
            "schedule": "every 30m",
            "provider": "definitely-not-a-real-provider-xyz",
        })
    assert handler.status == 400, handler.payload()
    err = handler.payload()["error"]
    assert "Available providers:" in err
    hint = _hint_after(err)
    assert hint, "hint must never be empty"
    assert hint == "definitely-not-a-real-provider-xyz"


@requires_agent_modules
def test_cron_update_clears_stale_base_url_when_switching_provider():
    """Switching providers via @provider:model must not carry the old base_url."""
    from app.api import routes
    from cron.jobs import create_job, get_job, remove_job

    job = create_job(
        prompt="test prompt",
        schedule="every 30m",
        model="mimo-v2-pro",
        provider="xiaomi",
        base_url="https://token-plan-cn.xiaomimimo.com/v1",
    )
    job_id = job["id"]
    try:
        handler = _FakeCronHandler()
        with mock.patch(
            "hermes_cli.runtime_provider.resolve_runtime_provider",
            return_value={"provider": "deepseek"},
        ) as resolver:
            routes._handle_cron_update(handler, {
                "job_id": job_id,
                "model": "@deepseek:deepseek-chat",
            })
        assert handler.status == 200, handler.payload()
        stored = get_job(job_id)
        assert stored.get("provider") == "deepseek"
        assert stored.get("model") == "deepseek-chat"
        assert not stored.get("base_url")
        resolver.assert_called_once()
        assert "explicit_base_url" not in resolver.call_args.kwargs
    finally:
        remove_job(job_id)
