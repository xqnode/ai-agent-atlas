# 模板 02：Agent 人工确认暂停（HITL）+ 幂等防重落库

[返回仓库首页](../../README.md)

演示高危写操作（如创建采购单、扣减库存、发起退款）在工程代码里必须补齐的 **4 道防线**，而不是只在系统提示词里写一句「下单前请先询问用户」：

1. **有界步数 + 代码层暂停**：执行到高危写入前将参数与库存快照版本写入检查点表（`checkpoints`），业务订单表保持 `0` 写入，且严禁覆盖已有待审批参数或绕过审批直接下单。默认 `demo.py` 用 `:memory:` 演示当前进程内暂停恢复；传入本地数据库文件路径（如 `IdempotentApprovalWorkflow("demo.db")`）即可跨进程重启按 `thread_id` 恢复。
2. **显式事务 + 终态护栏**：恢复审批时显式开启 `BEGIN IMMEDIATE` 事务并检查条件 `UPDATE` 的 `rowcount`，多连接并发竞争时不会漏扣库存；同时严守状态机终态，已提交单据不可改为驳回，已驳回单据不可再次通过下单。
3. **单事务幂等落库与参数校验**：`purchase_orders.idempotency_key` 建唯一约束，并发重试返回原订单号不重复扣库存；同幂等键绑定的业务参数摘要（`payload_hash`）不一致时直接拒绝复用。
4. **审批过期证据复核**：人工等待确认期间，若底层库存快照版本被外部改动，恢复执行时拒绝沿用过期审批并中止提交。

## 3 分钟运行

```bash
# 在仓库根目录执行（免 Key 离线直接跑通暂停审批、8 线程并发首次提交防重、篡改拦截与过期证据拒单）
python starters/02-agent-hitl-idempotent/demo.py
```

## 核心代码结构

- [workflow.py](workflow.py)：`IdempotentApprovalWorkflow`（`start_purchase` 暂停落检查点、`resume_approval` 显式事务与状态机终态提交、`replay_order_by_key` 只读校验已落库幂等记录）。
- [demo.py](demo.py)：串联演示暂停审批、8 线程并发首次提交防重、同键篡改数量拦截、挂起期间库存漂移拒单。

## 生产级能力边界

- 单机 SQLite 配合线程锁仅用于本机复现机制；多实例部署需换用 PostgreSQL 行级锁（`SELECT ... FOR UPDATE`）、数据库唯一约束及 LangGraph `PostgresSaver` 检查点；
- 高危写库应独立授权写账号，查询工具只分配只读数据库账号，避免提示词注入绕过编排层；
- 长耗时审批通常配合异步后台 Worker 与企业微信/飞书审批回调唤醒，不阻塞 Web 请求线程。

延伸完整企业级实现参考：[智能供应链协同 Agent 平台](https://ai.codenice.cn/courses/supply-chain-agent?utm_source=github&utm_medium=handbook&utm_campaign=ai-agent-handbook)
