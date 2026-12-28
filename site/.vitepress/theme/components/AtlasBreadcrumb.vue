<script setup lang="ts">
import { computed } from 'vue'
import { useData, withBase } from 'vitepress'
import atlasData from '@atlas-data'

const { frontmatter } = useData()

const crumbs = computed(() => {
  const route = frontmatter.value.atlasRoute as string | undefined
  if (!route || route === '/') return []
  return (atlasData.breadcrumbsByRoute[route] || []) as Array<{ label: string; route: string }>
})
</script>

<template>
  <nav v-if="crumbs.length >= 2" class="atlas-breadcrumb" aria-label="面包屑导航">
    <template v-for="(item, idx) in crumbs" :key="item.route">
      <span v-if="idx > 0" class="atlas-breadcrumb-sep" aria-hidden="true">/</span>
      <span v-if="idx === crumbs.length - 1" class="atlas-breadcrumb-current">{{ item.label }}</span>
      <a v-else :href="withBase(item.route)" class="atlas-breadcrumb-link">{{ item.label }}</a>
    </template>
  </nav>
</template>
