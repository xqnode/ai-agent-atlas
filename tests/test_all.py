"""全仓零依赖自动化回归测试（覆盖 2 个 Starter、在线客户端与 3 个防坑 Snippet 的真实反例）。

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
from rag_engine import DocumentChunk, HybridACLRagEngine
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


if __name__ == "__main__":
    unittest.main()
