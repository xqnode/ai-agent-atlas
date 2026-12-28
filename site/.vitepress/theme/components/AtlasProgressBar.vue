<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'

const progress = ref(0)
let raf = 0

function update() {
  raf = 0
  if (typeof window === 'undefined') return
  const doc = document.documentElement
  const scrollHeight = doc.scrollHeight - window.innerHeight
  if (scrollHeight <= 40) {
    progress.value = 0
    return
  }
  const pct = Math.min(100, Math.max(0, (window.scrollY / scrollHeight) * 100))
  progress.value = pct
}

function onScroll() {
  if (!raf) raf = window.requestAnimationFrame(update)
}

onMounted(() => {
  update()
  window.addEventListener('scroll', onScroll, { passive: true })
  window.addEventListener('resize', onScroll, { passive: true })
})

onUnmounted(() => {
  if (raf) window.cancelAnimationFrame(raf)
  window.removeEventListener('scroll', onScroll)
  window.removeEventListener('resize', onScroll)
})
</script>

<template>
  <div class="atlas-progress-track" aria-hidden="true">
    <div class="atlas-progress-bar" :style="{ width: `${progress}%` }" />
  </div>
</template>
