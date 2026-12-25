# 模板 02：Agent 人工确认暂停（HITL）+ 幂等防重落库

[返回仓库首页](../../README.md)

演示高危写操作（如创建采购单、扣减库存、发起退款）在工程代码里必须补齐的 **4 道防线**，而不是只在系统提示词里写一句「下单前请先询问用户」：

1. **有界步数 + 代码层暂停**：执行到高危写入前将参数与库存快照版本写入持久化检查点表（`checkpoints`），业务订单表保持 `0` 写入，服务重启后仍可按 `thread_id` 恢复。
2. **单事务幂等落库**：`purchase_orders.idempotency_key` 建唯一约束，网络超时或客户端 8 线程并发重试时直接返回原订单号，绝不重复扣库存。
3. **参数篡改拦截**：同一幂等键绑定的业务参数摘要（`payload_hash`）不一致时直接拒绝复用，防止误复写或越权修改金额/数量。
4. **审批过期证据复核**：人工等待确认期间，若底层库存快照版本被外部改动，恢复执行时拒绝沿用过期审批并中止提交。

## 3 分钟运行

```bash
# 在仓库根目录执行（免 Key 离线直接跑通 5 组场景含 8 线程并发自测）
python starters/02-agent-hitl-idempotent/demo.py
```

## 核心代码结构

- [workflow.py](workflow.py)：`IdempotentApprovalWorkflow`（`start_purchase` 暂停落检查点、`resume_approval` 复核版本与单事务幂等提交、`submit_approved_with_key` 并发重试与篡改验证）。
- [demo.py](demo.py)：串联演示暂停审批、人工通过、8 线程并发重试、同键篡改数量拦截、挂起期间库存漂移拒单。

## 生产级能力边界

- 单机 SQLite 配合线程锁仅用于本机复现机制；多实例部署需换用 PostgreSQL 行级锁（`SELECT ... FOR UPDATE`）、数据库唯一约束及 LangGraph `PostgresSaver` 检查点；
- 高危写库应独立授权写账号，查询工具只分配只读数据库账号，避免提示词注入绕过编排层；
- 长耗时审批通常配合异步后台 Worker 与企业微信/飞书审批回调唤醒，不阻塞 Web 请求线程。

延伸完整企业级实现参考：[智能供应链协同 Agent 平台](https://ai.codenice.cn/courses/supply-chain-agent?utm_source=github&utm_medium=handbook&utm_campaign=ai-agent-handbook)
