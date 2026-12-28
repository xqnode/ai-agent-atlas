<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { withBase } from 'vitepress'
import atlasData from '@atlas-data'
import AtlasLayerArt from './AtlasLayerArt.vue'
import {
  clearLastRead,
  loadLastRead,
  type LastReadEntry,
} from '../composables/useAtlasUI'

interface ModuleItem {
  id: string
  num: string
  name: string
  zhName: string
  status: string
  pain: string
  chapterRoute: string
  chapterLabel: string
  diagramRoute: string
  diagramLabel: string
  codeRoute: string
  codeLabel: string
  extraCodeRoute: string | null
  extraCodeLabel: string | null
}

interface LayerGroup {
  id: string
  code: string
  name: string
  subtitle: string
  volumeRoute: string
  modules: ModuleItem[]
}

const stats = atlasData.stats
const fourLayers = atlasData.fourLayers as LayerGroup[]
const allModules = fourLayers.flatMap((l) => l.modules.map((m) => ({ ...m, layer: l })))

/* ---------- Continue Reading (localStorage) ---------- */
const lastRead = ref<LastReadEntry | null>(null)
onMounted(() => {
  lastRead.value = loadLastRead()
})

function dismissLastRead() {
  clearLastRead()
  lastRead.value = null
}

/* ---------- Hero Interactive Live Runtime Inspector ---------- */
const heroDemos = [
  {
    id: 'harness',
    label: 'Harness 断点恢复',
    tone: 'runtime',
    cmd: 'python snippets/harness_durable_checkpoint_guard.py',
    badge: 'L4 · 围栏续跑',
    traces: [
      { tag: 'WAL', text: '工作区外置 SQLite 检查点落盘，隔离模型写权限', status: 'ok' },
      { tag: 'LEASE', text: '旧 Worker A (epoch=1) 回写被单调围栏令牌拦截', status: 'guard' },
      { tag: 'VERIFY', text: '外部真库核验与副作用对账全过 → verified_done', status: 'ok' },
    ],
    chapterRoute: '/book/04-runtime-and-evals/10-harness-engineering-and-checkpoint-recovery/',
    chapterLabel: '精读第 10 章',
    snippetRoute: '/snippets/harness_durable_checkpoint_guard/',
    snippetLabel: '查看源码',
  },
  {
    id: 'kv-cache',
    label: 'KV Cache 守卫',
    tone: 'input',
    cmd: 'python snippets/prompt_cache_budget.py',
    badge: 'L1 · 前缀缓存',
    traces: [
      { tag: 'PREFIX', text: 'System Prompt + 工具 Schema 静态锁定，缓存命中 91.4%', status: 'ok' },
      { tag: 'ATOM', text: '按 tool_call_id 打包原子组，禁止截断半截工具调用', status: 'ok' },
      { tag: 'HYST', text: '88% 水位触发滞回折叠至 62%，避免逐轮缓存击穿', status: 'guard' },
    ],
    chapterRoute: '/book/01-input-and-knowledge/01-context-and-kv-cache/',
    chapterLabel: '精读第 01 章',
    snippetRoute: '/snippets/prompt_cache_budget/',
    snippetLabel: '查看源码',
  },
  {
    id: 'rag-acl',
    label: 'RAG 租户隔离',
    tone: 'orchestration',
    cmd: 'python starters/01-rag-hybrid-acl/run_demo.py',
    badge: 'L1 · 检索防越权',
    traces: [
      { tag: 'SQL', text: 'WHERE tenant_id = :ctx 前置过滤，跨租户泄露 = 0', status: 'ok' },
      { tag: 'HYBRID', text: 'BM25 + 向量 RRF 融合召回，精准订单编号不漏召', status: 'ok' },
      { tag: 'CITE', text: '句级引用校验拦下无依据幻觉句，Hit@3 = 100%', status: 'guard' },
    ],
    chapterRoute: '/book/01-input-and-knowledge/02-enterprise-rag-and-grounding/',
    chapterLabel: '精读第 02 章',
    snippetRoute: '/starters/01-rag-hybrid-acl/',
    snippetLabel: '运行模板 01',
  },
  {
    id: 'hitl',
    label: 'HITL 审批幂等',
    tone: 'safety',
    cmd: 'python starters/02-agent-hitl-idempotent/run_demo.py',
    badge: 'L3 · 写操作防重',
    traces: [
      { tag: 'PAUSE', text: '高危退款写库触发代码级暂停，绝不靠 Prompt 软约束', status: 'guard' },
      { tag: 'LOCK', text: '8 线程并发重复回调，单事务幂等键锁死仅扣款 1 次', status: 'ok' },
      { tag: 'ABORT', text: '客户端 SSE 断连同步触发 AbortSignal，立即止损计费', status: 'ok' },
    ],
    chapterRoute: '/book/03-interaction-and-safety/07-streaming-disconnect-and-hitl/',
    chapterLabel: '精读第 07 章',
    snippetRoute: '/starters/02-agent-hitl-idempotent/',
    snippetLabel: '运行模板 02',
  },
]

