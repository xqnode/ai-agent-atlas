<script setup lang="ts">
/**
 * 14 bespoke, style-unified horizontal architectural SVG cover plates for `/diagrams/`.
 * Replaces mismatched legacy 3:4 portrait Xiaohongshu PNG thumbnails with a cohesive
 * mineral-gouache editorial design language matched to each Volume.
 */
import { computed } from 'vue'

const props = defineProps<{
  slug: string
  count: number
}>()

const toneMap: Record<string, { bg: string; accent: string; ink: string; label: string }> = {
  'system-design-12-modules': { bg: '#E7E4DC', accent: '#485A7A', ink: '#1E2024', label: 'VOL 00 · 12 MODULES' },
  'architecture-layers': { bg: '#E2E8EE', accent: '#3F5D88', ink: '#1C2330', label: 'VOL 00 · LAYERS' },
  'context-kv-cache': { bg: '#B9CCE8', accent: '#355385', ink: '#1A2333', label: 'VOL 01 · CONTEXT' },
  'rag-high-recall-pitfalls': { bg: '#C6D6ED', accent: '#3B5C8F', ink: '#1A2333', label: 'VOL 01 · RAG' },
  'memory-4-layers': { bg: '#B8CBE4', accent: '#355385', ink: '#1A2333', label: 'VOL 01 · MEMORY' },
  'agent-lifecycle': { bg: '#E8CBB8', accent: '#8E4E30', ink: '#291E18', label: 'VOL 02 · LIFECYCLE' },
  'agent-8-patterns': { bg: '#EBD3C2', accent: '#965435', ink: '#291E18', label: 'VOL 02 · 8 PATTERNS' },
  'sse-disconnect-prs': { bg: '#C1D7CA', accent: '#2C634A', ink: '#1A261F', label: 'VOL 03 · STREAMING' },
  'harness-4-layers': { bg: '#CEC7E2', accent: '#524482', ink: '#221D30', label: 'VOL 04 · HARNESS' },
  'eval-harness': { bg: '#D6D0E8', accent: '#5A4C8C', ink: '#221D30', label: 'VOL 04 · EVALS' },
  'production-6-pitfalls': { bg: '#E6D6CC', accent: '#9A4A38', ink: '#2B1D19', label: 'VOL 05 · PITFALLS' },
  'engineering-reading': { bg: '#DEDBD3', accent: '#4A5568', ink: '#1E2024', label: 'VOL 05 · READING' },
  'resume-rewrite': { bg: '#BFD6D8', accent: '#2C5E66', ink: '#192629', label: 'VOL 06 · RESUME' },
  'interview-4-tradeoffs': { bg: '#C9DDDE', accent: '#2F636B', ink: '#192629', label: 'VOL 06 · INTERVIEW' },
}

const theme = computed(
  () =>
    toneMap[props.slug] || {
      bg: '#E5E2DA',
      accent: '#3B5588',
      ink: '#1E2024',
      label: 'ATLAS',
    },
)
</script>

