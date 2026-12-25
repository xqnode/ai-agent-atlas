"""有界状态机 + 人工确认暂停恢复（HITL）+ 并发幂等防重演示脚本。

直接运行：
    python starters/02-agent-hitl-idempotent/demo.py
"""

from __future__ import annotations

import concurrent.futures
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from workflow import IdempotentApprovalWorkflow


def main() -> None:
    """串联演示：暂停审批 -> 并发防重重试 -> 幂等键参数篡改拦截 -> 过期证据拒单。"""
    print("=== Starter 02 · Agent 人工确认暂停（HITL）与幂等防重演示 ===\n")
    wf = IdempotentApprovalWorkflow()
    try:
        wf.seed_inventory("GPU-H20", stock=10)

        print("1) 发起采购请求（代码层暂停，审批前业务表 0 写入）")
        paused = wf.start_purchase(
            sku="GPU-H20",
            quantity=2,
            buyer="alice",
            idempotency_key="req-2026-0001",
        )
        print(f"   - 状态：{paused.status} | 订单表行数：{len(wf.list_orders())}")
        print(f"   - 说明：{paused.message}")

        print("\n2) 人工确认通过，恢复检查点并单事务落库")
        committed = wf.resume_approval(paused.thread_id, approved=True)
        stock, ver = wf.get_inventory("GPU-H20")
        print(f"   - 状态：{committed.status} | 订单号：{committed.order_id}")
        print(f"   - 剩余库存：{stock}（版本 v{ver}）")

        print("\n3) 模拟网络超时：8 个并发线程拿同一个幂等键重复重试")
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            futures = [
                pool.submit(
                    wf.submit_approved_with_key,
                    "req-2026-0001",
                    "GPU-H20",
                    2,
                    "alice",
                )
                for _ in range(8)
            ]
            results = [f.result() for f in futures]
        replayed_count = sum(1 for r in results if r.replayed)
        stock_after_retry, _ = wf.get_inventory("GPU-H20")
        print(
            f"   - 8 次并发重试：命中幂等重放 {replayed_count} 次 | "
            f"订单总数仍为 {len(wf.list_orders())} | 库存仍为 {stock_after_retry}"
        )

        print("\n4) 脏输入校验：沿用原幂等键但把采购数量从 2 改成 5")
        try:
            wf.submit_approved_with_key("req-2026-0001", "GPU-H20", 5, "alice")
        except ValueError as exc:
            print(f"   - 已拦截：{exc}")

        print("\n5) 过期证据拦截：审批挂起期间外部改动库存，恢复时拒绝盲目提交")
        paused_2 = wf.start_purchase(
            sku="GPU-H20",
            quantity=3,
            buyer="bob",
            idempotency_key="req-2026-0002",
        )
        wf.mutate_inventory_externally("GPU-H20", delta=-1)
        stale_res = wf.resume_approval(paused_2.thread_id, approved=True)
        print(f"   - 状态：{stale_res.status} | 说明：{stale_res.message}")
    finally:
        wf.close()


if __name__ == "__main__":
    main()
