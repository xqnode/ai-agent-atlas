<script setup lang="ts">
import { openSearchModal } from '../composables/useAtlasUI'
</script>

<template>
  <button
    type="button"
    class="atlas-nav-search-btn"
    aria-label="搜索全站章节、图鉴、源码与面试题"
    @click="openSearchModal"
  >
    <svg
      width="15"
      height="15"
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
    <span class="atlas-nav-search-text">搜索手册</span>
    <kbd class="atlas-nav-search-kbd">⌘K</kbd>
  </button>
</template>