const activeHeroId = ref(heroDemos[0].id)
const activeHero = computed(() => heroDemos.find((d) => d.id === activeHeroId.value) || heroDemos[0])

/* ---------- 4 Iconic Layer Cards (Mineral Gouache Artwork) ---------- */
const layerCards = computed(() => {
  const artMeta: Record<
    string,
    {
      artKind: string
      shortName: string
      enLine: string
      tag: string
      scope: string
      chapters: string
      snippets: string
      defaultMod: string
    }
  > = {
    L1: {
      artKind: 'input',
      shortName: '输入与知识层',
      enLine: 'Context · RAG · Memory',
      tag: '第 01–03 章',
      scope: '前缀缓存、混合检索 SQL 租户隔离与 4 层长期记忆防投毒',
      chapters: '3 章精读',
      snippets: '6 段守卫源码',
      defaultMod: 'context',
    },
    L2: {
      artKind: 'orchestration',
      shortName: '编排与模型层',
      enLine: 'Orchestration · Multi-Agent · Router',
      tag: '第 04–06 章',
      scope: '8 种编排模式、多智能体隔离边界与结构化输出路由容灾',
      chapters: '3 章精读',
      snippets: '6 段守卫源码',
      defaultMod: 'orchestration',
    },
    L3: {
      artKind: 'safety',
      shortName: '交互与安全层',
      enLine: 'Streaming · HITL · MCP · Sandbox',
      tag: '第 07–09 章',
      scope: '流式断连止损、代码级审批幂等、MCP 协议与 NL2SQL 沙箱',
      chapters: '3 章精读',
      snippets: '7 段守卫源码',
      defaultMod: 'streaming',
    },
    L4: {
      artKind: 'runtime',
      shortName: '运行与评测层',
      enLine: 'Harness · Observability · Evals',
      tag: '第 10 章 + 导览',
      scope: 'Harness 4 层底座、跨重启围栏恢复、可观测追踪与离线评测',
      chapters: '第 10 章 + 卷览',
      snippets: '2 段守卫源码',
      defaultMod: 'harness',
    },
  }
  return fourLayers.map((layer) => ({
    ...layer,
    ...(artMeta[layer.code] || artMeta.L1),
  }))
})

/* ---------- 4-Layer × 12-Module Interactive Architecture Map ---------- */
const selectedModuleId = ref('harness')
const selectedModule = computed(
  () => allModules.find((m) => m.id === selectedModuleId.value) || allModules[0],
)

function selectLayer(defaultMod: string) {
  selectedModuleId.value = defaultMod
}

