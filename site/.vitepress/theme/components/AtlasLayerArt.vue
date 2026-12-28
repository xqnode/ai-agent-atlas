<script setup lang="ts">
/**
 * Bespoke editorial architectural SVG illustrations for the Home page:
 * - variant="layer": 4 mineral-gouache sculptural layer plates (L1–L4)
 * - variant="mechanism": 6 crisp miniature UI schematic diagrams replacing old portrait PNGs
 */
defineProps<{
  variant: 'layer' | 'mechanism'
  kind: string
}>()
</script>

<template>
  <!-- ==================== 4 LAYER EDITORIAL PLATES ==================== -->
  <div v-if="variant === 'layer'" class="atlas-layer-plate" :class="`tone-${kind}`" aria-hidden="true">
    <!-- L1: Input & Knowledge (Periwinkle Slate — Context Stack + Precision Prism + Memory Rings) -->
    <svg v-if="kind === 'input'" viewBox="0 0 320 180" fill="none" xmlns="http://www.w3.org/2000/svg">
      <!-- Subtle architectural grid dots -->
      <circle cx="42" cy="34" r="1.5" fill="#1C2230" opacity="0.16" />
      <circle cx="278" cy="34" r="1.5" fill="#1C2230" opacity="0.16" />
      <circle cx="42" cy="146" r="1.5" fill="#1C2230" opacity="0.16" />
      <circle cx="278" cy="146" r="1.5" fill="#1C2230" opacity="0.16" />
      <!-- Back offset paper sheets (Context Prefix Layers) -->
      <rect x="86" y="42" width="96" height="68" rx="10" fill="#FFFFFF" fill-opacity="0.48" stroke="#1C2230" stroke-width="1.4" />
      <rect x="74" y="54" width="96" height="68" rx="10" fill="#FFFFFF" fill-opacity="0.78" stroke="#1C2230" stroke-width="1.5" />
      <rect x="62" y="66" width="96" height="68" rx="10" fill="#FFFFFF" stroke="#1C2230" stroke-width="1.6" />
      <!-- Inner structured lines on front card -->
      <rect x="76" y="81" width="38" height="6" rx="3" fill="#466399" fill-opacity="0.72" />
      <line x1="76" y1="98" x2="140" y2="98" stroke="#1C2230" stroke-width="1.5" stroke-linecap="round" opacity="0.65" />
      <line x1="76" y1="110" x2="126" y2="110" stroke="#1C2230" stroke-width="1.5" stroke-linecap="round" opacity="0.38" />
      <line x1="76" y1="121" x2="112" y2="121" stroke="#1C2230" stroke-width="1.5" stroke-linecap="round" opacity="0.25" />
      <!-- Precision RAG / ACL Filter Beam & Concentric Memory Rings -->
      <path d="M168 100H194" stroke="#1C2230" stroke-width="1.5" stroke-dasharray="3 3" stroke-linecap="round" />
      <circle cx="226" cy="100" r="34" fill="#FFFFFF" fill-opacity="0.32" stroke="#1C2230" stroke-width="1.3" stroke-dasharray="4 3" />
      <circle cx="226" cy="100" r="22" fill="#FFFFFF" fill-opacity="0.72" stroke="#1C2230" stroke-width="1.5" />
      <circle cx="226" cy="100" r="9" fill="#1C2230" />
      <circle cx="226" cy="100" r="3" fill="#FFFFFF" />
      <!-- Orbiting verified signal nodes -->
      <circle cx="249" cy="76" r="4.5" fill="#FFFFFF" stroke="#1C2230" stroke-width="1.5" />
      <circle cx="204" cy="123" r="4" fill="#466399" stroke="#1C2230" stroke-width="1.4" />
    </svg>

    <!-- L2: Orchestration & Model (Warm Sandstone Clay — StateGraph Orbit + Failover Switch) -->
    <svg v-else-if="kind === 'orchestration'" viewBox="0 0 320 180" fill="none" xmlns="http://www.w3.org/2000/svg">
      <!-- Graceful orbital trajectory arcs -->
      <ellipse cx="160" cy="92" rx="88" ry="44" stroke="#261D17" stroke-width="1.3" stroke-dasharray="4 4" opacity="0.32" />
      <path d="M84 102C108 58 148 48 192 64" stroke="#261D17" stroke-width="1.6" stroke-linecap="round" />
      <path d="M126 122C162 134 206 120 236 86" stroke="#261D17" stroke-width="1.6" stroke-linecap="round" />
      <!-- Central Router Hub -->
      <circle cx="160" cy="90" r="26" fill="#FFFFFF" stroke="#261D17" stroke-width="1.7" />
      <circle cx="160" cy="90" r="14" fill="#E8C6AE" stroke="#261D17" stroke-width="1.4" />
      <path d="M154 90L159 95L167 85" stroke="#261D17" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" />
      <!-- Satellite Agent / Model Nodes -->
      <rect x="66" y="88" width="32" height="32" rx="9" fill="#FFFFFF" stroke="#261D17" stroke-width="1.5" />
      <circle cx="82" cy="104" r="5" fill="#261D17" />
      <rect x="220" y="64" width="34" height="34" rx="9" fill="#FFFFFF" stroke="#261D17" stroke-width="1.5" />
      <rect x="230" y="74" width="14" height="14" rx="3.5" fill="#B56D4A" stroke="#261D17" stroke-width="1.3" />
      <circle cx="192" cy="54" r="10" fill="#FFFFFF" stroke="#261D17" stroke-width="1.5" />
      <circle cx="192" cy="54" r="3.5" fill="#261D17" />
      <circle cx="122" cy="126" r="10" fill="#FFFFFF" stroke="#261D17" stroke-width="1.5" />
      <circle cx="122" cy="126" r="3.5" fill="#B56D4A" />
      <!-- Connector rays -->
      <line x1="98" y1="100" x2="134" y2="93" stroke="#261D17" stroke-width="1.5" stroke-linecap="round" />
      <line x1="186" y1="87" x2="220" y2="82" stroke="#261D17" stroke-width="1.5" stroke-linecap="round" />
    </svg>

    <!-- L3: Interaction & Safety (Eucalyptus Sage — Live Stream Wave + Approval Gate + Sandbox Frame) -->
    <svg v-else-if="kind === 'safety'" viewBox="0 0 320 180" fill="none" xmlns="http://www.w3.org/2000/svg">
      <!-- Streaming signal wave entering from left -->
      <path d="M46 92C58 72 70 72 82 92C94 112 106 112 118 92" stroke="#1A261F" stroke-width="1.8" stroke-linecap="round" />
      <circle cx="46" cy="92" r="3.5" fill="#1A261F" />
      <!-- Architectural Checkpoint Arch (HITL Gate) -->
      <rect x="128" y="46" width="66" height="90" rx="33" fill="#FFFFFF" fill-opacity="0.88" stroke="#1A261F" stroke-width="1.7" />
      <rect x="139" y="57" width="44" height="68" rx="22" fill="#DCEAE1" stroke="#1A261F" stroke-width="1.3" stroke-dasharray="3 3" />
      <!-- Center pause / approval emblem -->
      <circle cx="161" cy="91" r="14" fill="#1A261F" />
      <rect x="156" y="85" width="3.5" height="12" rx="1.5" fill="#FFFFFF" />
      <rect x="162.5" y="85" width="3.5" height="12" rx="1.5" fill="#FFFFFF" />
      <!-- Sandboxed execution output card on right -->
      <path d="M194 92H214" stroke="#1A261F" stroke-width="1.6" stroke-linecap="round" />
      <rect x="214" y="64" width="58" height="56" rx="10" fill="#FFFFFF" stroke="#1A261F" stroke-width="1.6" />
      <path d="M233 92L240 99L254 84" stroke="#316A4F" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" />
      <!-- Subtle corner sandbox markers -->
      <path d="M222 72H228M222 72V78" stroke="#1A261F" stroke-width="1.3" stroke-linecap="round" opacity="0.45" />
      <path d="M264 112H258M264 112V106" stroke="#1A261F" stroke-width="1.3" stroke-linecap="round" opacity="0.45" />
    </svg>

    <!-- L4: Runtime & Evals (Dusk Wisteria — Durable Checkpoint Ledger + Fencing Lock + Eval Gauge) -->
    <svg v-else viewBox="0 0 320 180" fill="none" xmlns="http://www.w3.org/2000/svg">
      <!-- Durable timeline rail -->
      <line x1="56" y1="94" x2="264" y2="94" stroke="#221E2E" stroke-width="1.6" stroke-linecap="round" />
      <!-- Past checkpoints -->
      <circle cx="76" cy="94" r="8" fill="#FFFFFF" stroke="#221E2E" stroke-width="1.5" />
      <circle cx="76" cy="94" r="3" fill="#221E2E" />
      <circle cx="118" cy="94" r="8" fill="#FFFFFF" stroke="#221E2E" stroke-width="1.5" />
      <circle cx="118" cy="94" r="3" fill="#221E2E" />
      <!-- Active Fencing Checkpoint Seal (Elevated Center Card) -->
      <rect x="144" y="50" width="76" height="88" rx="12" fill="#FFFFFF" stroke="#221E2E" stroke-width="1.7" />
      <!-- Lock / Fencing ring inside card -->
      <path d="M172 82V75C172 69.5 176.5 65 182 65C187.5 65 192 69.5 192 75V82" stroke="#221E2E" stroke-width="1.7" stroke-linecap="round" />
      <rect x="166" y="82" width="32" height="24" rx="6" fill="#DDD7EE" stroke="#221E2E" stroke-width="1.6" />
      <circle cx="182" cy="94" r="3" fill="#221E2E" />
      <!-- Bottom ledger progress bars -->
      <rect x="158" y="116" width="24" height="4.5" rx="2.25" fill="#6D619B" />
      <rect x="186" y="116" width="20" height="4.5" rx="2.25" fill="#221E2E" opacity="0.22" />
      <!-- Verified Eval Dial on right -->
      <circle cx="248" cy="94" r="18" fill="#FFFFFF" fill-opacity="0.82" stroke="#221E2E" stroke-width="1.5" />
      <path d="M238 98A11 11 0 0 1 258 98" stroke="#6D619B" stroke-width="2" stroke-linecap="round" />
      <path d="M248 96L255 87" stroke="#221E2E" stroke-width="1.7" stroke-linecap="round" />
      <circle cx="248" cy="96" r="2.5" fill="#221E2E" />
    </svg>
  </div>

  <!-- ==================== 6 MECHANISM MINI-UI DIAGRAMS ==================== -->
  <div v-else class="atlas-mech-stage" aria-hidden="true">
    <!-- 1. Context & KV Cache -->
    <svg v-if="kind === 'kv-cache'" viewBox="0 0 320 190" fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect x="24" y="22" width="272" height="146" rx="12" fill="#FFFFFF" stroke="#E5E2DA" stroke-width="1.2" />
      <!-- Window chrome dots -->
      <circle cx="40" cy="37" r="3" fill="#DDD9CE" />
      <circle cx="50" cy="37" r="3" fill="#DDD9CE" />
      <circle cx="60" cy="37" r="3" fill="#DDD9CE" />
      <text x="280" y="40" text-anchor="end" font-size="10" font-family="ui-monospace, monospace" fill="#3B5588" font-weight="600">HIT 91.4%</text>
      <line x1="24" y1="50" x2="296" y2="50" stroke="#F0EEE8" stroke-width="1" />
      <!-- Stable Prefix Segment -->
      <rect x="36" y="66" width="150" height="32" rx="6" fill="#E3EBF8" stroke="#94ADD7" stroke-width="1.2" />
      <text x="111" y="86" text-anchor="middle" font-size="10.2" font-family="Inter, PingFang SC, sans-serif" fill="#273D66" font-weight="600">System + Tools 静态锁定</text>
      <!-- Dynamic Turn Segment -->
      <rect x="196" y="66" width="88" height="32" rx="6" fill="#F5F3EE" stroke="#DDD9CE" stroke-width="1.2" stroke-dasharray="3 2" />
      <text x="240" y="86" text-anchor="middle" font-size="10" font-family="Inter, PingFang SC, sans-serif" fill="#6F6B64">动态消息折叠</text>
      <!-- Vertical Cache Boundary Pin -->
      <line x1="191" y1="58" x2="191" y2="108" stroke="#3B5588" stroke-width="1.5" stroke-dasharray="3 2" />
      <!-- Hysteresis Bar -->
      <text x="40" y="128" font-size="10.5" font-family="Inter, PingFang SC, sans-serif" fill="#6F6B64">滞回压缩水位（88% 触发 → 62% 停止）</text>
      <rect x="40" y="138" width="240" height="10" rx="5" fill="#F1EFEA" />
      <rect x="40" y="138" width="150" height="10" rx="5" fill="#7D9BCE" />
      <line x1="248" y1="135" x2="248" y2="151" stroke="#C06B52" stroke-width="1.8" stroke-linecap="round" />
    </svg>

    <!-- 2. RAG Tenant ACL & Grounding -->
    <svg v-else-if="kind === 'rag-acl'" viewBox="0 0 320 190" fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect x="24" y="22" width="272" height="146" rx="12" fill="#FFFFFF" stroke="#E5E2DA" stroke-width="1.2" />
      <!-- SQL ACL Header -->
      <rect x="38" y="36" width="244" height="32" rx="7" fill="#F5F4EF" stroke="#E5E2DA" stroke-width="1" />
      <text x="50" y="56" font-size="11" font-family="ui-monospace, monospace" fill="#2A5E46" font-weight="600">WHERE tenant_id = :ctx</text>
      <rect x="220" y="43" width="52" height="18" rx="9" fill="#DCECE2" />
      <text x="246" y="55" text-anchor="middle" font-size="9.5" font-family="Inter, PingFang SC, sans-serif" fill="#24533E" font-weight="600">0 越权</text>
      <!-- Verified Chunk Row -->
      <rect x="38" y="80" width="244" height="32" rx="7" fill="#FFFFFF" stroke="#DCECE2" stroke-width="1.3" />
      <circle cx="54" cy="96" r="6" fill="#DCECE2" />
      <path d="M51 96L53.2 98.2L57.5 93.8" stroke="#24533E" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
      <text x="68" y="100" font-size="11" font-family="Inter, PingFang SC, sans-serif" fill="#22211F">chunk#04 · 句级引用匹配 [1]</text>
      <!-- Blocked Cross-Tenant Row -->
      <rect x="38" y="122" width="244" height="32" rx="7" fill="#FCF6F4" stroke="#EED6CE" stroke-width="1.2" />
      <circle cx="54" cy="138" r="6" fill="#F6DFD7" />
      <path d="M51.5 135.5L56.5 140.5M56.5 135.5L51.5 140.5" stroke="#B6553E" stroke-width="1.5" stroke-linecap="round" />
      <text x="68" y="142" font-size="11" font-family="Inter, PingFang SC, sans-serif" fill="#8C4A3A">tenant_b 片段 · 查询层前置拦截</text>
    </svg>

    <!-- 3. Orchestration StateGraph & Circuit Breaker -->
    <svg v-else-if="kind === 'orchestration'" viewBox="0 0 320 190" fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect x="24" y="22" width="272" height="146" rx="12" fill="#FFFFFF" stroke="#E5E2DA" stroke-width="1.2" />
      <!-- Nodes row -->
      <rect x="40" y="48" width="60" height="34" rx="8" fill="#F6F5F0" stroke="#DDD8CE" stroke-width="1.2" />
      <text x="70" y="69" text-anchor="middle" font-size="11" font-family="Inter, sans-serif" fill="#1C1B19" font-weight="600">Plan</text>
      <path d="M102 65H124" stroke="#8C877E" stroke-width="1.4" stroke-linecap="round" />
      <path d="M120 61L125 65L120 69" stroke="#8C877E" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" />

      <rect x="128" y="48" width="64" height="34" rx="8" fill="#F8ECE4" stroke="#DFB59D" stroke-width="1.4" />
      <text x="160" y="69" text-anchor="middle" font-size="11" font-family="Inter, sans-serif" fill="#7A4428" font-weight="600">Tool × 2</text>
      <path d="M194 65H216" stroke="#8C877E" stroke-width="1.4" stroke-linecap="round" />
      <path d="M212 61L217 65L212 69" stroke="#8C877E" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" />

      <rect x="220" y="48" width="60" height="34" rx="8" fill="#E6F0EA" stroke="#A6C5B2" stroke-width="1.3" />
      <text x="250" y="69" text-anchor="middle" font-size="11" font-family="Inter, sans-serif" fill="#24533E" font-weight="600">Verify</text>

      <!-- Budget Fuse Strip -->
      <rect x="40" y="104" width="240" height="46" rx="8" fill="#FAF9F5" stroke="#ECE9E0" stroke-width="1.1" />
      <text x="52" y="123" font-size="10.5" font-family="ui-monospace, monospace" fill="#57534E">steps: 4 / 6 · cost: $0.18 / $0.50</text>
      <rect x="52" y="132" width="216" height="7" rx="3.5" fill="#ECE9E0" />
      <rect x="52" y="132" width="136" height="7" rx="3.5" fill="#D59A79" />
    </svg>

    <!-- 4. Streaming Disconnect & HITL Approval -->
    <svg v-else-if="kind === 'streaming-hitl'" viewBox="0 0 320 190" fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect x="24" y="22" width="272" height="146" rx="12" fill="#FFFFFF" stroke="#E5E2DA" stroke-width="1.2" />
      <!-- SSE Waveform + Abort Marker -->
      <path d="M42 58C54 44 66 44 78 58C90 72 102 72 114 58C124 46 134 46 144 58" stroke="#4D8066" stroke-width="1.8" stroke-linecap="round" />
      <line x1="152" y1="38" x2="152" y2="76" stroke="#C06B52" stroke-width="1.6" stroke-dasharray="3 2" />
      <rect x="162" y="46" width="118" height="24" rx="6" fill="#FCF5F2" stroke="#EED3C9" stroke-width="1.1" />
      <text x="221" y="62" text-anchor="middle" font-size="10" font-family="ui-monospace, monospace" fill="#A64E38" font-weight="600">AbortSignal 止损</text>
      <!-- HITL Approval Card -->
      <rect x="40" y="92" width="240" height="60" rx="9" fill="#F8FAF8" stroke="#D5E4DB" stroke-width="1.2" />
      <text x="54" y="113" font-size="11" font-family="Inter, PingFang SC, sans-serif" fill="#1C1B19" font-weight="600">写库拦截 · 退款 ¥260</text>
      <text x="54" y="130" font-size="10" font-family="ui-monospace, monospace" fill="#6F6B64">idem_key: ord_9042_v1</text>
      <rect x="192" y="108" width="38" height="24" rx="6" fill="#1D2721" />
      <text x="211" y="124" text-anchor="middle" font-size="10" font-family="Inter, PingFang SC, sans-serif" fill="#FFFFFF" font-weight="600">放行</text>
      <rect x="235" y="108" width="35" height="24" rx="6" fill="#FFFFFF" stroke="#D8D5CC" stroke-width="1" />
      <text x="252.5" y="124" text-anchor="middle" font-size="10" font-family="Inter, PingFang SC, sans-serif" fill="#57534E">驳回</text>
    </svg>

    <!-- 5. NL2SQL AST Allowlist & Code Sandbox -->
    <svg v-else-if="kind === 'nl2sql-sandbox'" viewBox="0 0 320 190" fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect x="24" y="22" width="272" height="146" rx="12" fill="#FFFFFF" stroke="#E5E2DA" stroke-width="1.2" />
      <text x="40" y="45" font-size="10.5" font-family="Inter, PingFang SC, sans-serif" fill="#6F6B64" font-weight="600">AST 只读词法校验 + 沙箱隔离</text>
      <!-- Allowed SELECT -->
      <rect x="40" y="58" width="240" height="32" rx="7" fill="#F3F8F5" stroke="#CFE3D7" stroke-width="1.2" />
      <text x="52" y="78" font-size="10.5" font-family="ui-monospace, monospace" fill="#24533E" font-weight="600">✓ SELECT id, gmv FROM orders</text>
      <!-- Blocked DROP -->
      <rect x="40" y="98" width="240" height="32" rx="7" fill="#FCF5F3" stroke="#EED5CD" stroke-width="1.2" />
      <text x="52" y="118" font-size="10.5" font-family="ui-monospace, monospace" fill="#A64E38">✕ DROP TABLE orders; --</text>
      <!-- Sandbox Footer Flags -->
      <rect x="40" y="138" width="74" height="18" rx="4" fill="#F4F3EE" />
      <text x="77" y="150" text-anchor="middle" font-size="9.5" font-family="ui-monospace, monospace" fill="#57534E">read_only</text>
      <rect x="120" y="138" width="72" height="18" rx="4" fill="#F4F3EE" />
      <text x="156" y="150" text-anchor="middle" font-size="9.5" font-family="ui-monospace, monospace" fill="#57534E">no_egress</text>
      <rect x="198" y="138" width="82" height="18" rx="4" fill="#F4F3EE" />
      <text x="239" y="150" text-anchor="middle" font-size="9.5" font-family="ui-monospace, monospace" fill="#57534E">timeout 5s</text>
    </svg>

    <!-- 6. Harness Checkpoint & Fencing Lease -->
    <svg v-else viewBox="0 0 320 190" fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect x="24" y="22" width="272" height="146" rx="12" fill="#FFFFFF" stroke="#E5E2DA" stroke-width="1.2" />
      <!-- Old Worker Fenced -->
      <rect x="40" y="38" width="240" height="36" rx="8" fill="#FAF9F6" stroke="#E6E3DB" stroke-width="1.1" stroke-dasharray="3 2" />
      <text x="52" y="60" font-size="10.5" font-family="ui-monospace, monospace" fill="#8C877E">Worker A · epoch=1</text>
      <rect x="200" y="47" width="68" height="18" rx="9" fill="#F4E3DE" />
      <text x="234" y="59" text-anchor="middle" font-size="9.5" font-family="Inter, PingFang SC, sans-serif" fill="#A64E38" font-weight="600">围栏拦截</text>
      <!-- New Worker Active Lease -->
      <rect x="40" y="84" width="240" height="40" rx="8" fill="#F2EFF9" stroke="#BEB5DA" stroke-width="1.4" />
      <text x="52" y="108" font-size="11" font-family="ui-monospace, monospace" fill="#3B3166" font-weight="600">Worker B · epoch=2</text>
      <rect x="196" y="95" width="72" height="18" rx="9" fill="#4C4178" />
      <text x="232" y="107" text-anchor="middle" font-size="9.5" font-family="Inter, PingFang SC, sans-serif" fill="#FFFFFF" font-weight="600">接管续跑</text>
      <!-- SQLite Ledger Verification -->
      <text x="40" y="149" font-size="10.5" font-family="Inter, PingFang SC, sans-serif" fill="#57534E">SQLite 隔离账本 + 外部真库核验</text>
      <text x="280" y="149" text-anchor="end" font-size="10.5" font-family="ui-monospace, monospace" fill="#2A5E46" font-weight="600">verified ✓</text>
    </svg>
  </div>
</template>
