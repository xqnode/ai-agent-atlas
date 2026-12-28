<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import { useRouter, withBase } from 'vitepress'
import MiniSearch from 'minisearch'
import atlasData from '@atlas-data'
import { closeSearchModal, openSearchModal, searchOpen } from '../composables/useAtlasUI'
import { processTermZh, tokenizeZh } from '../utils/zhTokenizer'

interface SearchSection {
  id: string
  route: string
  url: string
  pageTitle: string
  heading: string
  section: string
  category: string
  content: string
}

const CATEGORIES = ['全部', '章节', '图鉴', '源码', '面试题'] as const
type CategoryTab = (typeof CATEGORIES)[number]

const router = useRouter()
const query = ref('')
const activeCategory = ref<CategoryTab>('全部')
const selectedIdx = ref(0)
const loading = ref(false)
const loadError = ref('')
const inputEl = ref<HTMLInputElement | null>(null)
const listEl = ref<HTMLDivElement | null>(null)

const miniSearchRef = shallowRef<MiniSearch<SearchSection> | null>(null)
const allSectionsRef = shallowRef<SearchSection[]>([])

const stats = atlasData.stats

async function ensureIndexLoaded() {
  if (miniSearchRef.value || loading.value) return
  loading.value = true
  loadError.value = ''
  try {
    const resp = await fetch(withBase('/search-index.json'))
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
    const payload = await resp.json()
    const sections: SearchSection[] = Array.isArray(payload?.sections) ? payload.sections : []
    allSectionsRef.value = sections

    const ms = new MiniSearch<SearchSection>({
      idField: 'id',
      fields: ['heading', 'pageTitle', 'section', 'content'],
      storeFields: ['id', 'route', 'url', 'pageTitle', 'heading', 'section', 'category', 'content'],
      tokenize: tokenizeZh,
      processTerm: processTermZh,
      searchOptions: {
        boost: { heading: 5, pageTitle: 4, section: 2, content: 1 },
        prefix: true,
        fuzzy: 0.15,
        combineWith: 'AND',
      },
    })
    ms.addAll(sections)
    miniSearchRef.value = ms
  } catch {
    loadError.value = '搜索索引加载失败，请刷新页面后重试。'
  } finally {
    loading.value = false
  }
}

const rawResults = computed<SearchSection[]>(() => {
  const q = query.value.trim()
  const ms = miniSearchRef.value
  if (!q || !ms) return []

  // Primary MiniSearch query with Chinese segmentation + bigrams
  let hits = ms.search(q, {
    boost: { heading: 5, pageTitle: 4, section: 2, content: 1 },
    prefix: true,
    fuzzy: 0.12,
    combineWith: 'AND',
  })

  // Fallback substring match for short symbols/exact Chinese phrases when AND is too narrow
  if (hits.length === 0) {
    const terms = q.toLowerCase().split(/\s+/).filter(Boolean)
    const fallback = allSectionsRef.value.filter((s) => {
      const hay = `${s.pageTitle} ${s.heading} ${s.section} ${s.content}`.toLowerCase()
      return terms.every((t) => hay.includes(t))
    })
    return fallback.slice(0, 48)
  }

  return hits.slice(0, 60).map((h) => ({
    id: String(h.id),
    route: String(h.route),
    url: String(h.url),
    pageTitle: String(h.pageTitle),
    heading: String(h.heading),
    section: String(h.section),
    category: String(h.category),
    content: String(h.content),
  }))
})

const categoryCounts = computed(() => {
  const counts: Record<string, number> = {
    全部: rawResults.value.length,
    章节: 0,
    图鉴: 0,
    源码: 0,
    面试题: 0,
  }
  for (const r of rawResults.value) {
    if (r.category in counts) counts[r.category] += 1
  }
  return counts
})

const filteredResults = computed(() => {
  if (activeCategory.value === '全部') return rawResults.value.slice(0, 20)
  return rawResults.value.filter((r) => r.category === activeCategory.value).slice(0, 20)
})

watch([query, activeCategory], () => {
  selectedIdx.value = 0
})

watch(searchOpen, async (open) => {
  if (open) {
    await ensureIndexLoaded()
    await nextTick()
    inputEl.value?.focus()
    inputEl.value?.select()
  }
})

