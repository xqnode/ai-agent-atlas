# 第 06 章：Model Router 模型路由、结构化输出与容灾

[返回第二卷导览](README.md) · [手机端：Model Router 架构速览](../../diagrams/system-design-12-modules/08.png) · [源码：模型路由与流式容灾护栏](../../snippets/model_router_failover_guard.py) · [源码：结构化输出与有界自修正](../../snippets/structured_output_schema_guard.py)

在 LiteLLM 的线上路由修复记录里，把节点配额设成零打算摘流时，延迟优先策略曾用兜底逻辑把零读成无限制，反而继续把请求打向已停用节点。同一个路由器里，子 Agent 请求、后台标题摘要和编排框架注入的提醒块还曾被误判成新的复杂提问，直接改写了父会话锁定的模型档位。

在 PydanticAI、OpenAI Agents SDK、Vercel AI SDK 与 TanStack AI 的上游修复中，故障同样集中在结构化输出与流式容灾两端。只把 JSON Schema 发给模型却省掉客户端校验，缺字段和越界枚举直接漏进业务代码。流式接口只发保活帧却迟迟不出首字时，同步路径的超时逻辑没接管切备。一旦已经吐出半截正文后中段断流，静默重放又会拼出跨模型脏回答，客户端早退后账单还可能挂在早已失败的主模型上（上游细节与直链见后文各节）。

根因是业务代码直接绑死了某一家 SDK 和单一模型。配额摘流、能力差异和会话亲和性没人统一管，模型吐回来的 JSON 也没在服务端二次复核，流式切备更没按首包是否已发给客户端划清界线。

要压住这些问题，先把模型调用放进统一的 `LLM_*` 抽象层，由分层路由器负责按任务难度分流和隔离主子会话。结构化输出在服务端补上严格 Schema 校验和有界自修正，遇到截断或越界直接拦住。流式容灾则按首个有效内容是否发给客户端拆成两段处理：发出之前靠三态熔断切到备节点，发出之后遇到上游中断就直接报错停掉，不再尝试悄悄续接。

## 统一 LLM_* 抽象层与按难度成本分层路由

业务编排代码直接散落各家厂商 SDK、硬编码模型名和私有环境变量前缀，换一次供应商或做灰度切流就得全仓大改。更稳的做法是在编排层和上游接口之间插一层轻量 `LLM_*` 抽象，把配置、能力声明、参数适配和异常归一全收在一个入口里。

<p align="center">
  <img src="assets/16-model-router-tiered-architecture.png" width="760" alt="统一 LLM_* 抽象层与按难度成本分层模型路由架构">
</p>

统一抽象层上线前，必须先把四个高频跨厂商暗坑封死在适配器里：

