<script setup lang="ts">
import { computed } from 'vue'
import { withBase } from 'vitepress'
import { openSingleLightbox } from '../composables/useAtlasUI'

interface PlateItem {
  src: string
  alt: string
  caption?: string
}

const props = withDefaults(
  defineProps<{
    items: PlateItem[]
    cols?: number
  }>(),
  { cols: 2 },
)

const resolvedItems = computed(() =>
  props.items.map((it) => ({
    src: /^https?:\/\//i.test(it.src) ? it.src : withBase(it.src),
    alt: it.alt || it.caption || '',
    caption: it.caption || it.alt || '',
  })),
)

function openAt(idx: number) {
  const item = resolvedItems.value[idx]
  if (!item) return
  openSingleLightbox(item.src, item.alt, item.caption)
}
</script>

<template>
  <div class="atlas-gallery" :class="`atlas-gallery-cols-${cols}`">
    <figure v-for="(item, idx) in resolvedItems" :key="item.src" class="atlas-plate">
      <button
        type="button"
        class="atlas-plate-stage"
        :aria-label="`${item.caption || item.alt}（点击在暗房灯箱中放大查看）`"
        @click="openAt(idx)"
      >
        <img
          :src="item.src"
          :alt="item.alt"
          :data-atlas-caption="item.caption"
          data-atlas-zoomable="true"
          loading="lazy"
          decoding="async"
        />
        <span class="atlas-zoom-badge" aria-hidden="true">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <circle cx="11" cy="11" r="7" />
            <line x1="20" y1="20" x2="16.65" y2="16.65" />
            <line x1="11" y1="8" x2="11" y2="14" />
            <line x1="8" y1="11" x2="14" y2="11" />
          </svg>
        </span>
      </button>
      <figcaption v-if="item.caption" class="atlas-plate-caption">{{ item.caption }}</figcaption>
    </figure>
  </div>
</template>