/* ---------- 3-Min Framed Quickstart Showcase ---------- */
const starters = [
  {
    id: 's1',
    label: '模板 01 · RAG 隔离',
    file: 'starters/01-rag-hybrid-acl/run_demo.py',
    cmd: 'python starters/01-rag-hybrid-acl/run_demo.py',
    code: `# 查询层前置租户隔离 + BM25/向量 RRF 融合 + 句级引用校验
results = hybrid_search(query="ORD-9042 退款规则", tenant_id="tenant_a", top_k=3)
assert all(doc.tenant_id == "tenant_a" for doc in results)
# Output: Hit@3 = 100.0% | cross_tenant_leaks = 0 | ungrounded_claims = 0`,
    route: '/starters/01-rag-hybrid-acl/',
  },
  {
    id: 's2',
    label: '模板 02 · HITL 幂等',
    file: 'starters/02-agent-hitl-idempotent/run_demo.py',
    cmd: 'python starters/02-agent-hitl-idempotent/run_demo.py',
    code: `# 代码层审批暂停 + 单事务幂等锁（8 线程并发压测仅执行 1 次写库）
decision = gate.submit_write(idempotency_key="refund:ORD-9042", amount=260)
assert ledger.committed_count("refund:ORD-9042") == 1
# Output: threads=8 | executed=1 | deduplicated=7 | stale_evidence_blocked=1`,
    route: '/starters/02-agent-hitl-idempotent/',
  },
  {
    id: 's3',
    label: `单文件守卫自检（${stats.snippetCount} 段）`,
    file: 'snippets/harness_durable_checkpoint_guard.py',
    cmd: 'python snippets/harness_durable_checkpoint_guard.py',
    code: `# 全部 ${stats.snippetCount} 段开源 PR 防坑守卫均零第三方依赖，直接 python 运行离线断言
plan = store_b.resume_after_crash(run_id, worker_id="worker-b")
assert plan.lease.fencing_token == 2  # 旧 Worker A epoch=1 已被围栏拦截
# Output: [PASS] 12/12 durable checkpoint & fencing assertions passed`,
    route: '/snippets/',
  },
]
const activeStarterId = ref(starters[0].id)
const activeStarter = computed(
  () => starters.find((s) => s.id === activeStarterId.value) || starters[0],
)
const copiedCmd = ref(false)

async function copyStarterCmd() {
  const text = activeStarter.value.cmd
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
    } else {
      const ta = document.createElement('textarea')
      ta.value = text
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      ta.select()
      document.execCommand('copy')
      document.body.removeChild(ta)
    }
    copiedCmd.value = true
    window.setTimeout(() => {
      copiedCmd.value = false
    }, 1800)
  } catch {
    copiedCmd.value = false
  }
}

/* ---------- 6 Bespoke Mechanism Mini-UI Cards (Zero Old 3:4 PNGs) ---------- */
const mechanisms = [
  {
    kind: 'kv-cache',
    title: '前缀缓存与滞回压缩',
    desc: '把动态时间戳踢出 System Prompt，按工具原子组安全折叠，避免长对话反复击穿 KV Cache。',
    route: '/book/01-input-and-knowledge/01-context-and-kv-cache/',
    linkLabel: '第 01 章 · 上下文工程',
  },
  {
    kind: 'rag-acl',
    title: 'SQL 租户隔离与句级核验',
    desc: '在 SQL 检索层强制注入 tenant_id 过滤，叠加 BM25 + 向量混合召回与句级引用核验。',
    route: '/book/01-input-and-knowledge/02-enterprise-rag-and-grounding/',
    linkLabel: '第 02 章 · 企业级 RAG',
  },
  {
    kind: 'orchestration',
    title: '编排状态机与四维预算熔断',
    desc: '用有界状态机管住 ReAct 死循环，对步数、工具调用、Token 与费用设跨轮原子预算硬闸。',
    route: '/book/02-orchestration-and-model/04-agent-lifecycle-and-orchestration-patterns/',
    linkLabel: '第 04 章 · 编排与熔断',
  },
  {
    kind: 'streaming-hitl',
    title: '流式断连止损与人工审批',
    desc: '客户端断连立刻上游止损，所有高危写库走代码级审批暂停、过期证据拦截与幂等锁。',
    route: '/book/03-interaction-and-safety/07-streaming-disconnect-and-hitl/',
    linkLabel: '第 07 章 · 流式与 HITL',
  },
  {
    kind: 'nl2sql-sandbox',
    title: 'NL2SQL 词法白名单与沙箱',
    desc: 'AST 词法层只放行只读 SELECT，屏蔽多语句与系统表，并在隔离沙箱下执行代码工具。',
    route: '/book/03-interaction-and-safety/09-security-nl2sql-and-sandbox/',
    linkLabel: '第 09 章 · 安全与沙箱',
  },
  {
    kind: 'harness-recovery',
    title: 'Harness 断点与单调围栏租约',
    desc: '外置 SQLite 检查点隔离工作区，靠单调递增 fencing token 防僵尸 Worker 覆写与假完成。',
    route: '/book/04-runtime-and-evals/10-harness-engineering-and-checkpoint-recovery/',
    linkLabel: '第 10 章 · Harness 工程',
  },
]

