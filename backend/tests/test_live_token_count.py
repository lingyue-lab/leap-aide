"""
Tests for the live token count carried by the `metering` SSE event (#20).

The provider's exact usage is only available on the final stream chunk, so
the live count is an ESTIMATE computed from the turn's accumulated text with
the Hermes Agent SDK's own estimator.

The payload contract is asserted against the module-level builder that the
live emitter calls, not against the emitter's source text: a scope or
ordering bug inside the streaming closure must be able to fail these tests.
"""
import ast
import inspect
import sys
import unittest

import app.api.streaming as streaming
from app.api.streaming import _build_metering_payload, _estimate_turn_tokens
from tests.conftest import requires_agent_modules


class TestEstimateTurnTokens(unittest.TestCase):
    """_estimate_turn_tokens() must reuse the SDK estimator, not a homegrown one."""

    @requires_agent_modules
    def test_ascii_text_uses_four_chars_per_token(self):
        # 27 ASCII chars -> (27 + 3) // 4 == 7 tokens (SDK estimator semantics).
        self.assertEqual(_estimate_turn_tokens("a" * 27), 7)

    @requires_agent_modules
    def test_cjk_text_counts_one_token_per_character(self):
        # CJK is token-dense: one token per character, NOT one per four.
        # "中文测试文本" is 6 characters -> 6 tokens (6 // 4 would be 2).
        self.assertEqual(_estimate_turn_tokens("中文测试文本"), 6)

    @requires_agent_modules
    def test_mixed_text_is_dense_plus_sparse(self):
        # 4 CJK (dense) + 8 ASCII (sparse) -> 4 + (8 + 3) // 4 == 6
        self.assertEqual(_estimate_turn_tokens("中文字符" + "x" * 8), 6)

    def test_empty_text_is_zero(self):
        # Empty text short-circuits before the SDK import, so this holds
        # whether or not the SDK is present.
        self.assertEqual(_estimate_turn_tokens(""), 0)


class TestSdkAbsentFallback(unittest.TestCase):
    """The documented fallback when the SDK is not importable.

    `sys.modules[<name>] = None` makes `import <name>` raise ImportError, which
    is how CPython reports a module that is known to be unavailable.  This
    exercises the degraded path a contributor without the SDK checkout hits.
    """

    def setUp(self):
        self._saved = sys.modules.get("agent.model_metadata", "<absent>")
        sys.modules["agent.model_metadata"] = None

    def tearDown(self):
        if self._saved == "<absent>":
            sys.modules.pop("agent.model_metadata", None)
        else:
            sys.modules["agent.model_metadata"] = self._saved

    def test_falls_back_to_the_ascii_rule(self):
        self.assertEqual(_estimate_turn_tokens("a" * 27), 7)
        self.assertEqual(_estimate_turn_tokens(""), 0)

    def test_cjk_degrades_to_the_ascii_rule_when_the_sdk_is_absent(self):
        # Documented degradation: 6 Chinese characters through (n + 3) // 4.
        self.assertEqual(_estimate_turn_tokens("中文测试文本"), 2)


class TestMeteringPayloadBuilder(unittest.TestCase):
    """The builder is the single place the counts enter a `metering` payload."""

    def test_adds_both_counts_read_from_the_turn_accumulators(self):
        streaming.STREAM_PARTIAL_TEXT["sid-builder-test"] = "hello turn text"
        try:
            payload = _build_metering_payload(
                {"tps": 1.0}, "sid-builder-test", "some reasoning"
            )
        finally:
            streaming.STREAM_PARTIAL_TEXT.pop("sid-builder-test", None)

        # output_tokens is the turn's completion estimate: body + reasoning.
        self.assertEqual(
            payload["output_tokens"],
            _estimate_turn_tokens("hello turn text")
            + _estimate_turn_tokens("some reasoning"),
        )
        self.assertEqual(
            payload["reasoning_tokens"], _estimate_turn_tokens("some reasoning")
        )
        # Existing stats pass through untouched.
        self.assertEqual(payload["tps"], 1.0)

    def test_reasoning_only_turn_still_reports_output_tokens(self):
        """C1: the badge must be non-zero during the reasoning phase.

        `on_reasoning` never writes to ``STREAM_PARTIAL_TEXT``, so a
        body-only ``output_tokens`` was zero for the entire reasoning phase —
        exactly when the collapsed card is the only visible progress.
        """
        streaming.STREAM_PARTIAL_TEXT["sid-reasoning-only"] = ""
        reasoning = "step by step internal monologue"
        try:
            payload = _build_metering_payload(
                {}, "sid-reasoning-only", reasoning
            )
        finally:
            streaming.STREAM_PARTIAL_TEXT.pop("sid-reasoning-only", None)

        self.assertGreater(payload["output_tokens"], 0)
        self.assertEqual(
            payload["output_tokens"], _estimate_turn_tokens(reasoning)
        )
        self.assertEqual(
            payload["reasoning_tokens"], _estimate_turn_tokens(reasoning)
        )

    def test_output_tokens_never_drops_below_reasoning_tokens(self):
        """The sum-of-two-estimates choice keeps this invariant."""
        streaming.STREAM_PARTIAL_TEXT["sid-invariant"] = "ab"
        try:
            payload = _build_metering_payload(
                {}, "sid-invariant", "a much longer reasoning trace"
            )
        finally:
            streaming.STREAM_PARTIAL_TEXT.pop("sid-invariant", None)

        self.assertGreaterEqual(
            payload["output_tokens"], payload["reasoning_tokens"]
        )

    def test_missing_stream_id_contributes_zero(self):
        payload = _build_metering_payload({}, "no-such-stream", "")
        self.assertEqual(payload["output_tokens"], 0)
        self.assertEqual(payload["reasoning_tokens"], 0)


