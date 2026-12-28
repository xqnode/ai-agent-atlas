<script setup lang="ts">
import { withBase } from 'vitepress'
import { openSearchModal } from '../composables/useAtlasUI'
import AtlasFooter from './AtlasFooter.vue'
</script>

<template>
  <div class="atlas-not-found-wrap">
    <div class="atlas-not-found">
      <div class="atlas-not-found-code">404</div>
      <h1>页面未找到或已迁移至目录地址</h1>
      <p>
        《AI Agent 应用开发体系大全》（<code>ai-agent-atlas</code>）已全面采用独立静态目录路由，可返回首页、查看全书 6 卷地图或直接站内搜索。
      </p>
      <div class="atlas-not-found-actions">
        <a class="atlas-btn atlas-btn-primary" :href="withBase('/')">返回首页总览</a>
        <a class="atlas-btn atlas-btn-ghost" :href="withBase('/book/')">全书 6 卷地图</a>
        <button class="atlas-btn atlas-btn-ghost" type="button" @click="openSearchModal">
          打开站内搜索
        </button>
      </div>
    </div>
    <AtlasFooter />
  </div>
</template>
