"""全仓零依赖自动化回归测试（覆盖 2 个 Starter、在线客户端与 6 个防坑 Snippet 的真实反例）。

运行方式：
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import importlib.util
import io
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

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

from context_hysteresis_compact import (
    SUMMARY_PREFIX,
    compact_with_hysteresis,
    group_atomic_turns,
)
from llm_client import OpenAICompatibleClient
from prompt_cache_budget import apply_cache_breakpoints, count_cache_breakpoints
from rag_citation_verifier import (
    DEFAULT_REFUSAL_TEXT,
    EvidenceChunk,
    split_sentences_safe,
    verify_draft_citations,
)
from rag_engine import DocumentChunk, HybridACLRagEngine
from rag_rrf_rerank_guard import (
    FusedCandidate,
    ScoredChunk,
    fuse_rrf_with_thresholds,
    normalize_rerank_scores,
    rerank_with_fallback,
)
from sse_cancel_and_truncation import StreamEvent, relay_stream_with_guard
from tool_idempotency_guard import ToolIdempotencyGuard
from workflow import IdempotentApprovalWorkflow


def _count_cache_control_independently(obj: Any) -> int:
    """独立于被测实现的递归计数器，避免测试和实现共用漏算逻辑形成假绿。"""
    if isinstance(obj, dict):
        own = 1 if "cache_control" in obj else 0
        return own + sum(_count_cache_control_independently(v) for v in obj.values())
    if isinstance(obj, list):
        return sum(_count_cache_control_independently(item) for item in obj)
    return 0


class TestRagHybridACL(unittest.TestCase):
    """验证 Starter 01 的混合检索、SQL 权限硬隔离、原子回滚与在线客户端校验。"""

    def setUp(self) -> None:
        self.engine = HybridACLRagEngine()
        self.engine.ingest(SAMPLE_CHUNKS)

    def tearDown(self) -> None:
        self.engine.close()

    def test_exact_code_recall_and_grouped_eval(self) -> None:
        summary = self.engine.evaluate(EVAL_CASES, top_k=3)
        self.assertEqual(summary.in_domain_hit_at_k, summary.in_domain_total)
        self.assertGreaterEqual(summary.in_domain_mrr, 0.8)
        self.assertEqual(summary.out_of_domain_empty_retrieval, summary.out_of_domain_total)
        self.assertEqual(summary.acl_leaked_queries, 0)
        self.assertEqual(summary.acl_leaked_chunks, 0)

    def test_sql_acl_blocks_injection_and_rejects_bare_string_kbs(self) -> None:
        hits = self.engine.search(
            "核心大客户年度协议底价",
            allowed_kbs=("kb_public' OR '1'='1",),
            mode="hybrid",
        )
        self.assertEqual(hits, [])
        ans = self.engine.answer("核心大客户年度协议底价", allowed_kbs=("kb_public",))
        self.assertIn("未在当前账号有权限访问的知识库中找到相关依据", ans)

        # 防止误传普通字符串 "xy" 或首尾含空白的知识库 ID 破坏权限边界
        self.engine.ingest([DocumentChunk("sec-x", "x", "机密", "alpha secret")])
        with self.assertRaises(TypeError):
            self.engine.search("alpha", "xy")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            self.engine.ingest([DocumentChunk("sec-ws", " x ", "机密", "beta")])
        with self.assertRaises(ValueError):
            self.engine.search("alpha", (" x ",))

    def test_bm25_mode_skips_embedding_calls(self) -> None:
        class _FailEmbedClient(OpenAICompatibleClient):
            def embed(self, text: str) -> list[float]:
                raise AssertionError(f"BM25 模式不应发起向量请求: {text}")

        engine = HybridACLRagEngine(client=None)
        try:
            engine.ingest(SAMPLE_CHUNKS)
            engine.client = _FailEmbedClient(api_key="dummy-key")
            hits = engine.search("ERR-4092", ("kb_public",), mode="bm25")
            self.assertEqual(hits[0].chunk.chunk_id, "pub-01")
        finally:
            engine.close()

    def test_ingest_failure_rolls_back_atomically(self) -> None:
        engine = HybridACLRagEngine()
        try:
            # 第一行正常写入后，第二行触发 SQLite NOT NULL 约束失败，验证整批事务真正回滚
            bad_chunks = [
                DocumentChunk("d-1", "kb_a", "标题", "内容"),
                DocumentChunk("d-2", "kb_a", None, "内容"),  # type: ignore[arg-type]
            ]
            with self.assertRaises(sqlite3.IntegrityError):
                engine.ingest(bad_chunks)
            self.assertFalse(engine.conn.in_transaction)
            self.assertEqual(engine.conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0], 0)
        finally:
            engine.close()

    def test_dirty_inputs_do_not_crash(self) -> None:
        self.assertEqual(self.engine.search("   ", ("kb_public",)), [])
        self.assertEqual(self.engine.search("ERR-4092", ()), [])
        self.assertEqual(self.engine.search("ERR-4092", ("kb_public",), top_k=0), [])
        with self.assertRaises(ValueError):
            self.engine.search("ERR-4092", ("kb_public",), mode="unknown")

    def test_online_client_rejects_malformed_responses_and_flags_truncation(self) -> None:
        client = OpenAICompatibleClient(api_key="test-key")

        def mock_resp(payload: object) -> io.BytesIO:
            return io.BytesIO(json.dumps(payload).encode("utf-8"))

        with (
            patch(
                "urllib.request.urlopen",
                return_value=mock_resp({"choices": [{"message": {"content": None}}]}),
            ),
            self.assertRaises(ValueError),
        ):
            client.chat("sys", "hi")

        with (
            patch("urllib.request.urlopen", return_value=mock_resp({"choices": [{}]})),
            self.assertRaises(TypeError),
        ):
            client.chat("sys", "hi")

        with (
            patch(
                "urllib.request.urlopen",
                return_value=mock_resp({"data": [{"embedding": []}]}),
            ),
            self.assertRaises(ValueError),
        ):
            client.embed("hello")

        with (
            patch(
                "urllib.request.urlopen",
                return_value=mock_resp(
                    {"choices": [{"finish_reason": "length", "message": {"content": "半截回答"}}]}
                ),
            ),
        ):
            out = client.chat("sys", "hi")
            self.assertIn("半截回答", out)
            self.assertIn("finish_reason=length", out)

        with (
            patch(
                "urllib.request.urlopen",
                return_value=mock_resp(
                    {"choices": [{"finish_reason": 123, "message": {"content": "partial"}}]}
                ),
            ),
            self.assertRaises(TypeError),
        ):
            client.chat("sys", "hi")

        # 校验认证头通过 unredirected_hdrs 挂载，防止跨域 302 重定向转发密钥
        captured_reqs: list[Any] = []

        def capture_urlopen(req: Any, timeout: float = 0.0) -> io.BytesIO:
            captured_reqs.append(req)
            return mock_resp({"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]})

        with patch("urllib.request.urlopen", side_effect=capture_urlopen):
            self.assertEqual(client.chat("sys", "hi"), "ok")
        self.assertIn("Authorization", captured_reqs[0].unredirected_hdrs)
        self.assertNotIn("Authorization", captured_reqs[0].headers)


class TestAgentHitlIdempotent(unittest.TestCase):
    """验证 Starter 02 的审批终态、双连接并发、检查点防覆盖与文件库重启恢复。"""

    def setUp(self) -> None:
        self.wf = IdempotentApprovalWorkflow()
        self.wf.seed_inventory("GPU-H20", stock=10)

    def tearDown(self) -> None:
        self.wf.close()

    def test_terminal_states_and_checkpoint_overwrite_are_enforced(self) -> None:
        paused = self.wf.start_purchase("GPU-H20", 1, "alice", "req-ov-1", thread_id="thr-fixed")
        # 禁止用不同参数覆盖已有待审检查点
        with self.assertRaises(ValueError):
            self.wf.start_purchase("GPU-H20", 4, "alice", "req-ov-1", thread_id="thr-fixed")

        # 已驳回单据不可再审批通过
        rejected = self.wf.resume_approval(paused.thread_id, approved=False)
        self.assertEqual(rejected.status, "rejected")
        with self.assertRaises(ValueError):
            self.wf.resume_approval(paused.thread_id, approved=True)
        self.assertEqual(len(self.wf.list_orders()), 0)

        # 已提交订单不可改为驳回
        p2 = self.wf.start_purchase("GPU-H20", 2, "alice", "req-commit-1")
        c2 = self.wf.resume_approval(p2.thread_id, approved=True)
        self.assertEqual(c2.status, "committed")
        with self.assertRaises(ValueError):
            self.wf.resume_approval(p2.thread_id, approved=False)

        # 重放查询接口严禁绕过审批直接下单
        with self.assertRaises(LookupError):
            self.wf.replay_order_by_key("never-approved", "GPU-H20", 1, "eve")

    def test_concurrent_first_commit_only_deducts_once(self) -> None:
        paused = self.wf.start_purchase("GPU-H20", 2, "alice", "req-race-1")
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(self.wf.resume_approval, paused.thread_id, True) for _ in range(8)]
            results = [f.result() for f in futs]

        fresh = [r for r in results if not r.replayed]
        replayed = [r for r in results if r.replayed]
        self.assertEqual(len(fresh), 1)
        self.assertEqual(len(replayed), 7)
        self.assertTrue(all(r.order_id == fresh[0].order_id for r in results))
        self.assertEqual(len(self.wf.list_orders()), 1)
        self.assertEqual(self.wf.get_inventory("GPU-H20")[0], 8)

        with self.assertRaises(ValueError):
            self.wf.replay_order_by_key("req-race-1", "GPU-H20", 5, "alice")

    def test_two_separate_connections_cannot_double_order_on_same_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_file = str(Path(tmpdir) / "shared.db")
            wf_a = IdempotentApprovalWorkflow(db_file)
            wf_b = IdempotentApprovalWorkflow(db_file)
            try:
                wf_a.seed_inventory("GPU-H20", stock=10)
                p_a = wf_a.start_purchase("GPU-H20", 2, "alice", "req-conn-a")
                p_b = wf_b.start_purchase("GPU-H20", 2, "bob", "req-conn-b")

                # 用 Barrier(2) 让两个独立 SQLite 连接在同一时刻并发提交，验证恰好 1 笔成功、1 笔过期中止
                barrier = threading.Barrier(2, timeout=3.0)

                def run_resume(wf: IdempotentApprovalWorkflow, tid: str) -> Any:
                    barrier.wait()
                    return wf.resume_approval(tid, approved=True)

                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    fa = pool.submit(run_resume, wf_a, p_a.thread_id)
                    fb = pool.submit(run_resume, wf_b, p_b.thread_id)
                    statuses = {fa.result().status, fb.result().status}

                self.assertEqual(statuses, {"committed", "aborted_stale"})
                self.assertEqual(len(wf_a.list_orders()), 1)
                self.assertEqual(wf_a.get_inventory("GPU-H20"), (8, 2))
            finally:
                wf_a.close()
                wf_b.close()

    def test_overwrite_inventory_bumps_version_and_strict_types_rejected(self) -> None:
        paused = self.wf.start_purchase("GPU-H20", 2, "alice", "req-ov-ver")
        # 覆盖库存必须递增版本号，不能把旧版本重设回 v1 令过期审批重新生效
        self.wf.seed_inventory("GPU-H20", stock=7, overwrite=True)
        res = self.wf.resume_approval(paused.thread_id, approved=True)
        self.assertEqual(res.status, "aborted_stale")
        self.assertEqual(self.wf.get_inventory("GPU-H20"), (7, 2))

        with self.assertRaises(TypeError):
            self.wf.resume_approval(paused.thread_id, "false")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            self.wf.start_purchase("GPU-H20", 1.9, "alice", "req-float")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            self.wf.start_purchase("GPU-H20", True, "alice", "req-bool")  # type: ignore[arg-type]

    def test_file_db_restart_recovery_preserves_checkpoint_and_inventory(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_file = str(Path(tmpdir) / "recover.db")
            wf1 = IdempotentApprovalWorkflow(db_file)
            wf1.seed_inventory("GPU-H20", stock=10)
            paused = wf1.start_purchase("GPU-H20", 3, "carol", "req-restart-1")
            wf1.close()

            # 模拟服务重启：重新打开同一文件库并调用默认 seed_inventory，不应冲掉状态
            wf2 = IdempotentApprovalWorkflow(db_file)
            try:
                wf2.seed_inventory("GPU-H20", stock=10)
                committed = wf2.resume_approval(paused.thread_id, approved=True)
                self.assertEqual(committed.status, "committed")
                self.assertEqual(wf2.get_inventory("GPU-H20"), (7, 2))
            finally:
                wf2.close()

    def test_max_steps_and_dirty_inputs_enforced(self) -> None:
        tight_wf = IdempotentApprovalWorkflow(max_steps=1)
        try:
            tight_wf.seed_inventory("GPU-H20", stock=10)
            with self.assertRaises(RuntimeError):
                tight_wf.start_purchase("GPU-H20", 1, "alice", "req-step-limit")
        finally:
            tight_wf.close()

        with self.assertRaises(ValueError):
            self.wf.start_purchase("GPU-H20", 0, "alice", "req-zero")
        with self.assertRaises(ValueError):
            self.wf.start_purchase("GPU-H20", 1, "alice", "   ")
        with self.assertRaises(ValueError):
            self.wf.start_purchase("GPU-H20", 99, "alice", "req-over")


class TestProductionSnippets(unittest.TestCase):
    """验证 3 个生产防坑代码片段在真实反例下的核心不变量。"""

    def test_sse_truncation_and_real_task_cancel_during_cleanup(self) -> None:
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

        # 反例：在上游异步清理等待期间对消费任务调用 task.cancel()，既要完成清理又绝不能吞掉取消
        async def run_cancel_during_cleanup() -> tuple[bool, bool]:
            cleanup_started = asyncio.Event()
            allow_cleanup_finish = asyncio.Event()
            upstream_closed = False

            async def upstream_gen() -> AsyncIterator[StreamEvent]:
                nonlocal upstream_closed
                try:
                    yield StreamEvent(delta="part-1")
                    yield StreamEvent(delta="", done=True, finish_reason="stop")
                finally:
                    cleanup_started.set()
                    await allow_cleanup_finish.wait()
                    upstream_closed = True

            async def consumer() -> list[StreamEvent]:
                return [ev async for ev in relay_stream_with_guard(upstream_gen())]

            task = asyncio.create_task(consumer())
            await cleanup_started.wait()
            task.cancel()
            await asyncio.sleep(0)
            allow_cleanup_finish.set()
            try:
                await task
            except asyncio.CancelledError:
                pass
            return task.cancelled(), upstream_closed

        was_cancelled, upstream_closed = asyncio.run(run_cancel_during_cleanup())
        self.assertTrue(was_cancelled)
        self.assertTrue(upstream_closed)

        # 反例 2：收到外部取消后，即使上游清理自身抛出 RuntimeError，也必须优先传播取消异常
        async def run_cancel_with_failing_cleanup() -> bool:
            cleanup_started = asyncio.Event()
            allow_fail = asyncio.Event()

            async def failing_upstream() -> AsyncIterator[StreamEvent]:
                try:
                    yield StreamEvent(delta="part-1")
                    yield StreamEvent(delta="", done=True, finish_reason="stop")
                finally:
                    cleanup_started.set()
                    await allow_fail.wait()
                    raise RuntimeError("close failed")

            async def consumer() -> list[StreamEvent]:
                return [ev async for ev in relay_stream_with_guard(failing_upstream())]

            task = asyncio.create_task(consumer())
            await cleanup_started.wait()
            task.cancel()
            await asyncio.sleep(0)
            allow_fail.set()
            try:
                await task
            except asyncio.CancelledError:
                pass
            return task.cancelled()

        self.assertTrue(asyncio.run(run_cancel_with_failing_cleanup()))

    def test_tool_guard_reentrant_parallel_and_error_recovery(self) -> None:
        guard = ToolIdempotencyGuard()
        guard.enqueue({"id": "call-A", "name": "reserve"})
        self.assertEqual(len(guard.drain_pending()), 1)
        self.assertEqual(guard.drain_pending(), [])

        # 反例 1：回调内重入操作队列方法，绝不能死锁
        res_reentrant = guard.execute_once("re-1", {"id": "call-B"}, lambda p: (guard.enqueue(p), "ok")[1])
        self.assertEqual(res_reentrant.value, "ok")
        self.assertEqual(len(guard.drain_pending()), 1)

        # 反例 2：两个无关幂等键必须能真正并行执行（Barrier(2) 若被串行锁阻塞会超时失败）
        barrier = threading.Barrier(2, timeout=2.0)

        def parallel_action(p: dict[str, str]) -> str:
            barrier.wait()
            return p["tag"]

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(guard.execute_once, "par-1", {"tag": "A"}, parallel_action)
            f2 = pool.submit(guard.execute_once, "par-2", {"tag": "B"}, parallel_action)
            self.assertEqual({f1.result().value, f2.result().value}, {"A", "B"})

        # 反例 3：首次执行抛异常后不应污染键，后续重试可成功
        with self.assertRaises(RuntimeError):
            guard.execute_once("err-1", {"x": 1}, lambda _: (_ for _ in ()).throw(RuntimeError("boom")))
        recovered = guard.execute_once("err-1", {"x": 1}, lambda p: p["x"] + 1)
        self.assertFalse(recovered.replayed)
        self.assertEqual(recovered.value, 2)

        # 反例 4：同线程对同一幂等键递归重入应直接报错而非永久死锁
        with self.assertRaises(RuntimeError):
            guard.execute_once(
                "self-rec",
                {"x": 1},
                lambda p: guard.execute_once("self-rec", p, lambda _: 0),
            )

        # 反例 5：双线程交叉等待对方持有键时应直接报错，避免 AB-BA 死锁
        cross_barrier = threading.Barrier(2, timeout=2.0)

        def cross_a(_: dict[str, str]) -> str:
            cross_barrier.wait()
            return str(guard.execute_once("cross-b", {"k": "b"}, lambda _: "b").value)

        def cross_b(_: dict[str, str]) -> str:
            cross_barrier.wait()
            return str(guard.execute_once("cross-a", {"k": "a"}, lambda _: "a").value)

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            fa = pool.submit(guard.execute_once, "cross-a", {"k": "a"}, cross_a)
            fb = pool.submit(guard.execute_once, "cross-b", {"k": "b"}, cross_b)
            errors = 0
            for fut in (fa, fb):
                try:
                    fut.result(timeout=3.0)
                except RuntimeError:
                    errors += 1
            self.assertGreaterEqual(errors, 1)

    def test_prompt_cache_budget_counts_all_tools_independently(self) -> None:
        # 反例：第一个工具已带标记、第二个工具未标记 + 3 个消息块，旧实现漏算会输出 5 个断点
        payload = {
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
            "tools": [
                {"name": "tool_1", "cache_control": {"type": "ephemeral"}},
                {"name": "tool_2"},
            ],
        }
        patched = apply_cache_breakpoints(payload, max_breakpoints=4)
        self.assertEqual(_count_cache_control_independently(patched), 4)
        self.assertEqual(count_cache_breakpoints(patched), 4)
        self.assertEqual(_count_cache_control_independently(payload), 1)

        # 外部在所有位置（含前置工具）共提前写了 5 个标记时，必须裁剪到严格 <= 4
        overflow_payload = {
            "system": [{"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}],
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "a", "cache_control": {"type": "ephemeral"}},
                        {"type": "text", "text": "b", "cache_control": {"type": "ephemeral"}},
                    ],
                }
            ],
            "tools": [
                {"name": "tool_1", "cache_control": {"type": "ephemeral"}},
                {"name": "tool_2", "cache_control": {"type": "ephemeral"}},
            ],
        }
        trimmed = apply_cache_breakpoints(overflow_payload, max_breakpoints=4)
        self.assertEqual(_count_cache_control_independently(trimmed), 4)
        self.assertEqual(count_cache_breakpoints(trimmed), 4)

        # 顶层自动缓存标记也占用 1 个预算，新增后总数仍须严格 <= 4
        auto_cache_payload = {
            "cache_control": {"type": "ephemeral"},
            "system": [
                {"type": "text", "text": "s1"},
                {"type": "text", "text": "s2"},
                {"type": "text", "text": "s3"},
                {"type": "text", "text": "s4"},
            ],
        }
        auto_patched = apply_cache_breakpoints(auto_cache_payload, max_breakpoints=4)
        self.assertEqual(_count_cache_control_independently(auto_patched), 4)
        self.assertEqual(count_cache_breakpoints(auto_patched), 4)

        # 反例：列表中 5 个元素共享同一 dict 引用时，去别名后仍须严格 <= 4 且不污染原对象
        shared_block = {"type": "text", "text": "shared"}
        aliased_payload = {"messages": [{"role": "user", "content": [shared_block] * 5}]}
        aliased_patched = apply_cache_breakpoints(aliased_payload, max_breakpoints=4)
        self.assertEqual(_count_cache_control_independently(aliased_patched), 4)
        self.assertEqual(count_cache_breakpoints(aliased_patched), 4)
        self.assertNotIn("cache_control", shared_block)

        # 反例：thinking / redacted_thinking 不可缓存块在新增断点时应被跳过
        thinking_payload = {
            "messages": [
                {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "internal"},
                        {"type": "redacted_thinking", "data": "secret"},
                        {"type": "text", "text": "visible answer"},
                    ],
                }
            ]
        }
        thinking_patched = apply_cache_breakpoints(thinking_payload, max_breakpoints=4)
        blocks = thinking_patched["messages"][0]["content"]
        self.assertNotIn("cache_control", blocks[0])
        self.assertNotIn("cache_control", blocks[1])
        self.assertIn("cache_control", blocks[2])

        # 反例：tool_result 嵌套 content 块内已有 cache_control，且另含无效 None，总数仍须严格 <= 4 且外层不重复打标
        nested_payload = {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "t1",
                            "content": [
                                {"type": "text", "text": "res", "cache_control": {"type": "ephemeral"}},
                            ],
                        },
                        {"type": "text", "text": "a", "cache_control": None},
                        {"type": "text", "text": "b"},
                        {"type": "text", "text": "c"},
                    ],
                }
            ],
            "tools": [{"name": "fn"}],
        }
        nested_patched = apply_cache_breakpoints(nested_payload, max_breakpoints=4)
        self.assertEqual(_count_cache_control_independently(nested_patched), 4)
        self.assertEqual(count_cache_breakpoints(nested_patched), 4)
        self.assertNotIn("cache_control", nested_patched["messages"][0]["content"][0])

        # 反例：仅含 1 个内部已打标 tool_result 时，外层不重复占名额；空文本/空白文本块跳过不打标
        empty_and_nested_payload = {
            "messages": [
                {
                    "role": "assistant",
                    "content": [
                        {"type": "text", "text": ""},
                        {"type": "text", "text": "   "},
                        {"type": "tool_use", "id": "u1", "name": "f", "input": {}},
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "u1",
                            "content": [
                                {"type": "text", "text": "ok", "cache_control": {"type": "ephemeral"}},
                            ],
                        }
                    ],
                },
            ]
        }
        en_patched = apply_cache_breakpoints(empty_and_nested_payload, max_breakpoints=4)
        asst_blocks = en_patched["messages"][0]["content"]
        self.assertNotIn("cache_control", asst_blocks[0])
        self.assertNotIn("cache_control", asst_blocks[1])
        self.assertIn("cache_control", asst_blocks[2])
        self.assertNotIn("cache_control", en_patched["messages"][1]["content"][0])
        self.assertEqual(_count_cache_control_independently(en_patched), 2)
        self.assertEqual(count_cache_breakpoints(en_patched), 2)

        # 反例：按 Anthropic 顺序（tools -> system -> messages），仅 1 个名额落消息末尾；超限优先保顶层与消息
        order_payload = {
            "tools": [{"name": "fn"}],
            "system": [{"type": "text", "text": "sys"}],
            "messages": [{"role": "user", "content": [{"type": "text", "text": "last"}]}],
        }
        single_patched = apply_cache_breakpoints(order_payload, max_breakpoints=1)
        self.assertIn("cache_control", single_patched["messages"][0]["content"][0])
        self.assertNotIn("cache_control", single_patched["tools"][0])

        trim_order_payload = {
            "cache_control": {"type": "ephemeral"},
            "tools": [
                {"name": "t1", "cache_control": {"type": "ephemeral"}},
                {"name": "t2", "cache_control": {"type": "ephemeral"}},
            ],
            "system": [{"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": [{"type": "text", "text": "m", "cache_control": {"type": "ephemeral"}}]}],
        }
        trim_order_patched = apply_cache_breakpoints(trim_order_payload, max_breakpoints=4)
        self.assertEqual(_count_cache_control_independently(trim_order_patched), 4)
        self.assertNotIn("cache_control", trim_order_patched["tools"][0])
        self.assertIn("cache_control", trim_order_patched)
        self.assertIn("cache_control", trim_order_patched["messages"][0]["content"][0])

    def test_context_hysteresis_compact_protects_tool_pairs_and_budget(self) -> None:
        def counter(msgs: list[dict[str, Any]]) -> int:
            return sum(len(str(m.get("content", ""))) + 20 for m in msgs)

        sys_msgs = [{"role": "system", "content": "sys"}]
        # 反例 1：孤立 tool 回执与缺失回执均须报错
        with self.assertRaises(ValueError):
            group_atomic_turns([{"role": "tool", "tool_call_id": "t1", "content": "orphan"}])
        with self.assertRaises(ValueError):
            group_atomic_turns(
                [
                    {"role": "assistant", "content": "", "tool_calls": [{"id": "t1"}, {"id": "t2"}]},
                    {"role": "tool", "tool_call_id": "t1", "content": "only one"},
                ]
            )

        # 反例 2：并行回执乱序到达仍正确归入同一原子组
        groups = group_atomic_turns(
            [
                {"role": "assistant", "content": "", "tool_calls": [{"id": "a"}, {"id": "b"}]},
                {"role": "tool", "tool_call_id": "b", "content": "rb"},
                {"role": "tool", "tool_call_id": "a", "content": "ra"},
            ]
        )
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]), 3)

        # 反例 3：跨列表边界（assistant 在 history，tool 在 current_turn）不拆断
        cross_out = compact_with_hysteresis(
            sys_msgs,
            [
                {"role": "user", "content": "U" * 200},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "cx"}]},
            ],
            [{"role": "tool", "tool_call_id": "cx", "content": "ok"}],
            max_tokens=300,
            token_counter=counter,
            summarizer=lambda _: "简短摘要",
        )
        self.assertLessEqual(counter(cross_out), 300)
        self.assertTrue(cross_out[1]["content"].startswith(SUMMARY_PREFIX))
        self.assertEqual(len(group_atomic_turns(cross_out[1:])), 2)

        # 反例 4：空摘要或超长摘要必须显式抛错，禁止静默丢弃历史
        long_hist = [
            {"role": "user", "content": "A" * 160},
            {"role": "assistant", "content": "B" * 160},
        ]
        with self.assertRaises(RuntimeError):
            compact_with_hysteresis(
                sys_msgs,
                long_hist,
                [{"role": "user", "content": "q"}],
                max_tokens=260,
                token_counter=counter,
                summarizer=lambda _: "",
            )
        with self.assertRaises(RuntimeError):
            compact_with_hysteresis(
                sys_msgs,
                long_hist,
                [{"role": "user", "content": "q"}],
                max_tokens=260,
                token_counter=counter,
                summarizer=lambda _: "Z" * 400,
            )

        # 反例 5：摘要体积计入低水位防抖，避免折叠后总长仍 >= high_limit 退化为连续每轮折叠
        raw_len = lambda msgs: sum(len(str(m.get("content", ""))) for m in msgs)
        summarize_calls = 0

        def medium_summarizer(dropped: list[dict[str, Any]]) -> str:
            nonlocal summarize_calls
            summarize_calls += 1
            return "M" * 300

        hysteresis_out = compact_with_hysteresis(
            [{"role": "system", "content": "S" * 100}],
            [{"role": "user", "content": "H" * 100} for _ in range(6)],
            [{"role": "user", "content": "C" * 100}],
            max_tokens=1000,
            high_ratio=0.80,
            low_ratio=0.50,
            token_counter=raw_len,
            summarizer=medium_summarizer,
        )
        self.assertLess(raw_len(hysteresis_out), 800)
        self.assertLessEqual(summarize_calls, 2)

        # 反例 6：摘要适中时精准压回 <= low_limit 且保留最新历史组
        exact_low_out = compact_with_hysteresis(
            [{"role": "system", "content": "S" * 100}],
            [{"role": "user", "content": f"H{i}" + "x" * 98} for i in range(6)],
            [{"role": "user", "content": "C" * 100}],
            max_tokens=1000,
            high_ratio=0.80,
            low_ratio=0.50,
            token_counter=raw_len,
            summarizer=lambda _: "M" * 180,
        )
        self.assertLessEqual(raw_len(exact_low_out), 500)
        self.assertTrue(any(str(m.get("content", "")).startswith("H5") for m in exact_low_out))

    def test_rag_rrf_rerank_guard_scale_cap_and_fallback(self) -> None:
        # 反例 1：双路均低于阈值不进入 RRF；跨路冲突 kb_id 或正文版本均显式报错；拒绝裸字符串授权
        bm25 = [
            ScoredChunk("pub-01", "kb_public", "错误码 ERR-4092 处理指南", 3.5),
            ScoredChunk("pub-low", "kb_public", "低分噪声", 0.2),
            ScoredChunk("fin-01", "kb_finance", "大客户 62 折", 4.0),
        ]
        vec = [
            ScoredChunk("pub-02", "kb_public", "发票税号校验规则", 0.72),
            ScoredChunk("pub-01", "kb_public", "错误码 ERR-4092 处理指南", 0.61),
            ScoredChunk("pub-low", "kb_public", "低分噪声", 0.12),
        ]
        fused = fuse_rrf_with_thresholds(bm25, vec, allowed_kbs=("kb_public",), top_k=5)
        self.assertEqual([c.chunk_id for c in fused], ["pub-01", "pub-02"])

        with self.assertRaises(TypeError):
            fuse_rrf_with_thresholds(bm25, vec, allowed_kbs="kb_public")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            fuse_rrf_with_thresholds(
                [ScoredChunk("dup-1", "kb_a", "a", 2.0)],
                [ScoredChunk("dup-1", "kb_b", "b", 0.8)],
                allowed_kbs=("kb_a", "kb_b"),
            )
        # 异步索引更新期间同 ID 携带不同版本正文，即便向量新版低于 0.22 门槛也必须报错防旧版静默进入
        with self.assertRaises(ValueError):
            fuse_rrf_with_thresholds(
                [ScoredChunk("ver-1", "kb_a", "旧版限流 2000", 3.0)],
                [ScoredChunk("ver-1", "kb_a", "新版限流 5000", 0.21)],
                allowed_kbs=("kb_a",),
            )
        with self.assertRaises(ValueError):
            fuse_rrf_with_thresholds([ScoredChunk("nan-1", "kb_a", "a", float("nan"))], [], allowed_kbs=("kb_a",))

        # 反例 2：全精度 RRF 排序在进入重排阶段后依然不丢失精度（含平批 [0.5, 0.5] 与 rerank_weight=0）
        bm25_tie = [ScoredChunk(f"b-{i:02d}", "kb_a", f"txt-{i}", 100.0 - i) for i in range(1, 30)]
        bm25_tie[0] = ScoredChunk("cand-z", "kb_a", "shared-z", 100.0)   # rank 1
        bm25_tie[1] = ScoredChunk("cand-a", "kb_a", "shared-a", 99.0)    # rank 2
        vec_tie = [ScoredChunk(f"v-{i:02d}", "kb_a", f"vtxt-{i}", 1.0 - i * 0.01) for i in range(1, 30)]
        vec_tie[25] = ScoredChunk("cand-a", "kb_a", "shared-a", 1.0 - 26 * 0.01)  # rank 26 -> 0.02775694
        vec_tie[27] = ScoredChunk("cand-z", "kb_a", "shared-z", 1.0 - 28 * 0.01)  # rank 28 -> 0.02775708
        precise_fused = fuse_rrf_with_thresholds(
            bm25_tie, vec_tie, allowed_kbs=("kb_a",), min_bm25_score=0.0, min_vector_score=0.0, top_k=2
        )
        self.assertEqual([c.chunk_id for c in precise_fused], ["cand-z", "cand-a"])
        flat_reranked = rerank_with_fallback("q", precise_fused, lambda _q, _d: [0.5, 0.5], top_k=2)
        self.assertEqual([c.chunk_id for c in flat_reranked], ["cand-z", "cand-a"])
        zero_weight = rerank_with_fallback("q", precise_fused, lambda _q, _d: [0.5, 0.5], top_k=2, rerank_weight=0.0)
        self.assertEqual([c.chunk_id for c in zero_weight], ["cand-z", "cand-a"])

        # 反例 3：范围感知归一化——已校准 [0, 1] 保留原值；极端大浮点 [-1e308, 1e308] 不溢出 NaN；
        #         未显式声明 calibrated=True 时禁止启用绝对重排下限过滤（防 logits 落入 [0,1] 被误判校准）
        self.assertEqual(normalize_rerank_scores([0.15, 0.25]), [0.15, 0.25])
        self.assertEqual(normalize_rerank_scores([-4.0, 1.0, 6.0]), [0.0, 0.5, 1.0])
        self.assertEqual(normalize_rerank_scores([-1e308, 1e308]), [0.0, 1.0])
        flat_neg = normalize_rerank_scores([-5.0, -5.0])
        self.assertTrue(all(0.0 < s < 0.02 for s in flat_neg))
        flat_pos = normalize_rerank_scores([5.0, 5.0])
        self.assertTrue(all(0.98 < s < 1.0 for s in flat_pos))
        with self.assertRaises(ValueError):
            normalize_rerank_scores([0.2, float("inf")])

        with self.assertRaises(ValueError):
            rerank_with_fallback("q", fused, lambda _q, _d: [0.2, 0.4], top_k=2, min_calibrated_rerank_score=0.5)

        extreme_reranked = rerank_with_fallback("q", fused, lambda _q, _d: [-1e308, 1e308], top_k=2)
        self.assertTrue(all(r.rerank_applied and r.final_score == r.final_score for r in extreme_reranked))
        # 显式声明 calibrated=True 后可按绝对门槛过滤；若校准器返回越界值则触发降级
        calibrated_filtered = rerank_with_fallback(
            "q",
            fused,
            lambda _q, _d: [0.12, 0.85],
            top_k=2,
            reranker_scores_calibrated=True,
            min_calibrated_rerank_score=0.5,
        )
        self.assertEqual([r.chunk_id for r in calibrated_filtered], ["pub-02"])
        bad_calibrated = rerank_with_fallback(
            "q",
            fused,
            lambda _q, _d: [0.2, 1.5],
            top_k=2,
            reranker_scores_calibrated=True,
            min_calibrated_rerank_score=0.5,
        )
        self.assertFalse(bad_calibrated[0].rerank_applied)
        self.assertIn("out_of_unit_range", bad_calibrated[0].fallback_reason or "")

        # 反例 4：超 64 条硬封顶；异常/长度失配/NaN/超时降级回退完整 RRF 列表（含 top_k > 64）
        large_pool = [
            FusedCandidate(f"c-{i:03d}", "kb_public", f"doc {i}", round(1.0 / (61 + i), 6), round(1.0 / (61 + i), 6))
            for i in range(80)
        ]
        batch_sizes: list[int] = []

        def _provider(_q: str, docs: list[str]) -> list[float]:
            batch_sizes.append(len(docs))
            return [-2.0 + 0.1 * i for i in range(len(docs))]

        reranked = rerank_with_fallback("q", large_pool, _provider, top_k=3, provider_max_docs=64)
        self.assertEqual(batch_sizes, [64])
        self.assertTrue(all(r.rerank_applied for r in reranked))
        self.assertEqual(reranked[0].chunk_id, "c-063")

        timeout_large = rerank_with_fallback(
            "q",
            large_pool,
            lambda _q, _d: (_ for _ in ()).throw(TimeoutError("upstream timeout")),
            top_k=75,
            provider_max_docs=64,
        )
        self.assertEqual(len(timeout_large), 75)
        self.assertIn("TimeoutError", timeout_large[0].fallback_reason or "")

        bad_len = rerank_with_fallback("q", fused, lambda _q, _d: [0.9], top_k=2)
        self.assertEqual([r.chunk_id for r in bad_len], ["pub-01", "pub-02"])
        self.assertIn("length_mismatch", bad_len[0].fallback_reason or "")

        bad_nan = rerank_with_fallback("q", fused, lambda _q, _d: [0.9, float("nan")], top_k=2)
        self.assertEqual([r.chunk_id for r in bad_nan], ["pub-01", "pub-02"])
        self.assertFalse(bad_nan[0].rerank_applied)

    def test_rag_citation_verifier_protects_dots_and_blocks_hallucinations(self) -> None:
        evidence = [
            EvidenceChunk(
                chunk_id="p.1",
                kb_id="kb_public",
                content=(
                    "按gateway-spec.md（版本 1.2.3 / v0.8.0）：错误码 ERR-4092 / HTTP-400（等级 P30），"
                    "时限 15-25 分钟内重传，默认限流 2000 req/s，超时 300ms，召回率 99.36%，"
                    "比例 62％，差值 -16.5，折扣上限 620 元，详见 https://example.org。"
                ),
                is_live=True,
            ),
            EvidenceChunk(
                chunk_id="fin-01",
                kb_id="kb_finance",
                content="核心客户协议底价 62 折。",
                is_live=True,
            ),
            EvidenceChunk(
                chunk_id="stale-01",
                kb_id="kb_public",
                content="已作废旧规：默认限流 1000 req/s。",
                is_live=False,
            ),
        ]

        # 反例 1：URL 后接中文句号与角标、紧邻中文文件名、带点角标 [p.1]、列表前缀与伪造占位符均无残留不误切
        self.assertEqual(split_sentences_safe("见 https://example.org。[p.1]"), ["见 https://example.org。[p.1]"])
        self.assertEqual(split_sentences_safe("按gateway-spec.md执行。[p.1]"), ["按gateway-spec.md执行。[p.1]"])
        self.assertEqual(split_sentences_safe("默认 15[p.1]。"), ["默认 15[p.1]。"])
        self.assertEqual(split_sentences_safe("1. 时限 15 分钟。[p.1]"), ["1. 时限 15 分钟。[p.1]"])
        self.assertEqual(
            split_sentences_safe("第一句。[p.1] v0.8.0 是当前版本。[p.1]"),
            ["第一句。[p.1]", "v0.8.0 是当前版本。[p.1]"],
        )
        self.assertEqual(split_sentences_safe("\x00DOT9\x00"), ["\x00DOT9\x00"])

        ok_res = verify_draft_citations(
            "1. 见 https://example.org。[p.1]\n"
            "按gateway-spec.md（1.2.3 / v0.8.0）：ERR-4092 时限 15-25 分钟，限流 2,000 req/s，超时 300ms，比例 62%，差值 -16.5。[p.1]",
            evidence,
            allowed_kbs=("kb_public",),
        )
        self.assertTrue(ok_res.passed)
        self.assertEqual(ok_res.action, "accept")

        # 反例 2：句末点号数字(5000.[p.1])、无字母多段版本(9.8.7)、区间右端(15-90)、全角％裸数字(62％->62)、
        #         多段错误码(API-ERR-9999)、四位整数、带单位、版本前缀、错误码内数字与负数反转均被拦死
        for tampered in (
            "限流 5000.[p.1]",
            "版本 9.8.7。[p.1]",
            "时限 15-90 分钟。[p.1]",
            "金额 62 元。[p.1]",
            "错误码 API-ERR-9999。[p.1]",
            "默认限流 5000 req/s。[p.1]",
            "默认限流 5,000 req/s。[p.1]",
            "接口超时 900ms。[p.1]",
            "当前版本为 v0.8。[p.1]",
            "审批额度为 30。[p.1]",
            "ERR-4092 需在 45 分钟内重传。[p.1]",
            "差值为 16.5。[p.1]",
        ):
            r = verify_draft_citations(tampered, evidence, allowed_kbs=("kb_public",), attempt=1)
            self.assertFalse(r.passed, f"未拦截篡改事实: {tampered}")
            self.assertEqual(r.action, "regenerate")

        # 反例 3：拒答关键词拼接业务结论或伪造角标绝不可绕过白名单（即便证据池和权限均为空）
        for bypass_draft in (
            "此前无权限访问，但已批准。[fin-01]",
            "此前无权限访问，但已批准。",
            "资料未覆盖，限流 5000。[fin-01]",
            "   ",
        ):
            r = verify_draft_citations(bypass_draft, (), allowed_kbs=(), attempt=2)
            self.assertFalse(r.passed, f"拒答绕过未被拦截: {bypass_draft}")
            self.assertEqual(r.action, "refuse")
            self.assertEqual(r.verified_text, DEFAULT_REFUSAL_TEXT)

        # 反例 4：引用未授权切片、失效切片或伪造角标被拦截；非 bool is_live="false" 显式报错
        for bad_cite in (
            "核心客户协议底价 62 折。[fin-01]",
            "默认限流 1000 req/s。[stale-01]",
            "报错按常规处理。[pub-99]",
        ):
            r = verify_draft_citations(bad_cite, evidence, allowed_kbs=("kb_public",), attempt=2)
            self.assertFalse(r.passed)
            self.assertEqual(r.action, "refuse")

        with self.assertRaises(TypeError):
            verify_draft_citations(
                "测试。[x]",
                [EvidenceChunk("x", "kb_public", "测试", is_live="false")],  # type: ignore[arg-type]
                allowed_kbs=("kb_public",),
            )

        # 反例 5：严格纯拒答与正常带角标句共存时放行；二次核验含坏句仅保留过审句
        partial_refusal = verify_draft_citations(
            "ERR-4092 需在 15 分钟内重传。[p.1]\n其余标准资料未覆盖。",
            evidence,
            allowed_kbs=("kb_public",),
        )
        self.assertTrue(partial_refusal.passed)
        self.assertEqual(partial_refusal.action, "accept")

        filtered = verify_draft_citations(
            "ERR-4092 需在 15 分钟内重传。[p.1]\n默认限流 1000 req/s。[stale-01]",
            evidence,
            allowed_kbs=("kb_public",),
            attempt=2,
        )
        self.assertEqual(filtered.action, "filtered")
        self.assertIn("ERR-4092", filtered.verified_text)
        self.assertNotIn("1000", filtered.verified_text)

        # 反例 6：拒绝裸字符串 allowed_kbs
        with self.assertRaises(TypeError):
            verify_draft_citations("测试[p.1]", evidence, allowed_kbs="kb_public")  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