/* ---------- 3-Role Fast Track Switcher ---------- */
const roles = [
  {
    id: 'career',
    label: '校招与跳槽',
    duration: '约 1～2 小时',
    steps: [
      {
        title: '改写简历项目表述',
        desc: '对照 7 张红黑改写图鉴去掉空泛百分比，用投前 5 问逐项核对技术深度。',
        links: [
          { label: '简历改写图鉴', route: '/diagrams/resume-rewrite/' },
          { label: '投前自检 5 问', route: '/interview/resume-checklist/' },
        ],
      },
      {
        title: '过一遍高频面试 20 题',
        desc: '前 10 题校对原理边界，后 10 题集中处理 RAG 越权、幂等写库与流式断连追问。',
        links: [{ label: '高频面试 20 题', route: '/interview/top-20-questions/' }],
      },
      {
        title: '本机跑通两套可验证模板',
        desc: '3 分钟跑出 Hit@3、跨租户 0 泄露与 8 线程并发幂等日志，给简历补实测数据。',
        links: [
          { label: '模板 01 · RAG 隔离', route: '/starters/01-rag-hybrid-acl/' },
          { label: '模板 02 · HITL 幂等', route: '/starters/02-agent-hitl-idempotent/' },
        ],
      },
    ],
  },
  {
    id: 'backend',
    label: '后端转 AI 落地',
    duration: '约半天',
    steps: [
      {
        title: '建立四层架构边界',
        desc: '先读卷首导览与 12 模块设计图，分清老后端复用部分与 AI 增量层。',
        links: [
          { label: '卷首导览', route: '/book/00-start/' },
          { label: '12 模块设计图鉴', route: '/diagrams/system-design-12-modules/' },
        ],
      },
      {
        title: '跑通最小生产工程骨架',
        desc: '零第三方依赖运行混合检索权限过滤、代码层审批暂停与过期证据拦截。',
        links: [
          { label: '模板 01 · 混合检索', route: '/starters/01-rag-hybrid-acl/' },
          { label: '模板 02 · 审批暂停', route: '/starters/02-agent-hitl-idempotent/' },
        ],
      },
      {
        title: `复用 ${stats.snippetCount} 段防坑源码`,
        desc: '按模块直接站内查阅零依赖 Python 守卫实现，复制到项目并运行单文件自检。',
        links: [{ label: '全部防坑源码', route: '/snippets/' }],
      },
    ],
  },
  {
    id: 'preflight',
    label: '上线前排雷',
    duration: '约 30 分钟',
    steps: [
      {
        title: '逐项过底线核对清单',
        desc: '按 12 模块清单与 6 大生产事故流程图排查当前架构薄弱点。',
        links: [
          { label: '上线底线清单', route: '/book/05-troubleshooting-and-reading/' },
          { label: '6 大生产事故图鉴', route: '/diagrams/production-6-pitfalls/' },
        ],
      },
      {
        title: '复查资损与权限红线',
        desc: '核实 SQL 查询层过滤、NL2SQL 词法白名单、代码级审批与单事务幂等锁。',
        links: [
          { label: '第 09 章 · 安全与沙箱', route: '/book/03-interaction-and-safety/09-security-nl2sql-and-sandbox/' },
          { label: '第 07 章 · 流式与审批', route: '/book/03-interaction-and-safety/07-streaming-disconnect-and-hitl/' },
        ],
      },
      {
        title: '补齐断点恢复与成本控制',
        desc: '核对 KV Cache 4 断点预算、跨重启围栏租约与外部执行校验闭环。',
        links: [
          { label: '第 10 章 · Harness 恢复', route: '/book/04-runtime-and-evals/10-harness-engineering-and-checkpoint-recovery/' },
          { label: '第 01 章 · KV Cache', route: '/book/01-input-and-knowledge/01-context-and-kv-cache/' },
        ],
      },
    ],
  },
]

const activeRoleId = ref(roles[0].id)
const activeRole = computed(() => roles.find((r) => r.id === activeRoleId.value) || roles[0])

/* ---------- 6-Volume Editorial Directory ---------- */
const volumes = [
  { code: '卷首', name: '全局入场与四层 12 模块全景', route: '/book/00-start/' },
  { code: '第一卷', name: '输入与知识：Context、RAG、Memory', route: '/book/01-input-and-knowledge/' },
  { code: '第二卷', name: '编排与模型：8 种模式、多智能体、路由容灾', route: '/book/02-orchestration-and-model/' },
  { code: '第三卷', name: '交互与安全：流式断连、MCP、NL2SQL 与沙箱', route: '/book/03-interaction-and-safety/' },
  { code: '第四卷', name: '运行与评测：Harness 断点恢复、观测、Eval', route: '/book/04-runtime-and-evals/' },
  { code: '第五卷', name: `生产排障清单与 ${stats.snippetCount} 段开源 PR 防坑源码`, route: '/book/05-troubleshooting-and-reading/' },
  { code: '第六卷', name: `简历逐行改写与高频面试 ${stats.interviewQuestionCount} 题`, route: '/book/06-career-and-interview/' },
]
</script>

