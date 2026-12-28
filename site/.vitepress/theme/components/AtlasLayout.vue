<script setup lang="ts">
import DefaultTheme from 'vitepress/theme'
import { useData, useRoute } from 'vitepress'
import { nextTick, onMounted, onUnmounted, watch } from 'vue'
import AtlasProgressBar from './AtlasProgressBar.vue'
import AtlasBreadcrumb from './AtlasBreadcrumb.vue'
import AtlasFooter from './AtlasFooter.vue'
import AtlasNotFound from './AtlasNotFound.vue'
import AtlasSearchButton from './AtlasSearchButton.vue'
import AtlasSearchModal from './AtlasSearchModal.vue'
import AtlasLightbox from './AtlasLightbox.vue'
import { openSingleLightbox, saveLastRead } from '../composables/useAtlasUI'

const { Layout } = DefaultTheme
const route = useRoute()
const { frontmatter, page } = useData()

function syncSidebarActiveView() {
  if (typeof document === 'undefined') return
  nextTick(() => {
    setTimeout(() => {
      // Auto-expand any collapsed ancestor sidebar group containing the active route
      const collapsedActive = document.querySelectorAll<HTMLElement>(
        '.VPSidebar .VPSidebarItem.has-active.collapsed > .item',
      )
      collapsedActive.forEach((item) => item.click())

      // Smoothly center the active item in the scrollable sidebar
      setTimeout(() => {
        const activeEl = document.querySelector<HTMLElement>(
          '.VPSidebar .VPSidebarItem.is-active > .item',
        )
        if (activeEl) {
          activeEl.scrollIntoView({ block: 'center', behavior: 'instant' as ScrollBehavior })
        }
      }, 60)
    }, 40)
  })
}

function recordReadingProgress() {
  const atlasRoute = frontmatter.value.atlasRoute as string | undefined
  if (!atlasRoute || atlasRoute === '/') return
  saveLastRead({
    route: atlasRoute,
    title: page.value.title || String(frontmatter.value.title || ''),
    section: String(frontmatter.value.atlasSection || '全书目录'),
  })
}

function mountMobileBackToTop() {
  if (typeof document === 'undefined') return
  nextTick(() => {
    const container = document.querySelector<HTMLElement>('.VPLocalNav .container')
    if (!container) return
    if (container.querySelector('.atlas-mobile-top-btn')) return
    const btn = document.createElement('button')
    btn.type = 'button'
    btn.className = 'atlas-mobile-top-btn'
    btn.setAttribute('aria-label', '回到顶部')
    btn.title = '回到顶部'
    btn.textContent = '↑'
    btn.addEventListener('click', () => {
      window.scrollTo({ top: 0, behavior: 'smooth' })
    })
    container.appendChild(btn)
  })
}

function onDocImageClick(ev: MouseEvent) {
  const target = ev.target as HTMLElement | null
  if (!target || target.tagName !== 'IMG') return
  // Already handled by AtlasFigure / AtlasGallery buttons
  if (target.closest('button, a, .atlas-wall-card')) return
  const docEl = target.closest('.vp-doc')
  if (!docEl) return
  const src = target.getAttribute('src') || ''
  if (!src || /shields\.io|favicon\.svg|codenice\.svg/i.test(src)) return
  ev.preventDefault()
  openSingleLightbox(src, target.getAttribute('alt') || '', target.getAttribute('alt') || '')
}

function clearStale404HeadTags() {
  if (typeof document === 'undefined' || page.value.isNotFound) return
  document.head.querySelectorAll('[data-atlas-404="1"]').forEach((el) => el.remove())
}

onMounted(() => {
  clearStale404HeadTags()
  syncSidebarActiveView()
  recordReadingProgress()
  mountMobileBackToTop()
  document.addEventListener('click', onDocImageClick)
})

onUnmounted(() => {
  document.removeEventListener('click', onDocImageClick)
})

watch(
  () => route.path,
  () => {
    clearStale404HeadTags()
    syncSidebarActiveView()
    recordReadingProgress()
    mountMobileBackToTop()
  },
)
</script>

<template>
  <Layout>
    <template #layout-top>
      <AtlasProgressBar />
    </template>

    <template #nav-bar-content-before>
      <AtlasSearchButton />
    </template>

    <template #doc-before>
      <AtlasBreadcrumb />
    </template>

    <template #doc-after>
      <AtlasFooter />
    </template>

    <template #page-bottom>
      <AtlasFooter />
    </template>

    <template #not-found>
      <AtlasNotFound />
    </template>

    <template #layout-bottom>
      <AtlasSearchModal />
      <AtlasLightbox />
    </template>
  </Layout>
</template>