class _ScopeWalker(ast.NodeVisitor):
    """Base visitor that tracks the innermost enclosing function name.

    ``ast.walk`` cannot attribute a node to its innermost function: it
    descends into nested functions, so a node inside a child would be
    credited to the parent as well.  This matters here because
    ``_run_agent_streaming`` nests both ``_metering_ticker`` and
    ``_emit_metering``, so a naive search for "the first metering put"
    finds the ticker's call, not the post-done one.
    """

    def __init__(self):
        self._scope = []

    def visit_FunctionDef(self, node):
        self._scope.append(node.name)
        self.generic_visit(node)
        self._scope.pop()

    @property
    def scope(self):
        return self._scope[-1] if self._scope else None


class MeteringPuts(_ScopeWalker):
    """Collect every put('metering', <payload>) with its innermost function."""

    def __init__(self):
        super().__init__()
        self.hits = []  # [(innermost function name, payload node)]

    def visit_Call(self, node):
        func = node.func
        if (
            isinstance(func, ast.Name)
            and func.id == "put"
            and len(node.args) >= 2
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "metering"
        ):
            self.hits.append((self.scope, node.args[1]))
        self.generic_visit(node)


class BuilderCalls(_ScopeWalker):
    """Collect calls to the payload builder with their innermost function."""

    def __init__(self, name):
        super().__init__()
        self.name = name
        self.hits = []  # [(innermost function name, call node)]

    def visit_Call(self, node):
        if isinstance(node.func, ast.Name) and node.func.id == self.name:
            self.hits.append((self.scope, node))
        self.generic_visit(node)


class CountWrites(_ScopeWalker):
    """Collect every write to a count key, with its innermost function.

    Covers the two spellings that mutate an existing dict: subscript
    assignment and ``d.update(key=...)``.  A count literal inside a dict
    *display* is not collected here, because ``done.usage`` legitimately
    builds ``{'output_tokens': ...}`` from the provider's exact usage — that
    case is instead covered where it matters, by scanning the metering
    payload expressions in
    ``test_ticker_and_post_done_payloads_mention_no_counts``.
    """

    def __init__(self, keys):
        super().__init__()
        self.keys = set(keys)
        self.hits = []  # [(innermost function name, key)]

    def _record(self, key):
        self.hits.append((self.scope, key))

    def visit_Assign(self, node):
        for target in node.targets:
            if (
                isinstance(target, ast.Subscript)
                and isinstance(target.slice, ast.Constant)
                and target.slice.value in self.keys
            ):
                self._record(target.slice.value)
        self.generic_visit(node)

    def visit_Call(self, node):
        if isinstance(node.func, ast.Attribute) and node.func.attr == "update":
            for kw in node.keywords:
                if kw.arg in self.keys:
                    self._record(kw.arg)
            # ``d.update({'k': 1})`` is as idiomatic as the keyword form above.
            for arg in node.args:
                for key in count_keys_mentioned(arg, self.keys):
                    self._record(key)
        self.generic_visit(node)


def count_keys_mentioned(node, keys):
    """Count keys appearing anywhere in an expression.

    Covers both spellings a count can take inside a payload expression: a
    string literal in a dict display (``{**stats, 'output_tokens': 1}``) and
    a keyword argument (``dict(stats, output_tokens=1)``).
    """
    found = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            if sub.value in keys:
                found.add(sub.value)
        elif isinstance(sub, ast.keyword) and sub.arg in keys:
            found.add(sub.arg)
    return found


