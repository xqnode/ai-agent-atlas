<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import {
  closeLightbox,
  lightboxIndex,
  lightboxItems,
  lightboxOpen,
} from '../composables/useAtlasUI'

const zoomed = ref(false)
const viewportEl = ref<HTMLDivElement | null>(null)

const current = computed(() => lightboxItems.value[lightboxIndex.value] || null)
const total = computed(() => lightboxItems.value.length)
const counterText = computed(() => {
  if (!total.value) return ''
  const w = total.value >= 10 ? 2 : 1
  const cur = String(lightboxIndex.value + 1).padStart(w, '0')
  const tot = String(total.value).padStart(w, '0')
  return `${cur} / ${tot}`
})

function resetZoom() {
  zoomed.value = false
  if (viewportEl.value) {
    viewportEl.value.scrollTop = 0
    viewportEl.value.scrollLeft = 0
  }
}

function toggleZoom() {
  zoomed.value = !zoomed.value
  if (viewportEl.value) {
    viewportEl.value.scrollTop = 0
    viewportEl.value.scrollLeft = 0
  }
}

function prev() {
  if (lightboxIndex.value > 0) {
    lightboxIndex.value -= 1
    resetZoom()
  }
}

function next() {
  if (lightboxIndex.value < total.value - 1) {
    lightboxIndex.value += 1
    resetZoom()
  }
}

watch(lightboxOpen, (open) => {
  if (typeof document === 'undefined') return
  document.body.style.overflow = open ? 'hidden' : ''
  if (open) resetZoom()
})

function onKeydown(ev: KeyboardEvent) {
  if (!lightboxOpen.value) return
  if (ev.key === 'Escape') {
    ev.preventDefault()
    closeLightbox()
  } else if (ev.key === 'ArrowLeft') {
    ev.preventDefault()
    prev()
  } else if (ev.key === 'ArrowRight') {
    ev.preventDefault()
    next()
  } else if (ev.key === ' ' || ev.key === 'Enter') {
    if ((ev.target as HTMLElement | null)?.tagName !== 'BUTTON') {
      ev.preventDefault()
      toggleZoom()
    }
  }
}

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
})

onUnmounted(() => {
  window.removeEventListener('keydown', onKeydown)
  if (typeof document !== 'undefined') {
    document.body.style.overflow = ''
  }
})
</script>

<template>
  <Teleport to="body">
    <div
      v-if="lightboxOpen && current"
      class="atlas-lightbox"
      :class="{ 'is-zoomed': zoomed }"
      role="dialog"
      aria-modal="true"
      aria-label="工程图鉴全屏暗房预览"
      @click.self="closeLightbox"
    >
      <div class="atlas-lightbox-top">
        <span class="atlas-lightbox-counter">{{ counterText }}</span>
        <span class="atlas-lightbox-caption">{{ current.caption || current.alt || '图鉴预览' }}</span>
        <div class="atlas-lightbox-controls">
          <button
            type="button"
            class="atlas-lightbox-btn"
            :aria-pressed="zoomed"
            @click="toggleZoom"
          >
            {{ zoomed ? '适应窗口' : '1:1 原图' }}
          </button>
          <button
            type="button"
            class="atlas-lightbox-btn atlas-lightbox-close"
            aria-label="关闭灯箱"
            @click="closeLightbox"
          >
            ✕
          </button>
        </div>
      </div>

      <div class="atlas-lightbox-stage" @click.self="closeLightbox">
        <button
          v-if="total > 1"
          type="button"
          class="atlas-lightbox-nav prev"
          :disabled="lightboxIndex <= 0"
          aria-label="上一张"
          @click.stop="prev"
        >
          ‹
        </button>

        <div
          ref="viewportEl"
          class="atlas-lightbox-viewport"
          @click.self="closeLightbox"
        >
          <img
            :src="current.src"
            :alt="current.alt"
            class="atlas-lightbox-img"
            @click.stop="toggleZoom"
          />
        </div>

        <button
          v-if="total > 1"
          type="button"
          class="atlas-lightbox-nav next"
          :disabled="lightboxIndex >= total - 1"
          aria-label="下一张"
          @click.stop="next"
        >
          ›
        </button>
      </div>

      <div class="atlas-lightbox-hint" aria-hidden="true">
        点击图片切换 1:1 原图缩放 · 键盘 ← / → 切换图鉴 · ESC 关闭
      </div>
    </div>
  </Teleport>
</template>
