<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { withBase } from 'vitepress'
import atlasData from '@atlas-data'
import AtlasDiagramCover from './AtlasDiagramCover.vue'

interface DiagramItem {
  slug: string
  title: string
  route: string
  count: number
  summary: string
  cover: string
  chapterLabel: string
  chapterRoute: string
}

interface DiagramGroup {
  title: string
  anchorId: string
  items: DiagramItem[]
}

const groups = atlasData.diagramGroups as DiagramGroup[]
const activeGroup = ref<string>('all')

const visibleGroups = computed(() =>
  activeGroup.value === 'all'
    ? groups
    : groups.filter((g) => g.title === activeGroup.value),
)

const totalSets = atlasData.stats.diagramSetCount
const totalPlates = atlasData.stats.diagramPlateCount

async function revealHashAnchor() {
  if (typeof window === 'undefined') return
  const rawHash = window.location.hash.replace(/^#/, '')
  if (!rawHash) return
  let targetId = rawHash
  try {
    targetId = decodeURIComponent(rawHash)
  } catch {}
  const matchedGroup = groups.find((g) => g.anchorId === targetId)
  if (!matchedGroup) return
  if (activeGroup.value !== 'all' && activeGroup.value !== matchedGroup.title) {
    activeGroup.value = 'all'
    await nextTick()
  }
  const el = document.getElementById(targetId)
  if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

onMounted(() => {
  revealHashAnchor()
  window.addEventListener('hashchange', revealHashAnchor)
})

onUnmounted(() => {
  window.removeEventListener('hashchange', revealHashAnchor)
})
</script>

<template>
  <div class="atlas-diagram-wall">
    <p class="atlas-wall-lead">
      全仓 <strong>{{ totalSets }} 套共 {{ totalPlates }} 张</strong> 高清工程架构与求职改写图鉴，按全书 6 卷体系整理。点击任意卡片进入对应专题展板，单图均支持全屏暗房灯箱与 1:1 原图缩放。
    </p>

    <div class="atlas-wall-filters" role="tablist" aria-label="按卷筛选图鉴">
      <button
        type="button"
        role="tab"
        :aria-selected="activeGroup === 'all'"
        class="atlas-filter-tab"
        :class="{ active: activeGroup === 'all' }"
        @click="activeGroup = 'all'"
      >
        全部（{{ totalSets }} 套）
      </button>
      <button
        v-for="grp in groups"
        :key="grp.title"
        type="button"
        role="tab"
        :aria-selected="activeGroup === grp.title"
        class="atlas-filter-tab"
        :class="{ active: activeGroup === grp.title }"
        @click="activeGroup = grp.title"
      >
        {{ grp.title.split(' · ')[0] }}
      </button>
    </div>

    <section
      v-for="grp in visibleGroups"
      :key="grp.title"
      class="atlas-wall-group"
    >
      <h2 :id="grp.anchorId" class="atlas-wall-group-title">{{ grp.title }}</h2>
      <div class="atlas-wall-grid">
        <article
          v-for="item in grp.items"
          :key="item.slug"
          class="atlas-wall-card"
        >
          <a :href="withBase(item.route)" class="atlas-wall-thumb-link" :aria-label="`${item.title}（共 ${item.count} 张）`">
            <AtlasDiagramCover :slug="item.slug" :count="item.count" />
          </a>
          <div class="atlas-wall-body">
            <h3 class="atlas-wall-title">
              <a :href="withBase(item.route)">{{ item.title }}</a>
            </h3>
            <p class="atlas-wall-desc">{{ item.summary }}</p>
            <div class="atlas-wall-foot">
              <a :href="withBase(item.route)" class="atlas-wall-action">查看全套图鉴</a>
              <a
                v-if="item.chapterRoute"
                :href="withBase(item.chapterRoute)"
                class="atlas-wall-chapter"
              >
                {{ item.chapterLabel }}
              </a>
            </div>
          </div>
        </article>
      </div>
    </section>
  </div>
</template>
