<script setup lang="ts">
import { computed, ref } from 'vue'
import { useData, withBase } from 'vitepress'
import { openSingleLightbox } from '../composables/useAtlasUI'

interface RelatedLink {
  kind: 'back' | 'diagram' | 'starter' | 'snippet' | 'doc'
  label: string
  href: string
  external?: boolean
  isImage?: boolean
}

const { frontmatter } = useData()

const wordCount = computed(() => Number(frontmatter.value.atlasWordCount || 0))
const wordUnit = computed(() => String(frontmatter.value.atlasWordUnit || '字'))
const readMinutes = computed(() => Number(frontmatter.value.atlasReadMinutes || 0))
const lastmod = computed(() => String(frontmatter.value.atlasLastmod || ''))
const rawMdPath = computed(() => String(frontmatter.value.atlasRawMdPath || ''))
const editUrl = computed(() => String(frontmatter.value.atlasEditUrl || ''))
const relatedLinks = computed(
  () => (frontmatter.value.atlasRelatedLinks || []) as RelatedLink[],
)

const formattedCount = computed(() => {
  if (!wordCount.value) return ''
  return wordCount.value.toLocaleString('zh-CN')
})

const copyState = ref<'idle' | 'copying' | 'copied' | 'error'>('idle')
let copyTimer: ReturnType<typeof setTimeout> | null = null

async function copyMarkdownForAI() {
  if (!rawMdPath.value || copyState.value === 'copying') return
  copyState.value = 'copying'
  try {
    const resp = await fetch(withBase(rawMdPath.value))
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
    const text = await resp.text()
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text)
    } else {
      const ta = document.createElement('textarea')
      ta.value = text
      ta.setAttribute('readonly', '')
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      try {
        ta.select()
        const ok = document.execCommand('copy')
        if (!ok) throw new Error('execCommand copy returned false')
      } finally {
        document.body.removeChild(ta)
      }
    }
    copyState.value = 'copied'
    if (copyTimer) clearTimeout(copyTimer)
    copyTimer = setTimeout(() => {
      copyState.value = 'idle'
    }, 2200)
  } catch {
    copyState.value = 'error'
    if (copyTimer) clearTimeout(copyTimer)
    copyTimer = setTimeout(() => {
      copyState.value = 'idle'
    }, 2200)
  }
}

function kindPrefix(kind: RelatedLink['kind']): string {
  switch (kind) {
    case 'diagram':
      return '图鉴：'
    case 'snippet':
      return '源码：'
    case 'starter':
      return ''
    default:
      return ''
  }
}

function resolveHref(link: RelatedLink): string {
  return link.external ? link.href : withBase(link.href)
}

function onRelatedClick(ev: MouseEvent, link: RelatedLink) {
  if (link.isImage && !link.external) {
    ev.preventDefault()
    openSingleLightbox(withBase(link.href), link.label, link.label)
  }
}
</script>

<template>
  <div class="atlas-doc-meta">
    <div class="atlas-doc-meta-top">
      <div class="atlas-doc-stats">
        <span v-if="formattedCount">约 {{ formattedCount }} {{ wordUnit }}</span>
        <span v-if="readMinutes" class="atlas-doc-stat-sep" aria-hidden="true">·</span>
        <span v-if="readMinutes">{{ readMinutes }} 分钟阅读</span>
        <span v-if="lastmod" class="atlas-doc-stat-sep" aria-hidden="true">·</span>
        <span v-if="lastmod">更新于 {{ lastmod }}</span>
      </div>

      <div class="atlas-doc-actions">
        <button
          v-if="rawMdPath"
          type="button"
          class="atlas-meta-btn atlas-meta-btn-ai"
          :class="{ 'is-copied': copyState === 'copied' }"
          title="复制本页原始 Markdown，方便直接喂给 AI"
          @click="copyMarkdownForAI"
        >
          <svg
            v-if="copyState !== 'copied'"
            width="13.5"
            height="13.5"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.8"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <rect x="9" y="9" width="11" height="11" rx="2" />
            <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
          </svg>
          <svg
            v-else
            width="13.5"
            height="13.5"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <polyline points="20 6 9 17 4 12" />
          </svg>
          <span v-if="copyState === 'copied'">已复制 Markdown</span>
          <span v-else-if="copyState === 'copying'">读取中…</span>
          <span v-else-if="copyState === 'error'">复制失败</span>
          <span v-else>复制 Markdown（喂给 AI）</span>
        </button>

        <a
          v-if="editUrl"
          :href="editUrl"
          target="_blank"
          rel="noopener"
          class="atlas-meta-btn"
        >
          GitHub 纠错
        </a>
      </div>
    </div>

    <nav
      v-if="relatedLinks.length > 0"
      class="atlas-doc-companions"
      aria-label="配套图鉴与源码入口"
    >
      <a
        v-for="link in relatedLinks"
        :key="`${link.href}-${link.label}`"
        :href="resolveHref(link)"
        :target="link.external ? '_blank' : undefined"
        :rel="link.external ? 'noopener' : undefined"
        class="atlas-companion-link"
        @click="onRelatedClick($event, link)"
      >
        {{ kindPrefix(link.kind) }}{{ link.label }}
      </a>
    </nav>
  </div>
</template>