<template>
  <div class="atlas-home">
    <!-- Continue Reading Bar (only when localStorage has a previous doc) -->
    <div v-if="lastRead" class="atlas-resume-bar">
      <span class="atlas-resume-dot" aria-hidden="true" />
      <span class="atlas-resume-label">上次读到</span>
      <a :href="withBase(lastRead.route)" class="atlas-resume-title">
        {{ lastRead.title }}
      </a>
      <div class="atlas-resume-actions">
        <a :href="withBase(lastRead.route)" class="atlas-resume-go">继续阅读</a>
        <button
          type="button"
          class="atlas-resume-close"
          aria-label="隐藏继续阅读条"
          @click="dismissLastRead"
        >
          ×
        </button>
      </div>
    </div>

    <!-- ==================== 1. FLAGSHIP EDITORIAL HERO ==================== -->
    <section class="atlas-hero">
      <div class="atlas-hero-copy">
        <h1 class="atlas-hero-title">
          <span class="atlas-hero-title-line">AI Agent </span>
          <span class="atlas-hero-title-line">应用开发体系大全</span>
        </h1>
        <p class="atlas-hero-desc">
          开源中文生产级 Agent 工程手册，覆盖四层 12 模块系统架构。收录 {{ stats.chapterCount }} 章开源 PR 故障拆解、{{ stats.diagramSetCount }} 套共 {{ stats.diagramPlateCount }} 张架构图鉴、{{ stats.snippetCount }} 段防坑源码与 {{ stats.starterCount }} 套 Python 3.10+ 零依赖可跑模板。
        </p>
        <div class="atlas-hero-actions">
          <a :href="withBase('/book/')" class="atlas-btn atlas-btn-primary">开始阅读</a>
          <a :href="withBase('/diagrams/')" class="atlas-btn atlas-btn-secondary">浏览图鉴画廊</a>
          <a :href="withBase('/llms.txt')" class="atlas-inline-link">llms.txt ↗</a>
        </div>
      </div>

      <!-- Right: Live Interactive Agent Runtime Guard Workbench -->
      <div class="atlas-hero-workbench" aria-label="生产守卫运行态演示">
        <div class="atlas-wb-window">
          <div class="atlas-wb-header">
            <span class="atlas-wb-cmd">
              <span class="atlas-wb-prompt">$</span> {{ activeHero.cmd }}
            </span>
            <span class="atlas-wb-badge" :class="`tone-${activeHero.tone}`">{{ activeHero.badge }}</span>
          </div>

          <div class="atlas-wb-traces">
            <div v-for="tr in activeHero.traces" :key="tr.tag" class="atlas-wb-trace-row">
              <span class="atlas-wb-tag" :class="tr.status">{{ tr.tag }}</span>
              <span class="atlas-wb-text">{{ tr.text }}</span>
            </div>
          </div>

          <div class="atlas-wb-footer">
            <div class="atlas-wb-links">
              <a :href="withBase(activeHero.chapterRoute)" class="atlas-inline-link">{{ activeHero.chapterLabel }} →</a>
              <a :href="withBase(activeHero.snippetRoute)" class="atlas-inline-link">{{ activeHero.snippetLabel }}</a>
            </div>
            <span class="atlas-wb-runtime">Python 3.10+ · 零依赖离线实跑</span>
          </div>
        </div>

        <div class="atlas-wb-tabs" role="tablist" aria-label="切换生产守卫示例">
          <button
            v-for="demo in heroDemos"
            :key="demo.id"
            type="button"
            role="tab"
            :aria-selected="activeHeroId === demo.id"
            class="atlas-wb-tab"
            :class="{ active: activeHeroId === demo.id }"
            @click="activeHeroId = demo.id"
          >
            <span class="atlas-tone-dot" :class="`tone-${demo.tone}`" aria-hidden="true" />
            <span>{{ demo.label }}</span>
          </button>
        </div>
      </div>
    </section>

    <!-- ==================== 2. FOUR LAYERS ARTWORK + 12-MODULE MAP ==================== -->
    <section id="sec-arch-map" class="atlas-section">
      <div class="atlas-section-head">
        <div>
          <h2 class="atlas-section-title">四层 12 模块架构地图</h2>
          <p class="atlas-section-sub">
            按“输入与知识 → 编排与模型 → 交互与安全 → 运行与评测”四层组织全书；点击任意层或模块，直接定位真实故障场景、对应章节与防坑源码。
          </p>
        </div>
        <a :href="withBase('/diagrams/system-design-12-modules/')" class="atlas-inline-link">
          12 模块完整图鉴 →
        </a>
      </div>

      <!-- 4 Mineral Gouache Artwork Cards -->
      <div class="atlas-layer-cards">
        <button
          v-for="card in layerCards"
          :key="card.id"
          type="button"
          class="atlas-layer-card"
          :class="{ active: selectedModule.layer.id === card.id }"
          @click="selectLayer(card.defaultMod)"
        >
          <AtlasLayerArt variant="layer" :kind="card.artKind" />
          <div class="atlas-layer-card-body">
            <div class="atlas-layer-card-top">
              <strong class="atlas-layer-card-name">{{ card.shortName }}</strong>
              <span class="atlas-layer-card-tag">{{ card.tag }}</span>
            </div>
            <div class="atlas-layer-card-en">{{ card.enLine }}</div>
            <p class="atlas-layer-card-scope">{{ card.scope }}</p>
            <div class="atlas-layer-card-foot">
              <span>{{ card.chapters }}</span>
              <span>{{ card.snippets }}</span>
            </div>
          </div>
        </button>
      </div>

      <!-- Interactive 12-Module Selector + Clean Inspector -->
      <div class="atlas-arch-shell">
        <div class="atlas-arch-matrix">
          <div
            v-for="layer in fourLayers"
            :key="layer.id"
            class="atlas-arch-row"
            :class="`layer-${layer.code.toLowerCase()}`"
          >
            <div class="atlas-arch-row-head">
              <span class="atlas-tone-dot" :class="`layer-${layer.code.toLowerCase()}`" aria-hidden="true" />
              <span class="atlas-arch-row-name">{{ layer.name }}</span>
            </div>
            <div class="atlas-arch-tiles">
              <button
                v-for="mod in layer.modules"
                :key="mod.id"
                type="button"
                class="atlas-arch-tile"
                :class="{ active: selectedModuleId === mod.id }"
                @click="selectedModuleId = mod.id"
              >
                <span class="atlas-tile-zh">{{ mod.zhName }}</span>
                <span class="atlas-tile-en">
                  {{ mod.name }}<template v-if="mod.status !== '已完稿'"> · 导览</template>
                </span>
              </button>
            </div>
          </div>
        </div>

        <aside class="atlas-arch-inspector" aria-live="polite">
          <div class="atlas-inspector-layer">
            <span class="atlas-tone-dot" :class="`layer-${selectedModule.layer.code.toLowerCase()}`" aria-hidden="true" />
            <span>{{ selectedModule.layer.name }}</span>
          </div>
          <h3 class="atlas-inspector-title">{{ selectedModule.zhName }}</h3>
          <p class="atlas-inspector-pain">{{ selectedModule.pain }}</p>

          <div class="atlas-inspector-links">
            <a :href="withBase(selectedModule.chapterRoute)" class="atlas-btn atlas-btn-primary atlas-btn-block">
              {{ selectedModule.chapterLabel }}
            </a>
            <a :href="withBase(selectedModule.diagramRoute)" class="atlas-inspector-sublink">
              <span>配套图鉴 · {{ selectedModule.diagramLabel }}</span>
              <span aria-hidden="true">→</span>
            </a>
            <a :href="withBase(selectedModule.codeRoute)" class="atlas-inspector-sublink">
              <span>防坑源码 · {{ selectedModule.codeLabel }}</span>
              <span aria-hidden="true">→</span>
            </a>
            <a
              v-if="selectedModule.extraCodeRoute"
              :href="withBase(selectedModule.extraCodeRoute)"
              class="atlas-inspector-sublink"
            >
              <span>延伸守卫 · {{ selectedModule.extraCodeLabel }}</span>
              <span aria-hidden="true">→</span>
            </a>
          </div>
        </aside>
      </div>
    </section>

    <!-- ==================== 3. FRAMED 3-MIN QUICKSTART SHOWCASE ==================== -->
    <section id="sec-quickstart" class="atlas-section">
      <span id="3-分钟本机跑通" class="atlas-compat-anchor" aria-hidden="true" />
      <div class="atlas-qs-showcase">
        <div class="atlas-qs-mat">
          <div class="atlas-qs-window">
            <div class="atlas-qs-bar">
              <div class="atlas-qs-tabs" role="tablist" aria-label="切换可跑代码模板">
                <button
                  v-for="st in starters"
                  :key="st.id"
                  type="button"
                  role="tab"
                  :aria-selected="activeStarterId === st.id"
                  class="atlas-qs-tab"
                  :class="{ active: activeStarterId === st.id }"
                  @click="activeStarterId = st.id"
                >
                  {{ st.label }}
                </button>
              </div>
              <button type="button" class="atlas-qs-copy" @click="copyStarterCmd">
                {{ copiedCmd ? '已复制命令' : '复制命令' }}
              </button>
            </div>

            <div class="atlas-qs-cmd-strip">
              <span class="atlas-wb-prompt">$</span>
              <code>{{ activeStarter.cmd }}</code>
            </div>

            <div class="atlas-qs-code-pane">
              <div class="atlas-qs-file">{{ activeStarter.file }}</div>
              <pre><code>{{ activeStarter.code }}</code></pre>
            </div>
          </div>
        </div>

        <div class="atlas-qs-copy-col">
          <h2 class="atlas-section-title">3 分钟免 Key 本机跑通</h2>
          <p class="atlas-qs-lead">
            无需申请大模型 API Key、无需安装第三方包。克隆仓库后直接用本机 Python 3.10+ 运行离线模板与单文件守卫，现场验证租户隔离、并发幂等与断点围栏恢复。
          </p>
          <div class="atlas-qs-links">
            <a :href="withBase('/starters/01-rag-hybrid-acl/')" class="atlas-inline-link">模板 01 · RAG 混合检索与租户隔离 →</a>
            <a :href="withBase('/starters/02-agent-hitl-idempotent/')" class="atlas-inline-link">模板 02 · HITL 审批暂停与幂等写库 →</a>
            <a :href="withBase('/snippets/')" class="atlas-inline-link">站内直读全部 {{ stats.snippetCount }} 段防坑源码 →</a>
          </div>
        </div>
      </div>
    </section>

    <!-- ==================== 4. EXPLORE 6 CORE MECHANISMS (BESPOKE SVG MINI-UIs) ==================== -->
    <section class="atlas-section">
      <span id="核心图鉴预览" class="atlas-compat-anchor" aria-hidden="true" />
      <div class="atlas-section-head">
        <div>
          <h2 class="atlas-section-title">探索核心生产机制</h2>
          <p class="atlas-section-sub">
            将线上高频故障拆解为可验证的代码原语与机制图解，每一项均附真实开源 PR 证据与站内可执行守卫。
          </p>
        </div>
        <a :href="withBase('/diagrams/')" class="atlas-inline-link">
          查看全部 {{ stats.diagramSetCount }} 套图鉴（{{ stats.diagramPlateCount }} 张）→
        </a>
      </div>

      <div class="atlas-mech-grid">
        <a
          v-for="item in mechanisms"
          :key="item.kind"
          :href="withBase(item.route)"
          class="atlas-mech-card"
        >
          <AtlasLayerArt variant="mechanism" :kind="item.kind" />
          <div class="atlas-mech-body">
            <h3 class="atlas-mech-title">{{ item.title }}</h3>
            <p class="atlas-mech-desc">{{ item.desc }}</p>
            <span class="atlas-mech-link">{{ item.linkLabel }} →</span>
          </div>
        </a>
      </div>
    </section>

    <!-- ==================== 5. READING TRACKS + 6-VOLUME EDITORIAL DIRECTORY ==================== -->
    <section id="sec-roles" class="atlas-section atlas-section-rule">
      <span id="速通路线" class="atlas-compat-anchor" aria-hidden="true" />
      <span id="全书-6-卷体系目录" class="atlas-compat-anchor" aria-hidden="true" />

      <div class="atlas-editorial-split">
        <!-- Left: Numbered Reading Tracks -->
        <div class="atlas-tracks-col">
          <div class="atlas-col-head">
            <h2 class="atlas-section-title">按目标选择路线</h2>
            <span class="atlas-col-meta">{{ activeRole.duration }}</span>
          </div>

          <div class="atlas-role-tabs" role="tablist" aria-label="选择阅读角色">
            <button
              v-for="role in roles"
              :key="role.id"
              type="button"
              role="tab"
              :aria-selected="activeRoleId === role.id"
              class="atlas-role-tab"
              :class="{ active: activeRoleId === role.id }"
              @click="activeRoleId = role.id"
            >
              {{ role.label }}
            </button>
          </div>

          <ol class="atlas-steps-list">
            <li v-for="(step, idx) in activeRole.steps" :key="step.title" class="atlas-step-row">
              <span class="atlas-step-num">{{ idx + 1 }}</span>
              <div class="atlas-step-body">
                <h3 class="atlas-step-title">{{ step.title }}</h3>
                <p class="atlas-step-desc">{{ step.desc }}</p>
                <div class="atlas-step-links">
                  <a
                    v-for="lk in step.links"
                    :key="lk.route"
                    :href="withBase(lk.route)"
                    class="atlas-inline-link"
                  >
                    {{ lk.label }}
                  </a>
                </div>
              </div>
            </li>
          </ol>
        </div>

        <!-- Right: Borderless 6-Volume Index -->
        <div class="atlas-volumes-col">
          <div class="atlas-col-head">
            <h2 class="atlas-section-title">全书 6 卷目录</h2>
            <a :href="withBase('/book/')" class="atlas-inline-link">完整导览 →</a>
          </div>

          <div class="atlas-vol-list">
            <a
              v-for="vol in volumes"
              :key="vol.route"
              :href="withBase(vol.route)"
              class="atlas-vol-row"
            >
              <span class="atlas-vol-code">{{ vol.code }}</span>
              <span class="atlas-vol-name">{{ vol.name }}</span>
              <span class="atlas-vol-arrow" aria-hidden="true">→</span>
            </a>
          </div>
        </div>
      </div>
    </section>

    <!-- ==================== 6. EXTENDED RESOURCES & BOUNDARIES ==================== -->
    <section class="atlas-section atlas-section-rule atlas-section-last">
      <span id="能力边界说明" class="atlas-compat-anchor" aria-hidden="true" />
      <span id="持续更新路线图" class="atlas-compat-anchor" aria-hidden="true" />
      <span id="架构拆解与延伸实战" class="atlas-compat-anchor" aria-hidden="true" />

      <h2 class="atlas-section-title atlas-res-heading">其他资源与延伸实战</h2>
      <div class="atlas-res-grid">
        <a :href="withBase('/diagrams/')" class="atlas-res-item">
          <strong>高清图鉴画廊（{{ stats.diagramSetCount }} 套）</strong>
          <span>按 6 卷整理的 {{ stats.diagramPlateCount }} 张架构与求职拆解展板</span>
        </a>
        <a :href="withBase('/snippets/')" class="atlas-res-item">
          <strong>防坑源码库（{{ stats.snippetCount }} 段）</strong>
          <span>站内 Shiki 高亮直读，覆盖主流框架真实故障 PR</span>
        </a>
        <a :href="withBase('/interview/top-20-questions/')" class="atlas-res-item">
          <strong>面试与简历通关（{{ stats.interviewQuestionCount }} 题）</strong>
          <span>一二面连环追问直答、简历红黑对照与投前 5 问</span>
        </a>
        <a
          href="https://ai.codenice.cn/?utm_source=github&utm_medium=readme&utm_campaign=ai-agent-atlas"
          target="_blank"
          rel="noopener"
          class="atlas-res-item"
        >
          <strong>青戈 AI 小栈 ↗</strong>
          <span>作者「程序员青戈」维护的企业级实战项目与延伸教程</span>
        </a>
      </div>

      <p class="atlas-boundary-note">
        本手册由 <strong>程序员青戈</strong> 基于 <strong>ai-agent-atlas</strong> 持续开源维护（MIT 协议，Python 3.10+ 零第三方依赖，可配合 <a href="https://ai.codenice.cn/" target="_blank" rel="noopener" class="atlas-inline-link">ai.codenice.cn</a> 延伸实战）。文中代码默认使用离线可控数据演示机制边界，切入真实模型请按 <code>LLM_*</code> 环境变量规范接入。
      </p>
    </section>
  </div>
</template>
