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
    """串联演示：暂停审批 -> 8 线程并发首次提交防重 -> 参数篡改拦截 -> 过期证据拒单。"""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print("=== Starter 02 · Agent 人工确认暂停（HITL）与幂等防重演示 ===\n")
    wf = IdempotentApprovalWorkflow()
    try:
        wf.seed_inventory("GPU-H20", stock=10)

        print("1) 发起采购请求（代码层暂停，审批前业务表 0 写入）")
        paused = wf.start_purchase(
            sku="GPU-H20",
            quantity=2,
            buyer="alice",
            idempotency_key="req-0001",
        )
        print(f"   - 状态：{paused.status} | 订单表行数：{len(wf.list_orders())}")
        print(f"   - 说明：{paused.message}")

        print("\n2) 模拟网络抖动：8 个并发线程同时触发首次审批提交")
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            futures = [
                pool.submit(wf.resume_approval, paused.thread_id, True)
                for _ in range(8)
            ]
            results = [f.result() for f in futures]
        fresh = sum(1 for r in results if not r.replayed)
        replayed = sum(1 for r in results if r.replayed)
        stock, ver = wf.get_inventory("GPU-H20")
        print(
            f"   - 8 次并发提交：首次落单 {fresh} 次 | 幂等重放 {replayed} 次 | "
            f"订单号：{results[0].order_id} | 剩余库存：{stock}（版本 v{ver}）"
        )

        print("\n3) 脏输入校验：沿用原幂等键但把采购数量从 2 改成 5")
        try:
            wf.replay_order_by_key("req-0001", "GPU-H20", 5, "alice")
        except ValueError as exc:
            print(f"   - 已拦截：{exc}")

        print("\n4) 过期证据拦截：审批挂起期间外部改动库存，恢复时拒绝盲目提交")
        paused_2 = wf.start_purchase(
            sku="GPU-H20",
            quantity=3,
            buyer="bob",
            idempotency_key="req-0002",
        )
        wf.mutate_inventory_externally("GPU-H20", delta=-1)
        stale_res = wf.resume_approval(paused_2.thread_id, approved=True)
        print(f"   - 状态：{stale_res.status} | 说明：{stale_res.message}")
    finally:
        wf.close()


if __name__ == "__main__":
    main()
