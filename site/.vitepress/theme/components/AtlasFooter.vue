<script setup lang="ts">
import { withBase } from 'vitepress'

const MAIN_SITE_URL =
  'https://ai.codenice.cn/?utm_source=github&utm_medium=atlas_site&utm_campaign=ai-agent-atlas'
const REPO_URL = 'https://github.com/xqnode/ai-agent-atlas'
const BILIBILI_URL = 'https://space.bilibili.com/402779077'
</script>

<template>
  <footer class="atlas-footer">
    <div class="atlas-footer-inner">
      <p class="atlas-footer-triad">
        《AI Agent 应用开发体系大全》（<code>ai-agent-atlas</code>）由
        <strong>程序员青戈</strong> 开源维护，延伸企业级实战源码与在线面试题库见
        <a :href="MAIN_SITE_URL" target="_blank" rel="noopener">青戈AI小栈（ai.codenice.cn）</a>
      </p>

      <nav class="atlas-footer-links" aria-label="页脚链接">
        <a :href="REPO_URL" target="_blank" rel="noopener">GitHub 源码仓</a>
        <a :href="MAIN_SITE_URL" target="_blank" rel="noopener">青戈AI小栈</a>
        <a :href="BILIBILI_URL" target="_blank" rel="noopener">B 站主页（程序员青戈）</a>
        <a :href="withBase('/llms.txt')">llms.txt</a>
        <a :href="withBase('/sitemap.xml')">sitemap.xml</a>
        <a :href="withBase('/contributing/')">参与贡献</a>
        <a :href="`${REPO_URL}/blob/main/LICENSE`" target="_blank" rel="noopener">MIT License</a>
      </nav>

      <p class="atlas-footer-note">
        本开源手册正文、图鉴与零依赖模板按 MIT 协议免费开放；如需完整企业级前后端项目源码与按模块拆解的在线题库，请访问青戈AI小栈（ai.codenice.cn）或关注微信公众号「程序员青戈」。
      </p>
    </div>
  </footer>
</template>