class TestMeteringEmitSites(unittest.TestCase):
    """Exactly one metering payload carries the counts: the live one.

    Asserted structurally from the module AST rather than by substring, so
    that each of these regressions fails a test:

    - counts built in another scope (moved into ``on_token``)
    - counts computed after the event was emitted
    - counts added to the ticker's or the post-done payload
    - counts added inline, bypassing the builder

    and so that legitimate alternatives (assigning the payload to a local
    first, a defensive ``dict(stats)`` copy) still pass.
    """

    BUILDER = "_build_metering_payload"
    COUNT_KEYS = ("output_tokens", "reasoning_tokens")
    NON_LIVE_SCOPES = ("_metering_ticker", "_run_agent_streaming")

    def setUp(self):
        self.tree = ast.parse(inspect.getsource(streaming))
        self.puts = MeteringPuts()
        self.puts.visit(self.tree)
        self.builder_calls = BuilderCalls(self.BUILDER)
        self.builder_calls.visit(self.tree)
        self.count_writes = CountWrites(self.COUNT_KEYS)
        self.count_writes.visit(self.tree)
        self.funcs = {
            n.name: n for n in ast.walk(self.tree) if isinstance(n, ast.FunctionDef)
        }

    def _payload_for(self, scope_name):
        """The payload expression of the metering put inside ``scope_name``."""
        matches = [payload for scope, payload in self.puts.hits
                   if scope == scope_name]
        self.assertEqual(
            len(matches), 1,
            f"expected exactly one metering emit in {scope_name}, got "
            f"{len(matches)} (all scopes: {[s for s, _ in self.puts.hits]})",
        )
        return matches[0]

    def test_three_metering_emitters_exist_one_per_scope(self):
        self.assertEqual(
            sorted(scope for scope, _ in self.puts.hits),
            ["_emit_metering", "_metering_ticker", "_run_agent_streaming"],
        )

    def test_the_live_emitter_emits_a_payload_derived_from_the_builder(self):
        payload = self._payload_for("_emit_metering")

        if (
            isinstance(payload, ast.Call)
            and isinstance(payload.func, ast.Name)
            and payload.func.id == self.BUILDER
        ):
            return  # computed inline as the argument: runs before the emit

        # Otherwise it must be a name assigned from the builder BEFORE the emit.
        self.assertIsInstance(
            payload, ast.Name, "metering payload must come from the builder"
        )
        put_line = min(
            node.lineno
            for node in ast.walk(self.funcs["_emit_metering"])
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "put"
        )
        for node in ast.walk(self.funcs["_emit_metering"]):
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id == self.BUILDER
            ):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == payload.id:
                        self.assertLess(
                            node.lineno,
                            put_line,
                            "counts must be computed before the event is emitted",
                        )
                        return
        self.fail("metering payload must be derived from the builder")

    def test_only_the_live_emitter_calls_the_builder(self):
        self.assertEqual(
            sorted({scope for scope, _ in self.builder_calls.hits}),
            ["_emit_metering"],
            "the estimated counts must be built in _emit_metering and nowhere else",
        )

    def test_ticker_and_post_done_payloads_mention_no_counts(self):
        """The "must NOT be there" half of the contract.

        The 1 Hz ticker and the post-``done`` snapshot exist for the TPS
        label only, and the frontend relies on those payloads omitting the
        counts (it keeps the last known value).  Any count key appearing in
        the payload expression fails — including a dict display such as
        ``{**stats, 'output_tokens': 1}``, which adding a count inline would
        look like.
        """
        for scope in self.NON_LIVE_SCOPES:
            with self.subTest(scope=scope):
                payload = self._payload_for(scope)
                self.assertEqual(
                    count_keys_mentioned(payload, self.COUNT_KEYS),
                    set(),
                    f"{scope} must not put token counts on its metering payload",
                )

    def test_counts_are_only_written_by_the_builder(self):
        """Guards injecting a count anywhere else, however it is spelled.

        Key-name based, not reachability based: it says "only the metering
        payload builder writes these key names".  That is deliberate — the
        contract is about the metering payload, and a static test cannot
        follow a value into an arbitrary payload.  A consequence worth
        knowing: a provider-usage dict elsewhere that mutates the same key
        names would also trip this, so such code should build its own dict
        literal (``done.usage`` already does) rather than mutating in place.
        """
        self.assertEqual(
            sorted({scope for scope, _ in self.count_writes.hits}),
            [self.BUILDER],
            "output_tokens / reasoning_tokens may only be written by the "
            "metering payload builder; a provider-usage dict that reuses "
            "these key names should build its own literal instead of "
            "mutating an existing dict",
        )


if __name__ == "__main__":
    unittest.main()