- **统一环境变量与防重定向泄密**：对外只暴露 `LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL` 及按档位扩展的 `LLM_FAST_*`、`LLM_STRONG_*`、`LLM_BACKUP_*`，入站即校验 `http/https` 地址并剔除占位密钥。鉴权头挂在 `unredirected_hdrs` 上，防止恶意或误配的 `302` 重定向把密钥转发给外部域名。
- **能力矩阵显式 fail-closed**：在 [pydantic/pydantic-ai PR #15494](https://github.com/pydantic/pydantic-ai/pull/15494)（关 [#14774](https://github.com/pydantic/pydantic-ai/issues/14774)）里，不支持工具调用的模型曾静默丢弃工具定义继续运行。在 [BerriAI/litellm PR #56907](https://github.com/BerriAI/litellm/pull/56907)（关 [#56700](https://github.com/BerriAI/litellm/issues/56700)）与 [#60686](https://github.com/BerriAI/litellm/pull/60686)（关 [#56585](https://github.com/BerriAI/litellm/issues/56585)）中，端点参数白名单滞后也多次造成合法请求被拒或静默降级。代码层必须核对 `supports_tools`、`supports_json_schema` 与 `supported_optional_params`，默认缺能力直接报 `ModelFeatureUnsupportedError`，只有显式开启 `drop_unsupported_params=True` 才允许裁剪可选扩展字段并记日志。
- **嵌套选项深合并**：在 [TanStack/ai PR #2305](https://github.com/TanStack/ai/pull/2305)（关 [#2291](https://github.com/TanStack/ai/issues/2291)）里，开启 `outputSchema` 时直接覆写整段 `text` 对象，把用户原本配好的 `text.verbosity` 给冲掉了。适配器合并参数必须走深合并，且绝不原地修改调用方传入字典。
- **统一异常归一与密钥脱敏**：在 [pydantic/pydantic-ai PR #15409](https://github.com/pydantic/pydantic-ai/pull/15409)（关 [#15359](https://github.com/pydantic/pydantic-ai/issues/15359)）与 [#19342](https://github.com/pydantic/pydantic-ai/pull/19342)（关 [#18838](https://github.com/pydantic/pydantic-ai/issues/18838)）中，未映射的云凭证刷新错误和旧版 `httpx.HTTPStatusError` 曾直接穿透 `FallbackModel` 导致切备失效。适配器须把各家异常归一成少量标准类别（`rate_limit`、`timeout`、`server_error`、`connection_error`、`context_length_exceeded`、`auth_error`、`client_error`、`feature_unsupported`），并在写日志前抹除 `Bearer` 和 `sk-` 密钥。

拿稳抽象层后，再按任务复杂度和预算做三档路由分工。能用普通代码算清的逻辑（汇总金额、过滤权限、查主键）一律不进模型；必须进模型的请求按档位分流：

| 路由档位 | 典型任务场景 | 优化目标 | 推荐环境变量与兜底策略 |
| :--- | :--- | :--- | :--- |
| **Fast Tier 轻量快模型** | 意图分流、查询改写、短文本摘要、后台会话命名 | 压低首字延迟（TTFT）与单次账单 | `LLM_FAST_MODEL` + 低价高吞吐节点；失败最多单向升档 1 次 |
| **Standard Tier 常规主力** | 结构化字段抽取、单步工具调用、标准 RAG 问答 | 兼顾指令遵循、Schema 稳定度与成本 | `LLM_MODEL` + 同档双活备节点 |
| **Strong Tier 强推理与大窗口** | 多步规划、复杂 SQL 生成、跨文档核对与排障 | 保障复杂推理上限并兜底超长上下文 | `LLM_STRONG_MODEL` + 大窗口节点，承接 `context_length_exceeded` 溢流 |

把分层路由放进多轮 Agent 和高并发网关后，还要防住下面四类真实上游路由事故：

| 上游真实故障与直链 | 触发根因 | 生产代码硬防线 |
| :--- | :--- | :--- |
| **配额设零摘流反而拿满流量**<br>[BerriAI/litellm PR #61509](https://github.com/BerriAI/litellm/pull/61509)（关 [#61472](https://github.com/BerriAI/litellm/issues/61472)） | 延迟优先路由用 `rpm or float("inf")` 读配置，把意图摘流的 `rpm: 0` / `tpm: 0` 误判成无限制，最快节点照旧接流 | 选路前置校验 `rpm <= 0 or tpm <= 0` 直接视为 `is_drained` 剔除，绝不用真假值判断零配额 |
| **子任务与后台请求串写父会话档位**<br>[BerriAI/litellm PR #48701](https://github.com/BerriAI/litellm/pull/48701)（关 [#47125](https://github.com/BerriAI/litellm/issues/47125)）· [#50741](https://github.com/BerriAI/litellm/pull/50741)（关 [#50099](https://github.com/BerriAI/litellm/issues/50099)）· [#51176](https://github.com/BerriAI/litellm/pull/51176)（关 [#46646](https://github.com/BerriAI/litellm/issues/46646)） | 子 Agent、后台进度摘要与 `<system-reminder>` / `<task_result>` 框架注入文本被当成新的用户提问重判，把父会话档位来回切碎 | 分类前先剥离框架注入块；亲和性键显式区分 `(session_id, "main")` 与 `(session_id, "child:<id>")`，后台辅助流量强制走 `fast` 且不写 pin |
| **亲和性绑定在删除部署后长期僵死**<br>[BerriAI/litellm PR #61518](https://github.com/BerriAI/litellm/pull/61518)（关 [#61226](https://github.com/BerriAI/litellm/issues/61226)）· [#57803](https://github.com/BerriAI/litellm/pull/57803)（关 [#57780](https://github.com/BerriAI/litellm/issues/57780)） | 部署删除重建换新 ID 后，旧 pin 在过期前一直把请求引向无效目标；复杂路由器下还曾漏传分组亲和配置 | 路由前核对已绑定 ID 是否仍在注册表：已删除立即失效并迁往新服务节点；仅在临时冷却时按 `repin_on_failover` 开关决定是否改绑 |
| **冷启动取消触发重复建索引**<br>[BerriAI/litellm PR #58124](https://github.com/BerriAI/litellm/pull/58124)（关 [#58048](https://github.com/BerriAI/litellm/issues/58048)） | 首个请求在语义路由索引冷启动时断连取消，清理了建索引占位，后续并发请求反复拉起重复构建 | 路由器冷启动索引按事件循环单飞复用（single-flight），客户端取消只退出自身等待，不打断共享初始化任务 |

> 选型节奏：优先用确定性规则（输入长度、工具/Schema 诉求、业务路由表）定档，别一上来就叠一层额外 LLM 分类器白加一次首字延迟。同一会话内尽量锁定同档同节点保住前缀缓存（对照第 01 章），弱模型验证失败时最多单向升档一次，严禁强弱模型来回横跳。

## JSON Schema 强类型校验与有界安全自修正

把结构化数据交给下游数据库、报价计算或工具执行前，哪怕已经打开供应商的 Structured Outputs 或 Strict Mode，也**绝对不能省掉服务端强类型校验**。

<p align="center">
  <img src="assets/17-structured-output-validation-repair-loop.png" width="760" alt="结构化输出：Strict Schema 规范化、客户端强校验与有界自修正">
</p>

生产环境下，结构化输出最常在下面四个环节翻车：

| 上游真实故障与直链 | 触发根因 | 生产代码硬防线 |
| :--- | :--- | :--- |
| **发了 Schema 却不校验返回值**<br>[pydantic/pydantic-ai PR #14456](https://github.com/pydantic/pydantic-ai/pull/14456)（关 [#9270](https://github.com/pydantic/pydantic-ai/issues/9270)） | `StructuredDict(schema)` 只把约束发给模型，默认不核验返回 JSON，缺必填键、越界枚举和额外字段直接进 `result.output` | 回程必过客户端确定性 Schema 校验（严分 `bool` 与 `integer`，查必填、枚举、范围与 `additionalProperties: false`），再跑业务不变式复核 |
| **Strict Schema 转换漏转 `$defs`、循环爆栈或强塞 `null`**<br>[openai/openai-agents-python PR #6913](https://github.com/openai/openai-agents-python/pull/6913)（关 [#6905](https://github.com/openai/openai-agents-python/issues/6905)）· [#6830](https://github.com/openai/openai-agents-python/pull/6830)（关 [#6801](https://github.com/openai/openai-agents-python/issues/6801)）· [#5272](https://github.com/openai/openai-agents-python/pull/5272)（关 [#5254](https://github.com/openai/openai-agents-python/issues/5254)）· [TanStack/ai PR #2079](https://github.com/TanStack/ai/pull/2079)（关 [#2076](https://github.com/TanStack/ai/issues/2076)） | 递归 `$ref` 展开成循环 Python 字典；`$defs` 内部漏加 strict 约束；`#/$defs/A%20B` 未先做 URI 解码导致指针寻址失败；可选非空字段被拓宽为 nullable 后未剥离合成 `null` | 深拷贝只读规范化，保留递归 `$ref` 并递归转换 `$defs`/`definitions`，先做 RFC 3986 解码再解 `~1`/`~0`；回程按原始 Schema 递归剥离合成 `null`，同时保留显式可空字段 |
| **围栏包裹、尾随废话、原型污染与逐块重解析**<br>[pydantic/pydantic-ai PR #14145](https://github.com/pydantic/pydantic-ai/pull/14145)（关 [#14138](https://github.com/pydantic/pydantic-ai/issues/14138)）· [#15188](https://github.com/pydantic/pydantic-ai/pull/15188)（关 [#15085](https://github.com/pydantic/pydantic-ai/issues/15085)）· [TanStack/ai PR #1500](https://github.com/TanStack/ai/pull/1500)（关 [#1485](https://github.com/TanStack/ai/issues/1485)）· [vercel/ai PR #26731](https://github.com/vercel/ai/pull/26731) | 模型常在 JSON 外套 Markdown 代码围栏，或在合法对象后追加解释文字与第二份拷贝，错误日志还只截前 200 字符；流式每来一块就重解析全文引发 $O(n^2)$ 耗时；裸 `JSON.parse` 放过危险键 | 单围栏安全剥离，流式仅在未闭合单围栏按需预览、终态全量校验；用自定义解码器拦截 `NaN`/`Inf`、重复键与 `__proto__`/`constructor`；默认拒绝尾随文本并在异常里保留完整原文 |
| **截断盲重试与纠偏反馈越权提权**<br>[vercel/ai PR #26521](https://github.com/vercel/ai/pull/26521)（关 [#25736](https://github.com/vercel/ai/issues/25736)）· [pydantic/pydantic-ai PR #19547](https://github.com/pydantic/pydantic-ai/pull/19547)（关 [#19399](https://github.com/pydantic/pydantic-ai/issues/19399)） | 触及 `max_tokens` 腰斩的半截 JSON 被当成语法错反复重跑，白烧额度撞同一天花板；引用模型原始输出的纠偏反馈被放进 `developer` 角色，抬高了不可信文本的指令权威 | 回程第一步先判 `finish_reason`，遇到 `length` 立即短路返回 `truncated_length`；自修正严格锁死 `max_repairs <= 1~2`、连续同错早停，且纠偏消息强制走带围栏的 `role="user"` |

下面这段示例直接调用配套护栏，验证递归 `$defs` 的 Strict 规范化、合成 `null` 可逆剥离、`user` 角色有界自修正以及 `finish_reason="length"` 截断短路：

```python
import sys
sys.path.insert(0, "snippets")  # 加载配套零依赖结构化输出与有界自修正护栏
from structured_output_schema_guard import (
    RawModelOutput, SchemaViolation, normalize_strict_json_schema, run_structured_output_with_repair,
)

# 1. 声明报价抽取 Schema：单价按整数分校验，note 可选非空，evidence_source 显式可空
quote_schema = {
    "type": "object",
    "properties": {
        "sku": {"type": "string", "minLength": 1},
        "unit_price_cents": {"type": "integer", "minimum": 1},
        "currency": {"type": "string", "enum": ["CNY", "USD"]},
        "note": {"type": "string"},
        "evidence_source": {"type": ["string", "null"]},
    },
    "required": ["sku", "unit_price_cents", "currency", "evidence_source"],
}
strict_res = normalize_strict_json_schema(quote_schema)
assert strict_res.wire_schema["additionalProperties"] is False
assert strict_res.wire_schema["properties"]["note"]["type"] == ["string", "null"]

# 2. 首轮套围栏且单价误传字符串；仅以 user 角色发字段错误清单，二轮修正通过并剥离合成 null
fence = "`" * 3
replies = iter([
    RawModelOutput(f'{fence}json\n{{"sku":"SKU-9","unit_price_cents":"19900","currency":"CNY","note":null,"evidence_source":null}}\n{fence}', cost_usd=0.01),
    RawModelOutput('{"sku":"SKU-9","unit_price_cents":19900,"currency":"CNY","note":null,"evidence_source":null}', cost_usd=0.01),
])
check_biz = lambda d: [] if d["unit_price_cents"] <= 10_000_000 else [SchemaViolation("$.unit_price_cents", "biz_cap", "超上限")]
res = run_structured_output_with_repair(
    lambda _m, _w: next(replies), [{"role": "user", "content": "抽取报价单"}], quote_schema, max_repairs=1, business_validator=check_biz
)
assert res.ok and res.repairs_used == 1
assert "note" not in res.data and res.data["evidence_source"] is None  # 可选合成 null 已清理，显式可空保留
assert res.repair_messages[0]["role"] == "user"  # 纠偏绝不放进 developer/system 角色

# 3. 触及 max_tokens 截断直接短路返回 truncated_length，绝不盲目重跑语法自修正
trunc = run_structured_output_with_repair(
    lambda _m, _w: RawModelOutput('{"sku":"SKU-9","unit_price_', finish_reason="length", cost_usd=0.01),
    [{"role": "user", "content": "抽取超长报价"}], quote_schema, max_repairs=2,
)
assert (not trunc.ok) and trunc.status == "truncated_length" and trunc.attempts == 1
```

> 完整生产版见 [snippets/structured_output_schema_guard.py](../../snippets/structured_output_schema_guard.py)。代码补齐了根节点 `$ref` 与引用旁约束校验、递归 `$defs` 与 `%20` URI 指针解析、`NaN`/`1e400`/大整数/超深递归与 `__proto__` 拦截、按原始 Schema 递归清理合成 `null` 以及连续同错提前熔断。运行 `python snippets/structured_output_schema_guard.py` 即可自检。

## 流式首包前容灾切备与三态熔断器

非流式请求出错重试比较直白，真正容易在线上酿成脏数据和雪崩事故的是**流式输出容灾**。把流式容灾做稳，只需要死守一条不可妥协的分界线：**首个有效内容（正文增量或工具调用）是否已经提交给客户端**。

<p align="center">
  <img src="assets/18-streaming-pre-commit-failover-and-circuit-breaker.png" width="760" alt="流式首包前容灾切备边界与三态熔断器状态机">
</p>

要把这条分界线落进网关或模型客户端，下面四处细节不能漏：

1. **首包前卡死 TTFT，保活帧不重置计时**：在 [BerriAI/litellm PR #60425](https://github.com/BerriAI/litellm/pull/60425)（关 [#58628](https://github.com/BerriAI/litellm/issues/58628)）里，同步流式接口曾忽略 `stream_ttft_timeout`，上游卡死不吐字时一直挂起不切备。在 [#56487](https://github.com/BerriAI/litellm/pull/56487)（关 [#56484](https://github.com/BerriAI/litellm/issues/56484)）里，合法的无空格 SSE 行 `event:name` 也曾让带重试的流误判前导帧，结果整段缓冲到最后才吐出。首包前阶段（`committed=False`）必须用单调时钟盯死 TTFT，收到 `keepalive` 或生命周期元数据帧绝不重置截止线。遇 `429`、`5xx`、TTFT 超时或连接中断时，先通过 `asyncio.shield` 关掉旧流并归还槽位，在日志里保留真实底层供应商错误（对齐 [BerriAI/litellm PR #59438](https://github.com/BerriAI/litellm/pull/59438)，关 [#59414](https://github.com/BerriAI/litellm/issues/59414)）。随后把失败节点记进 `attempted_ids` 防止同一链条重复呼叫（对齐 [BerriAI/litellm PR #61511](https://github.com/BerriAI/litellm/pull/61511)，关 [#61184](https://github.com/BerriAI/litellm/issues/61184) / [#61185](https://github.com/BerriAI/litellm/issues/61185)），再切往备节点，并把实际应答备节点的 `resolved_output_mode` 回传给上层（对齐 [pydantic/pydantic-ai PR #14766](https://github.com/pydantic/pydantic-ai/pull/14766)，关 [#13482](https://github.com/pydantic/pydantic-ai/issues/13482)）。
2. **首包后中断直接报错，账单记到实际吐字节点**：只要发出第一个非空 `delta` 或非空 `tool_call`（`committed=True`），流式响应对客户端就已经不可逆（对照 [BerriAI/litellm PR #51953](https://github.com/BerriAI/litellm/pull/51953)，关 [#51931](https://github.com/BerriAI/litellm/issues/51931)）。此时上游再断流、超时或未发显式 `done` 就提前 EOF，**绝不能静默换备模型从头重发，也不能把半截输出记成成功**。网关应直接终止并吐出显式 `PARTIAL_STREAM_ERROR`，由调用方决定要不要整轮重来。客户端消费流式生成器若可能提前 `break`，须配合 `contextlib.aclosing()` 立刻触发级联 `aclose()`（对齐 [pydantic/pydantic-ai PR #20145](https://github.com/pydantic/pydantic-ai/pull/20145)，关 [#20143](https://github.com/pydantic/pydantic-ai/issues/20143)），计费表按真正吐字的 `served_endpoint_id` 记账，别把费用错挂到早已失败的主节点上（对齐 [BerriAI/litellm PR #59719](https://github.com/BerriAI/litellm/pull/59719)，关 [#59684](https://github.com/BerriAI/litellm/issues/59684)）。另外在 Python 3.12+ 清理异步流时，别用 `contextlib.suppress` 包裹异常组，避免把自定义 `FallbackExceptionGroup` 拆成丢掉尝试记录的普通异常组（对齐 [pydantic/pydantic-ai PR #16465](https://github.com/pydantic/pydantic-ai/pull/16465)，关 [#16444](https://github.com/pydantic/pydantic-ai/issues/16444)）。
3. **三态熔断加单调延后冷却，4xx 客户端错不误伤节点**：上游故障后如果每次请求都先试一次主节点再等超时，全站 P95 会被直接拖垮。节点健康度按 `CLOSED → OPEN → HALF_OPEN` 流转，且租约绑定熔断代次与探针身份：既防止更早进场的并发请求成功清空新故障刚建好的冷却，也防止旧探针释放误清当前半开占位。冷却到期只放 **1 个半开探针** 试探防惊群；正在冷却的节点再次失败时截止线取 `max(old_deadline, new_deadline)` 只增不减（对齐 [BerriAI/litellm PR #60682](https://github.com/BerriAI/litellm/pull/60682)，关 [#40130](https://github.com/BerriAI/litellm/issues/40130)），并解析设好上限的 `Retry-After`。在 [BerriAI/litellm PR #59713](https://github.com/BerriAI/litellm/pull/59713)（关 [#59577](https://github.com/BerriAI/litellm/issues/59577)）中，透传路径的 `429` 必须能触发冷却，而 `400`/`401`/`403`/`404`/`422` 这类调用方自己的参数或鉴权错误绝不能冷却健康节点。
4. **并发槽位跟完整个流，冷却只查当前候选组**：在 [BerriAI/litellm PR #58488](https://github.com/BerriAI/litellm/pull/58488)（关 [#58454](https://github.com/BerriAI/litellm/issues/58454)）里，流刚打开就把 `max_parallel_requests` 槽位还了回去，长流并发根本拦不住。在 [#52913](https://github.com/BerriAI/litellm/pull/52913)（关 [#44050](https://github.com/BerriAI/litellm/issues/44050)）里，每次路由都去拉全仓 1810 个部署的冷却键，收窄成只查当前候选分组后直接降到 2 个键。并发名额得一直占到上游关流彻底完成（卡死超时则绑定退场回调继续占槽），释放时再按租约 ID 幂等扣减。

下面直接调用配套护栏，跑一遍首包前 TTFT 超时切备，以及首包吐出后中段断流的止损流程：

```python
import asyncio, contextlib, sys
sys.path.insert(0, "snippets")  # 加载配套零依赖模型路由、三态熔断与流式容灾护栏
from model_router_failover_guard import (
    DeploymentHealthTracker, FailoverAudit, ModelEndpointConfig, ModelRouter,
    RouteRequest, StreamChunk, stream_with_pre_commit_failover,
)

async def run_router_demo() -> None:
    health = DeploymentHealthTracker(failure_threshold=1, base_cooldown_seconds=15.0)
    drained = ModelEndpointConfig("fast-0", "p", "m-0", "https://a.example.com/v1", "sk-0", tier="fast", priority=1, rpm=0)
    primary = ModelEndpointConfig("fast-a", "p", "m-a", "https://a.example.com/v1", "sk-a", tier="fast", priority=10, ttft_timeout_seconds=0.04, default_output_mode="native_schema")
    backup = ModelEndpointConfig("fast-b", "p", "m-b", "https://b.example.com/v1", "sk-b", tier="fast", priority=20, ttft_timeout_seconds=0.2, default_output_mode="tool_call")
    router = ModelRouter([drained, primary, backup], health=health)

    # 1. 首包前：rpm=0 摘流不入选；保活帧与空 delta 不提交、不重置 TTFT -> 超时无感切备
    async def pre_commit_stream(ep: ModelEndpointConfig, _req: RouteRequest):
        if ep.endpoint_id == "fast-a":
            yield StreamChunk(kind="keepalive")
            yield StreamChunk(kind="delta", content="")
            await asyncio.sleep(0.08)
            yield StreamChunk(kind="delta", content="超时前未到达")
        else:
            yield StreamChunk(kind="delta", content="备节点首包接管")
            yield StreamChunk(kind="done", finish_reason="stop")

    audit = FailoverAudit()
    async with contextlib.aclosing(
        stream_with_pre_commit_failover(router, RouteRequest(prompt="短问分类"), pre_commit_stream, audit=audit)
    ) as stream:
        chunks = [c async for c in stream]
    assert chunks[0].content == "备节点首包接管"
    assert audit.served_endpoint_id == "fast-b" and audit.resolved_output_mode == "tool_call"
    assert audit.attempts[0].error_category == "timeout" and all(a.endpoint_id != "fast-0" for a in audit.attempts)

    # 2. 首包后：已提交正文后中段断流或无 done 提前 EOF -> 严禁脏拼，返回 PARTIAL_STREAM_ERROR
    post_audit = FailoverAudit()

    async def mid_break_stream(_ep: ModelEndpointConfig, _req: RouteRequest):
        yield StreamChunk(kind="delta", content="前半截回答")
        raise ConnectionError("upstream reset")

    async with contextlib.aclosing(
        stream_with_pre_commit_failover(router, RouteRequest(prompt="短问"), mid_break_stream, audit=post_audit)
    ) as stream2:
        out = [c async for c in stream2]
    assert post_audit.partial_failure and post_audit.served_endpoint_id == "fast-b"
    assert out[-1].kind == "error" and out[-1].error_code == "PARTIAL_STREAM_ERROR"

asyncio.run(run_router_demo())
```

> 完整生产版见 [snippets/model_router_failover_guard.py](../../snippets/model_router_failover_guard.py)。代码补齐了 `LLM_*` 环境变量加载、防 `302` 泄密请求构造、嵌套选项深合并、单调延后冷却、`HALF_OPEN` 单探针、上下文超长专属切备与客户端早退级联关流。多实例部署时把冷却与并发槽位迁到 Redis Lua 或数据库原子租约即可，运行 `python snippets/model_router_failover_guard.py` 可直接自检。

## 模型层线上按症状排障

线上模型路由、结构化抽取或流式切备出现异常时，按症状直查第一落点：

| 线上症状 | 第一排查落点 | 重点检查项 |
| :--- | :--- | :--- |
| **已摘流节点仍收流量，或复杂会话半路变笨** | 查路由选路日志、亲和性 pin 键与分类入参 | 是否用假值把 `rpm: 0` / `tpm: 0` 误读成无限制（`litellm #61509`）；子 Agent、后台摘要或 `<system-reminder>` 是否覆写了父会话档位（`#48701` / `#50741` / `#51176`）；删旧部署后 pin 是否僵死（`#61518`） |
| **开启 Strict Schema 后业务层仍收到脏字段或报错** | 查规范化后 wire schema、模型原文与客户端校验日志 | 是否漏掉客户端二次校验（`pydantic-ai #14456`）；`$defs` 是否漏转 strict 或递归 `$ref` 爆栈（`TanStack/ai #2079` / `openai-agents #6913`）；可选非空字段是否残留合成 `null`（`#6830`）；是否遇围栏或尾随重复对象（`pydantic-ai #14145` / `TanStack/ai #1500`） |
| **结构化重试烧光额度，或长 JSON 拖高 CPU** | 查 `finish_reason` 分布、重试提示角色与流式解析逻辑 | 是否把 `finish_reason="length"` 截断送进盲目重跑（`vercel/ai #26521`）；纠偏反馈是否误走 `developer` 角色（`pydantic-ai #19547`）；流式消费是否在每个分片全量重解析 JSON（`#15188`） |
| **主模型超时卡死不切备，或健康备节点频繁被摘除** | 查 TTFT 超时配置、异常归一映射与冷却截止线 | 同步/流式路径是否漏接 TTFT 超时（`litellm #60425`）；凭证刷新或旧 HTTP 异常是否未归一透穿 `FallbackModel`（`pydantic-ai #15409` / `#19342`）；重复冷却是否被旧短 TTL 提前放行（`litellm #60682`）；`400`/`401` 客户端错是否误伤健康节点（`#59713`） |
| **前端出现两段矛盾拼接，或流式账单与实际模型不符** | 查流式提交分界日志、`served_endpoint_id` 与取消清理链 | 是否在发出首包后静默切备重放（`litellm #51953`）；切备后客户端挂断是否错记主模型账单（`#59719`）；切备是否丢掉备节点的 `resolved_output_mode`（`pydantic-ai #14766`）；长流打开时是否提前释放了并发槽位（`litellm #58488`） |

## 面试深挖与上线核对

### 1. 多模型路由怎么按难度和成本分层，同时避免把长对话前缀缓存打碎？

按「确定性规则先分流、会话内稳住档位、弱升强只允许单向一次」来设计。

- **规则优先定档**：先剥离框架注入的提醒块和子任务包装标签，再按输入长度、是否要工具或严格 Schema、业务场景映射把请求分到 `fast`、`standard`、`strong` 三档，不额外挂一层高延迟 LLM 分类器。
- **隔离亲和性保缓存**：同一会话的主链路锁定同档同端点，让系统提示和历史前缀持续命中 KV 缓存；子 Agent 和后台标题摘要用独立作用域键或强制走 `fast`，绝不改写父会话档位（对照 `litellm #48701` / `#50741`）。
- **单调有界升档**：快模型输出不达标或校验失败时，最多单向升级一档重跑一次，禁止强弱模型来回横跳。

### 2. 开启了供应商的 Structured Outputs 或 Strict Mode，为什么线上还是会收到脏数据？自修正环怎么设计才不烧钱、不越权？

供应商约束解码只能约束词表采样层的 JSON 语法和部分 Schema 子集，兜不住业务规则、输出长度腰斩、跨厂商参数差异和可选字段合成 `null`。

- **出站规范化 + 回程五道闸门**：出站递归规范化 `$defs` 并保留递归 `$ref`、做好 URI 解码；回程按顺序先判 `finish_reason` 拦截 `length` 截断，再抗围栏安全提取（拒 `NaN`、重复键与 `__proto__`），接着跑客户端确定性 Schema 校验，剥离合成 `null`，最后由代码复核整数分金额、外键和业务不变式。
- **有界且权威隔离的自修正**：重试上限锁死在 `1～2` 次，连续两轮报错签名一致立即熔断，`length` 截断直接调大 `max_tokens` 或拆单而不盲目重跑。纠偏提示强制走带围栏的 `role="user"` 消息，绝不把模型脏输出放进 `developer` 或 `system` 角色（对照 `pydantic-ai #19547`）。

### 3. 流式输出中途上游超时或报 502，能不能直接切备用模型无缝续上？三态熔断器和并发槽位怎么配合？

不能在首包发给客户端后再静默切备从头重放。流式容灾必须以「首个有效内容增量是否已提交客户端」为硬分界。

- **提交前无感切备，提交后报错止损**：只要还没向客户端发出有效 `delta` 或 `tool_call`（哪怕已经收过 `keepalive`），遇到 `429`、`5xx` 或 TTFT 超时都可以安全关掉旧流、记录真实底层异常、把失败节点拉入本次 `attempted_ids` 后切往备节点，并带回备节点的 `resolved_output_mode`。首包已发出后再断流，直接发 `PARTIAL_STREAM_ERROR` 终止，同时按真正吐字的 `served_endpoint_id` 记账，防止跨模型脏拼和错记主模型费用。
- **三态熔断 + 单调冷却 + 全周期槽位**：节点触发 `429` 或连续 `5xx`/超时进入 `OPEN` 冷却，重复失败只能单调延后截止线，冷却到期切 `HALF_OPEN` 只放 1 个探针防惊群，`400`/`401`/`404` 客户端错绝不冷却健康节点。并发槽位租约从发起上游流一直持有到流结束、关闭或切备离场再幂等释放。

### 上线前核对清单

- [ ] 业务代码已彻底收口至统一 `LLM_*` 抽象层（`LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL` 及分层扩展），鉴权头走 `unredirected_hdrs` 防 `302` 泄密，缺能力默认 `ModelFeatureUnsupportedError` fail-closed，嵌套厂商选项走深合并且日志自动脱敏密钥（见 [model_router_failover_guard.py](../../snippets/model_router_failover_guard.py)）。
- [ ] 路由器前置过滤 `rpm <= 0` 或 `tpm <= 0` 摘流节点、核对上下文容量与能力矩阵，分类前剥离框架注入块并隔离主会话、子 Agent 与后台摘要的亲和性键，部署删除后自动失效旧 pin。
- [ ] 三态熔断器采用单调时钟与 `max(old_deadline, new_deadline)` 单调延后冷却，解析设好上限的 `Retry-After`，`HALF_OPEN` 限单探针防惊群。仅 `429`/`408`/`5xx`/传输与凭证刷新异常计入健康度，4xx 客户端错不冷却健康节点，且仅查当前候选分组冷却态。
- [ ] 流式请求严格按「首个有效内容/工具增量提交客户端」划分切备边界：首包前保活帧不重置 TTFT，失败关旧流、记真实底层错、禁重呼失败节点并带回备节点 `resolved_output_mode`；首包后断流直接返回 `PARTIAL_STREAM_ERROR` 不静默重放，并发槽位全程跟紧流周期且客户端早退级联 `aclose()` 并准确归属 `served_endpoint_id` 账单。
- [ ] Strict Schema 规范化递归覆盖 `$defs`/`definitions`、保留递归 `$ref`、先做 URI `%20` 解码且不修改调用方入参；回程先判 `finish_reason="length"` 截断短路，再抗单围栏安全提取（拒 `NaN`/重复键/`__proto__`、默认拒尾随文本并保完整原文）（见 [structured_output_schema_guard.py](../../snippets/structured_output_schema_guard.py)）。
- [ ] 结构化输出必过客户端确定性 Schema 强校验（严分 `bool` 与 `integer`）、按原始 Schema 递归剥离合成 `null` 并跑业务不变式复核；自修正严格锁死 `max_repairs <= 1~2`、连续同错早停，且纠偏反馈强制走 `role="user"` 围栏绝不进 `developer`/`system`。

> 本章整理自 [AI Agent 应用开发体系大全](https://github.com/xqnode/ai-agent-atlas)（作者：**程序员青戈** · 延伸高并发流式网关、三态熔断与多进程微厘预算实战见 [企业级 AI 网关 AegisGate 实战专题](https://ai.codenice.cn/courses/ai-gateway?utm_source=github&utm_medium=chapter06&utm_campaign=ai-agent-atlas)）。

继续阅读：[第二卷 · 编排、协作与模型层导览](README.md) · [上一章：Multi-Agent 多智能体协作与拆分红线](05-multi-agent-collaboration-and-boundaries.md) · [下一章：Streaming 流式断连止损与人工审批（HITL）](../03-interaction-and-safety/07-streaming-disconnect-and-hitl.md) · [手机端：Model Router 架构速览](../../diagrams/system-design-12-modules/08.png) · [高频面试 20 题速答](../../interview/top-20-questions.md)