function escapeHtml(str: string): string {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

function highlightHtml(text: string): string {
  const q = query.value.trim()
  if (!q) return escapeHtml(text)
  const parts = Array.from(
    new Set(
      q
        .split(/\s+/)
        .flatMap((part) => (part.length >= 2 ? [part, ...tokenizeZh(part)] : [part]))
        .filter((t) => t.length >= 1),
    ),
  ).sort((a, b) => b.length - a.length)
  if (!parts.length) return escapeHtml(text)
  const re = new RegExp(
    parts
      .slice(0, 12)
      .map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
      .join('|'),
    'gi',
  )
  let out = ''
  let last = 0
  let m: RegExpExecArray | null
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) out += escapeHtml(text.slice(last, m.index))
    out += `<mark>${escapeHtml(m[0])}</mark>`
    last = m.index + m[0].length
    if (m[0].length === 0) re.lastIndex++
  }
  if (last < text.length) out += escapeHtml(text.slice(last))
  return out
}

function snippetHtml(content: string): string {
  const q = query.value.trim().toLowerCase()
  const lower = content.toLowerCase()
  const firstTerm = q.split(/\s+/).find(Boolean) || ''
  let pos = firstTerm ? lower.indexOf(firstTerm) : -1
  if (pos === -1) {
    for (const tok of tokenizeZh(q)) {
      const idx = lower.indexOf(tok)
      if (idx !== -1 && (pos === -1 || idx < pos)) pos = idx
    }
  }
  const start = Math.max(0, pos === -1 ? 0 : pos - 28)
  let slice = content.slice(start, start + 116)
  if (start > 0) slice = `…${slice}`
  if (start + 116 < content.length) slice = `${slice}…`
  return highlightHtml(slice)
}

function goToResult(item: SearchSection) {
  closeSearchModal()
  if (typeof window !== 'undefined' && item.url.includes('#')) {
    const [targetPath, rawHash] = item.url.split('#')
    if (window.location.pathname === targetPath) {
      window.location.hash = `#${rawHash}`
      window.dispatchEvent(new HashChangeEvent('hashchange'))
      return
    }
  }
  router.go(item.url)
}

function scrollActiveIntoView() {
  nextTick(() => {
    const el = listEl.value?.querySelector<HTMLElement>('.atlas-search-item.is-selected')
    el?.scrollIntoView({ block: 'nearest' })
  })
}

function onGlobalKeydown(ev: KeyboardEvent) {
  if (ev.isComposing || ev.keyCode === 229) return

  if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'k') {
    ev.preventDefault()
    if (searchOpen.value) closeSearchModal()
    else openSearchModal()
    return
  }

  const tag = (ev.target as HTMLElement | null)?.tagName?.toLowerCase() || ''
  const isEditing =
    tag === 'input' ||
    tag === 'textarea' ||
    tag === 'select' ||
    Boolean((ev.target as HTMLElement | null)?.isContentEditable)

  if (!searchOpen.value && ev.key === '/' && !isEditing && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
    ev.preventDefault()
    openSearchModal()
    return
  }

  if (!searchOpen.value) return

  if (ev.key === 'Escape') {
    ev.preventDefault()
    closeSearchModal()
  } else if (ev.key === 'ArrowDown' && filteredResults.value.length > 0) {
    ev.preventDefault()
    selectedIdx.value = (selectedIdx.value + 1) % filteredResults.value.length
    scrollActiveIntoView()
  } else if (ev.key === 'ArrowUp' && filteredResults.value.length > 0) {
    ev.preventDefault()
    selectedIdx.value =
      (selectedIdx.value - 1 + filteredResults.value.length) % filteredResults.value.length
    scrollActiveIntoView()
  } else if (ev.key === 'Enter' && filteredResults.value[selectedIdx.value]) {
    ev.preventDefault()
    goToResult(filteredResults.value[selectedIdx.value])
  }
}

onMounted(() => {
  window.addEventListener('keydown', onGlobalKeydown)
})

onUnmounted(() => {
  window.removeEventListener('keydown', onGlobalKeydown)
})