<template>
  <div
    class="atlas-diagram-cover"
    :data-diagram-slug="slug"
    :style="{ backgroundColor: theme.bg }"
    aria-hidden="true"
  >
    <!-- 1. 12 Modules System Design -->
    <svg v-if="slug === 'system-design-12-modules'" viewBox="0 0 420 240" fill="none">
      <g stroke="#1E2024" stroke-width="1.5">
        <rect x="66" y="42" width="84" height="30" rx="6" fill="#FFFFFF" fill-opacity="0.72" />
        <rect x="168" y="42" width="84" height="30" rx="6" fill="#FFFFFF" />
        <rect x="270" y="42" width="84" height="30" rx="6" fill="#FFFFFF" fill-opacity="0.72" />

        <rect x="66" y="84" width="84" height="30" rx="6" fill="#FFFFFF" fill-opacity="0.72" />
        <rect x="168" y="84" width="84" height="30" rx="6" fill="#485A7A" />
        <rect x="270" y="84" width="84" height="30" rx="6" fill="#FFFFFF" fill-opacity="0.72" />

        <rect x="66" y="126" width="84" height="30" rx="6" fill="#FFFFFF" />
        <rect x="168" y="126" width="84" height="30" rx="6" fill="#FFFFFF" fill-opacity="0.72" />
        <rect x="270" y="126" width="84" height="30" rx="6" fill="#FFFFFF" />

        <rect x="66" y="168" width="84" height="30" rx="6" fill="#FFFFFF" fill-opacity="0.72" />
        <rect x="168" y="168" width="84" height="30" rx="6" fill="#FFFFFF" />
        <rect x="270" y="168" width="84" height="30" rx="6" fill="#FFFFFF" fill-opacity="0.72" />
      </g>
      <circle cx="210" cy="99" r="5" fill="#FFFFFF" />
    </svg>

    <!-- 2. Architecture Layers -->
    <svg v-else-if="slug === 'architecture-layers'" viewBox="0 0 420 240" fill="none">
      <path d="M210 42L326 84L210 126L94 84L210 42Z" fill="#FFFFFF" stroke="#1C2330" stroke-width="1.6" stroke-linejoin="round" />
      <path d="M94 114L210 156L326 114" stroke="#1C2330" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
      <path d="M94 142L210 184L326 142" stroke="#3F5D88" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
      <path d="M94 170L210 212L326 170" stroke="#1C2330" stroke-width="1.4" stroke-dasharray="4 4" stroke-linecap="round" stroke-linejoin="round" opacity="0.6" />
      <circle cx="210" cy="84" r="7" fill="#3F5D88" />
    </svg>

    <!-- 3. Context & KV Cache -->
    <svg v-else-if="slug === 'context-kv-cache'" viewBox="0 0 420 240" fill="none">
      <rect x="64" y="64" width="292" height="112" rx="14" fill="#FFFFFF" stroke="#1A2333" stroke-width="1.6" />
      <rect x="82" y="84" width="146" height="34" rx="7" fill="#DCE7F8" stroke="#355385" stroke-width="1.4" />
      <rect x="236" y="84" width="102" height="34" rx="7" fill="#F4F6FA" stroke="#1A2333" stroke-width="1.3" stroke-dasharray="4 3" />
      <line x1="232" y1="74" x2="232" y2="128" stroke="#355385" stroke-width="2" />
      <rect x="82" y="136" width="256" height="12" rx="6" fill="#EEF2F8" />
      <rect x="82" y="136" width="178" height="12" rx="6" fill="#355385" />
    </svg>

    <!-- 4. RAG High-Recall Pitfalls -->
    <svg v-else-if="slug === 'rag-high-recall-pitfalls'" viewBox="0 0 420 240" fill="none">
      <!-- Funnel + Tenant Gate -->
      <path d="M88 54H332L252 132V186L168 168V132L88 54Z" fill="#FFFFFF" fill-opacity="0.88" stroke="#1A2333" stroke-width="1.6" stroke-linejoin="round" />
      <line x1="126" y1="92" x2="294" y2="92" stroke="#3B5C8F" stroke-width="2" stroke-dasharray="5 4" />
      <circle cx="150" cy="72" r="5" fill="#3B5C8F" />
      <circle cx="210" cy="72" r="5" fill="#1A2333" />
      <circle cx="270" cy="72" r="5" fill="#3B5C8F" opacity="0.45" />
      <circle cx="210" cy="148" r="14" fill="#3B5C8F" />
      <path d="M204 148L208.5 152.5L217 143.5" stroke="#FFFFFF" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
    </svg>

    <!-- 5. Memory 4 Layers -->
    <svg v-else-if="slug === 'memory-4-layers'" viewBox="0 0 420 240" fill="none">
      <circle cx="210" cy="120" r="82" fill="#FFFFFF" fill-opacity="0.35" stroke="#1A2333" stroke-width="1.3" stroke-dasharray="4 4" />
      <circle cx="210" cy="120" r="60" fill="#FFFFFF" fill-opacity="0.58" stroke="#1A2333" stroke-width="1.5" />
      <circle cx="210" cy="120" r="38" fill="#FFFFFF" fill-opacity="0.88" stroke="#1A2333" stroke-width="1.6" />
      <circle cx="210" cy="120" r="16" fill="#355385" />
      <circle cx="210" cy="120" r="5" fill="#FFFFFF" />
      <circle cx="268" cy="84" r="6" fill="#FFFFFF" stroke="#1A2333" stroke-width="1.5" />
      <circle cx="152" cy="156" r="6" fill="#355385" stroke="#1A2333" stroke-width="1.5" />
    </svg>

    <!-- 6. Agent Lifecycle (3 Engineering Gates) -->
    <svg v-else-if="slug === 'agent-lifecycle'" viewBox="0 0 420 240" fill="none">
      <line x1="60" y1="120" x2="360" y2="120" stroke="#291E18" stroke-width="1.8" stroke-linecap="round" />
      <rect x="92" y="76" width="54" height="88" rx="27" fill="#FFFFFF" stroke="#291E18" stroke-width="1.6" />
      <rect x="183" y="64" width="54" height="112" rx="27" fill="#FFFFFF" stroke="#8E4E30" stroke-width="1.8" />
      <rect x="274" y="76" width="54" height="88" rx="27" fill="#FFFFFF" stroke="#291E18" stroke-width="1.6" />
      <circle cx="119" cy="120" r="8" fill="#291E18" />
      <circle cx="210" cy="120" r="10" fill="#8E4E30" />
      <path d="M206 120L209 123L215 117" stroke="#FFFFFF" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
      <circle cx="301" cy="120" r="8" fill="#291E18" />
    </svg>

    <!-- 7. Agent 8 Orchestration Patterns -->
    <svg v-else-if="slug === 'agent-8-patterns'" viewBox="0 0 420 240" fill="none">
      <g stroke="#291E18" stroke-width="1.5">
        <rect x="70" y="56" width="58" height="54" rx="10" fill="#FFFFFF" />
        <rect x="144" y="56" width="58" height="54" rx="10" fill="#FFFFFF" fill-opacity="0.75" />
        <rect x="218" y="56" width="58" height="54" rx="10" fill="#FFFFFF" />
        <rect x="292" y="56" width="58" height="54" rx="10" fill="#FFFFFF" fill-opacity="0.75" />
        <rect x="70" y="128" width="58" height="54" rx="10" fill="#FFFFFF" fill-opacity="0.75" />
        <rect x="144" y="128" width="58" height="54" rx="10" fill="#965435" />
        <rect x="218" y="128" width="58" height="54" rx="10" fill="#FFFFFF" fill-opacity="0.75" />
        <rect x="292" y="128" width="58" height="54" rx="10" fill="#FFFFFF" />
      </g>
      <circle cx="99" cy="83" r="8" stroke="#291E18" stroke-width="1.5" />
      <path d="M161 155H185M173 143V167" stroke="#FFFFFF" stroke-width="2" stroke-linecap="round" />
      <path d="M235 83L247 73L259 83L247 93Z" stroke="#291E18" stroke-width="1.5" />
      <circle cx="321" cy="155" r="7" fill="#291E18" />
    </svg>

    <!-- 8. SSE Disconnect PRs -->
    <svg v-else-if="slug === 'sse-disconnect-prs'" viewBox="0 0 420 240" fill="none">
      <rect x="64" y="58" width="292" height="124" rx="14" fill="#FFFFFF" stroke="#1A261F" stroke-width="1.6" />
      <path d="M88 120C106 86 124 86 142 120C160 154 178 154 196 120C208 98 220 98 232 120" stroke="#2C634A" stroke-width="2.4" stroke-linecap="round" />
      <line x1="248" y1="78" x2="248" y2="162" stroke="#B5563E" stroke-width="2" stroke-dasharray="5 4" />
      <path d="M264 120H332" stroke="#1A261F" stroke-width="1.6" stroke-dasharray="3 5" opacity="0.35" />
      <circle cx="248" cy="120" r="13" fill="#B5563E" />
      <path d="M243 115L253 125M253 115L243 125" stroke="#FFFFFF" stroke-width="2" stroke-linecap="round" />
    </svg>

    <!-- 9. Harness 4 Layers -->
    <svg v-else-if="slug === 'harness-4-layers'" viewBox="0 0 420 240" fill="none">
      <rect x="92" y="46" width="236" height="30" rx="8" fill="#FFFFFF" stroke="#221D30" stroke-width="1.5" />
      <rect x="92" y="84" width="236" height="30" rx="8" fill="#FFFFFF" fill-opacity="0.86" stroke="#221D30" stroke-width="1.5" />
      <rect x="92" y="122" width="236" height="30" rx="8" fill="#524482" stroke="#221D30" stroke-width="1.5" />
      <rect x="92" y="160" width="236" height="30" rx="8" fill="#FFFFFF" stroke="#221D30" stroke-width="1.5" />
      <!-- Vertical backbone spine -->
      <line x1="122" y1="61" x2="122" y2="175" stroke="#221D30" stroke-width="1.5" stroke-dasharray="3 3" />
      <circle cx="122" cy="137" r="5" fill="#FFFFFF" />
      <rect x="148" y="133" width="120" height="8" rx="4" fill="#FFFFFF" fill-opacity="0.82" />
    </svg>

    <!-- 10. Eval Harness -->
    <svg v-else-if="slug === 'eval-harness'" viewBox="0 0 420 240" fill="none">
      <rect x="74" y="54" width="272" height="132" rx="14" fill="#FFFFFF" stroke="#221D30" stroke-width="1.6" />
      <!-- Threshold baseline -->
      <line x1="98" y1="98" x2="322" y2="98" stroke="#5A4C8C" stroke-width="1.4" stroke-dasharray="4 4" />
      <!-- Calibration bars -->
      <rect x="112" y="126" width="26" height="40" rx="5" fill="#DCD6EE" />
      <rect x="156" y="108" width="26" height="58" rx="5" fill="#C4BBE0" />
      <rect x="200" y="92" width="26" height="74" rx="5" fill="#9284C2" />
      <rect x="244" y="76" width="26" height="90" rx="5" fill="#5A4C8C" />
      <circle cx="304" cy="84" r="14" fill="#E8E3F6" stroke="#5A4C8C" stroke-width="1.6" />
      <path d="M298 84L302 88L310 80" stroke="#5A4C8C" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" />
    </svg>

    <!-- 11. Production 6 Pitfalls -->
    <svg v-else-if="slug === 'production-6-pitfalls'" viewBox="0 0 420 240" fill="none">
      <g stroke="#2B1D19" stroke-width="1.5">
        <circle cx="128" cy="86" r="24" fill="#FFFFFF" />
        <circle cx="210" cy="86" r="24" fill="#9A4A38" />
        <circle cx="292" cy="86" r="24" fill="#FFFFFF" />
        <circle cx="128" cy="154" r="24" fill="#FFFFFF" />
        <circle cx="210" cy="154" r="24" fill="#FFFFFF" />
        <circle cx="292" cy="154" r="24" fill="#FFFFFF" />
      </g>
      <path d="M210 75V89" stroke="#FFFFFF" stroke-width="2.4" stroke-linecap="round" />
      <circle cx="210" cy="96" r="2" fill="#FFFFFF" />
      <path d="M120 86H136M284 86H300M120 154H136M202 154H218M284 154H300" stroke="#2B1D19" stroke-width="1.6" stroke-linecap="round" />
    </svg>

    <!-- 12. Engineering Reading -->
    <svg v-else-if="slug === 'engineering-reading'" viewBox="0 0 420 240" fill="none">
      <rect x="90" y="54" width="112" height="132" rx="10" fill="#FFFFFF" stroke="#1E2024" stroke-width="1.6" />
      <rect x="218" y="54" width="112" height="132" rx="10" fill="#FFFFFF" fill-opacity="0.82" stroke="#1E2024" stroke-width="1.6" />
      <line x1="112" y1="84" x2="178" y2="84" stroke="#4A5568" stroke-width="3" stroke-linecap="round" />
      <line x1="112" y1="104" x2="180" y2="104" stroke="#1E2024" stroke-width="1.4" opacity="0.35" stroke-linecap="round" />
      <line x1="112" y1="120" x2="168" y2="120" stroke="#1E2024" stroke-width="1.4" opacity="0.35" stroke-linecap="round" />
      <rect x="240" y="80" width="68" height="44" rx="6" fill="#E8ECEF" stroke="#4A5568" stroke-width="1.3" />
      <line x1="240" y1="144" x2="306" y2="144" stroke="#1E2024" stroke-width="1.4" opacity="0.35" stroke-linecap="round" />
    </svg>

    <!-- 13. Resume Rewrite (Red/Black Diff Lines) -->
    <svg v-else-if="slug === 'resume-rewrite'" viewBox="0 0 420 240" fill="none">
      <rect x="70" y="54" width="280" height="132" rx="14" fill="#FFFFFF" stroke="#192629" stroke-width="1.6" />
      <!-- Red struck row -->
      <rect x="92" y="78" width="236" height="32" rx="7" fill="#FBF2F0" stroke="#EBCBC4" stroke-width="1.2" />
      <circle cx="110" cy="94" r="5" fill="#B6553E" />
      <line x1="126" y1="94" x2="262" y2="94" stroke="#B6553E" stroke-width="1.8" stroke-linecap="round" opacity="0.7" />
      <!-- Crisp verified row -->
      <rect x="92" y="126" width="236" height="36" rx="7" fill="#EAF4F2" stroke="#9AC2C4" stroke-width="1.4" />
      <circle cx="110" cy="144" r="6" fill="#2C5E66" />
      <path d="M107 144L109.2 146.2L113.5 141.8" stroke="#FFFFFF" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
      <rect x="126" y="139" width="150" height="10" rx="5" fill="#2C5E66" fill-opacity="0.75" />
    </svg>

    <!-- 14. Interview 4 Tradeoffs (Compass Axes) -->
    <svg v-else viewBox="0 0 420 240" fill="none">
      <circle cx="210" cy="120" r="76" fill="#FFFFFF" fill-opacity="0.86" stroke="#192629" stroke-width="1.6" />
      <line x1="210" y1="44" x2="210" y2="196" stroke="#192629" stroke-width="1.3" stroke-dasharray="4 4" opacity="0.5" />
      <line x1="134" y1="120" x2="286" y2="120" stroke="#192629" stroke-width="1.3" stroke-dasharray="4 4" opacity="0.5" />
      <polygon points="210,72 254,120 210,160 172,120" fill="#2F636B" fill-opacity="0.22" stroke="#2F636B" stroke-width="1.8" stroke-linejoin="round" />
      <circle cx="210" cy="72" r="5" fill="#2F636B" />
      <circle cx="254" cy="120" r="5" fill="#2F636B" />
      <circle cx="210" cy="160" r="5" fill="#2F636B" />
      <circle cx="172" cy="120" r="5" fill="#2F636B" />
    </svg>

    <span class="atlas-cover-tag">{{ theme.label }}</span>
    <span class="atlas-wall-count">{{ count }} 张</span>
  </div>
</template>
