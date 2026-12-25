"""全仓零依赖自动化回归测试（覆盖 2 个 Starter 与 3 个生产防坑 Snippet，含脏输入与并发）。

运行方式：
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import importlib.util
import sys
import unittest
from collections.abc import AsyncIterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "starters" / "01-rag-hybrid-acl"))
sys.path.insert(0, str(ROOT / "starters" / "02-agent-hitl-idempotent"))
sys.path.insert(0, str(ROOT / "snippets"))

_rag_demo_spec = importlib.util.spec_from_file_location(
    "rag_starter_demo",
    ROOT / "starters" / "01-rag-hybrid-acl" / "demo.py",
)
assert _rag_demo_spec is not None and _rag_demo_spec.loader is not None
_rag_demo = importlib.util.module_from_spec(_rag_demo_spec)
_rag_demo_spec.loader.exec_module(_rag_demo)
EVAL_CASES = _rag_demo.EVAL_CASES
SAMPLE_CHUNKS = _rag_demo.SAMPLE_CHUNKS

from prompt_cache_budget import apply_cache_breakpoints, count_cache_breakpoints
from rag_engine import HybridACLRagEngine
from sse_cancel_and_truncation import StreamEvent, relay_stream_with_guard
from tool_idempotency_guard import ToolIdempotencyGuard
from workflow import IdempotentApprovalWorkflow


class TestRagHybridACL(unittest.TestCase):
    """验证 Starter 01 的混合检索、SQL 权限硬隔离与脏输入行为。"""

    def setUp(self) -> None:
        self.engine = HybridACLRagEngine()
        self.engine.ingest(SAMPLE_CHUNKS)

    def tearDown(self) -> None:
        self.engine.close()

    def test_exact_code_recall_and_grouped_eval(self) -> None:
        summary = self.engine.evaluate(EVAL_CASES, top_k=3)
        self.assertEqual(summary.in_domain_hit_at_k, summary.in_domain_total)
        self.assertGreaterEqual(summary.in_domain_mrr, 0.8)
        self.assertEqual(summary.out_of_domain_refused, summary.out_of_domain_total)
        self.assertEqual(summary.acl_leaked_chunks, 0)

    def test_sql_acl_blocks_cross_tenant_and_injection_strings(self) -> None:
        # 即使构造 SQL 注入风格知识库名，参数化查询仍应 0 命中且不报错
        hits = self.engine.search(
            "核心大客户年度协议底价",
            allowed_kbs=("kb_public' OR '1'='1",),
            mode="hybrid",
        )
        self.assertEqual(hits, [])
        ans = self.engine.answer("核心大客户年度协议底价", allowed_kbs=("kb_public",))
        self.assertIn("未在当前账号有权限访问的知识库中找到相关依据", ans)

    def test_dirty_inputs_do_not_crash(self) -> None:
        self.assertEqual(self.engine.search("   ", ("kb_public",)), [])
        self.assertEqual(self.engine.search("ERR-4092", ()), [])
        self.assertEqual(self.engine.search("ERR-4092", ("kb_public",), top_k=0), [])
        with self.assertRaises(ValueError):
            self.engine.search("ERR-4092", ("kb_public",), mode="unknown")


class TestAgentHitlIdempotent(unittest.TestCase):
    """验证 Starter 02 的审批暂停、并发幂等、篡改拦截与过期证据拒单。"""

    def setUp(self) -> None:
        self.wf = IdempotentApprovalWorkflow()
        self.wf.seed_inventory("GPU-H20", stock=10)

    def tearDown(self) -> None:
        self.wf.close()

    def test_pause_before_write_and_reject_leaves_zero_side_effects(self) -> None:
        paused = self.wf.start_purchase("GPU-H20", 2, "alice", "req-reject-1")
        self.assertEqual(paused.status, "waiting_approval")
        self.assertEqual(len(self.wf.list_orders()), 0)
        self.assertEqual(self.wf.get_inventory("GPU-H20")[0], 10)

        rejected = self.wf.resume_approval(paused.thread_id, approved=False)
        self.assertEqual(rejected.status, "rejected")
        self.assertEqual(len(self.wf.list_orders()), 0)
        self.assertEqual(self.wf.get_inventory("GPU-H20")[0], 10)

    def test_concurrent_retries_only_deduct_once_and_block_tampered_payload(self) -> None:
        paused = self.wf.start_purchase("GPU-H20", 2, "alice", "req-race-1")
        committed = self.wf.resume_approval(paused.thread_id, approved=True)
        self.assertEqual(committed.status, "committed")
        self.assertFalse(committed.replayed)

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            futs = [
                pool.submit(
                    self.wf.submit_approved_with_key,
                    "req-race-1",
                    "GPU-H20",
                    2,
                    "alice",
                )
                for _ in range(8)
            ]
            results = [f.result() for f in futs]

        self.assertTrue(all(r.replayed and r.order_id == committed.order_id for r in results))
        self.assertEqual(len(self.wf.list_orders()), 1)
        self.assertEqual(self.wf.get_inventory("GPU-H20")[0], 8)

        with self.assertRaises(ValueError):
            self.wf.submit_approved_with_key("req-race-1", "GPU-H20", 5, "alice")

    def test_stale_inventory_snapshot_aborts_resume(self) -> None:
        paused = self.wf.start_purchase("GPU-H20", 3, "bob", "req-stale-1")
        self.wf.mutate_inventory_externally("GPU-H20", delta=-1)
        res = self.wf.resume_approval(paused.thread_id, approved=True)
        self.assertEqual(res.status, "aborted_stale")
        self.assertEqual(len(self.wf.list_orders()), 0)
        self.assertEqual(self.wf.get_inventory("GPU-H20")[0], 9)

    def test_dirty_inputs_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.wf.start_purchase("GPU-H20", 0, "alice", "req-zero")
        with self.assertRaises(ValueError):
            self.wf.start_purchase("GPU-H20", 1, "alice", "   ")
        with self.assertRaises(ValueError):
            self.wf.start_purchase("GPU-H20", 99, "alice", "req-over")


class TestProductionSnippets(unittest.TestCase):
    """验证 3 个生产防坑代码片段的核心不变量与异常边界。"""

    def test_sse_truncation_preserved_and_cancel_closes_upstream(self) -> None:
        async def run_truncation() -> tuple[str, str | None, bool]:
            closed = False

            async def gen() -> AsyncIterator[StreamEvent]:
                nonlocal closed
                try:
                    yield StreamEvent(delta="Order ")
                    yield StreamEvent(delta="42")
                    yield StreamEvent(delta="", done=True, finish_reason="length")
                finally:
                    closed = True

            events = [ev async for ev in relay_stream_with_guard(gen())]
            return "".join(e.delta for e in events), events[-1].finish_reason, closed

        text, reason, closed = asyncio.run(run_truncation())
        self.assertEqual(text, "Order 42")
        self.assertEqual(reason, "length")
        self.assertTrue(closed)

        async def run_cancel() -> bool:
            closed = False

            async def slow_gen() -> AsyncIterator[StreamEvent]:
                nonlocal closed
                try:
                    yield StreamEvent(delta="chunk-1")
                    await asyncio.sleep(5)
                    yield StreamEvent(delta="chunk-2")
                finally:
                    closed = True

            stream = relay_stream_with_guard(slow_gen())
            first = await anext(stream)
            self.assertEqual(first.delta, "chunk-1")
            await stream.aclose()
            return closed

        self.assertTrue(asyncio.run(run_cancel()))

    def test_tool_idempotency_guard_drains_once_and_prevents_double_run(self) -> None:
        guard = ToolIdempotencyGuard()
        guard.enqueue({"id": "call-A", "name": "reserve"})
        first_batch = guard.drain_pending()
        second_batch = guard.drain_pending()
        self.assertEqual(len(first_batch), 1)
        self.assertEqual(second_batch, [])

        calls = 0

        def side_effect(p: dict[str, int]) -> int:
            nonlocal calls
            calls += 1
            return p["qty"] * 10

        r1 = guard.execute_once("k-1", {"qty": 2}, side_effect)
        r2 = guard.execute_once("k-1", {"qty": 2}, side_effect)
        self.assertEqual(calls, 1)
        self.assertFalse(r1.replayed)
        self.assertTrue(r2.replayed)
        self.assertEqual(r2.value, 20)
        with self.assertRaises(ValueError):
            guard.execute_once("k-1", {"qty": 3}, side_effect)

    def test_prompt_cache_budget_handles_overflow_and_preexisting_markers(self) -> None:
        base = {
            "system": [{"type": "text", "text": "sys"}],
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "a"},
                        {"type": "text", "text": "b"},
                        {"type": "text", "text": "c"},
                    ],
                }
            ],
            "tools": [{"name": "search"}],
        }
        patched = apply_cache_breakpoints(base, max_breakpoints=4)
        self.assertEqual(count_cache_breakpoints(patched), 4)
        # 原请求体不应被原地修改
        self.assertEqual(count_cache_breakpoints(base), 0)

        # 外部已提前打满 5 个标记时，应自动裁剪回 4 个，避免触发 HTTP 400
        pre_marked = {
            "system": [{"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}],
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "a", "cache_control": {"type": "ephemeral"}},
                        {"type": "text", "text": "b", "cache_control": {"type": "ephemeral"}},
                        {"type": "text", "text": "c", "cache_control": {"type": "ephemeral"}},
                    ],
                }
            ],
            "tools": [{"name": "search", "cache_control": {"type": "ephemeral"}}],
        }
        trimmed = apply_cache_breakpoints(pre_marked, max_breakpoints=4)
        self.assertEqual(count_cache_breakpoints(trimmed), 4)


if __name__ == "__main__":
    unittest.main()