const quickSuggestions = ['KV Cache', '围栏租约', 'RAG 越权', 'SSE 断连', 'NL2SQL', '幂等']
</script>

<template>
  <Teleport to="body">
    <div
      v-if="searchOpen"
      class="atlas-search-overlay"
      role="dialog"
      aria-modal="true"
      aria-label="全站中文分词搜索"
      @click.self="closeSearchModal"
    >
      <div class="atlas-search-dialog">
        <div class="atlas-search-head">
          <svg
            class="atlas-search-icon"
            width="17"
            height="17"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <circle cx="11" cy="11" r="7" />
            <line x1="20" y1="20" x2="16.65" y2="16.65" />
          </svg>
          <input
            ref="inputEl"
            v-model="query"
            type="search"
            class="atlas-search-input"
            :placeholder="`搜索 ${stats.chapterCount} 章正文小节、${stats.diagramSetCount} 套图鉴、${stats.snippetCount} 段源码与面试 ${stats.interviewQuestionCount} 题…`"
            autocomplete="off"
          />
          <button
            v-if="query"
            type="button"
            class="atlas-search-clear"
            aria-label="清空关键词"
            @click="query = ''"
          >
            清空
          </button>
          <button
            type="button"
            class="atlas-search-esc"
            aria-label="关闭搜索"
            @click="closeSearchModal"
          >
            ESC
          </button>
        </div>

        <div class="atlas-search-tabs" role="tablist" aria-label="按内容类型筛选">
          <button
            v-for="cat in CATEGORIES"
            :key="cat"
            type="button"
            role="tab"
            :aria-selected="activeCategory === cat"
            class="atlas-search-tab"
            :class="{ active: activeCategory === cat }"
            @click="activeCategory = cat"
          >
            <span>{{ cat }}</span>
            <span v-if="query.trim()" class="atlas-search-tab-count">
              {{ categoryCounts[cat] ?? 0 }}
            </span>
          </button>
        </div>

        <div ref="listEl" class="atlas-search-results">
          <div v-if="loading" class="atlas-search-empty">正在加载中文分词索引…</div>
          <div v-else-if="loadError" class="atlas-search-empty">{{ loadError }}</div>
          <div v-else-if="!query.trim()" class="atlas-search-empty atlas-search-guide">
            <p>
              支持中文分词与小节锚点直跳，覆盖全书 {{ stats.chapterCount }} 章正文、{{ stats.diagramSetCount }} 套图鉴、{{ stats.snippetCount }} 段防坑源码与 {{ stats.interviewQuestionCount }} 道高频面试题。
            </p>
            <div class="atlas-search-chips">
              <button
                v-for="term in quickSuggestions"
                :key="term"
                type="button"
                class="atlas-search-chip"
                @click="query = term"
              >
                {{ term }}
              </button>
            </div>
          </div>
          <div v-else-if="filteredResults.length === 0" class="atlas-search-empty">
            未在「{{ activeCategory }}」中找到匹配结果，可切换「全部」或尝试更短关键词。
          </div>
          <template v-else>
            <a
              v-for="(item, idx) in filteredResults"
              :key="item.id"
              :href="item.url"
              class="atlas-search-item"
              :class="{ 'is-selected': idx === selectedIdx }"
              @mouseenter="selectedIdx = idx"
              @click.prevent="goToResult(item)"
            >
              <div class="atlas-search-item-meta">
                <span class="atlas-search-badge" :class="`cat-${item.category}`">
                  {{ item.category }}
                </span>
                <span class="atlas-search-page">{{ item.pageTitle }}</span>
              </div>
              <div
                class="atlas-search-item-title"
                v-html="highlightHtml(item.heading)"
              />
              <div
                v-if="item.content"
                class="atlas-search-item-snippet"
                v-html="snippetHtml(item.content)"
              />
            </a>
          </template>
        </div>

        <div class="atlas-search-foot" aria-hidden="true">
          <span><kbd>↑</kbd><kbd>↓</kbd> 切换</span>
          <span><kbd>Enter</kbd> 直跳小节</span>
          <span><kbd>ESC</kbd> 关闭</span>
        </div>
      </div>
    </div>
  </Teleport>
</template>
