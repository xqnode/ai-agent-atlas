<script setup lang="ts">
import { computed } from 'vue'
import { withBase } from 'vitepress'
import { openSingleLightbox } from '../composables/useAtlasUI'

const props = defineProps<{
  src: string
  alt?: string
  caption?: string
  href?: string
  maxWidth?: number
}>()

const resolvedSrc = computed(() =>
  /^https?:\/\//i.test(props.src) ? props.src : withBase(props.src),
)
const resolvedHref = computed(() => {
  if (!props.href) return ''
  return /^https?:\/\//i.test(props.href) ? props.href : withBase(props.href)
})
const displayCaption = computed(() => props.caption || props.alt || '')
const stageStyle = computed(() =>
  props.maxWidth ? { maxWidth: `${props.maxWidth}px` } : undefined,
)

function onZoom() {
  if (props.href) return
  openSingleLightbox(resolvedSrc.value, props.alt || '', displayCaption.value)
}
</script>

<template>
  <figure class="atlas-figure" :class="{ 'atlas-figure-linked': !!resolvedHref }">
    <div class="atlas-figure-stage" :style="stageStyle">
      <a v-if="resolvedHref" :href="resolvedHref" class="atlas-figure-link">
        <img :src="resolvedSrc" :alt="alt || ''" loading="lazy" decoding="async" />
      </a>
      <button
        v-else
        type="button"
        class="atlas-figure-btn"
        :aria-label="`${alt || '工程架构图'}（点击全屏放大查看）`"
        @click="onZoom"
      >
        <img
          :src="resolvedSrc"
          :alt="alt || ''"
          :data-atlas-caption="displayCaption"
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
    </div>
    <figcaption v-if="displayCaption" class="atlas-figure-caption">{{ displayCaption }}</figcaption>
  </figure>
</template>
