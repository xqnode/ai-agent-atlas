import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig, type HeadConfig } from 'vitepress'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const SITE_DIR = path.resolve(__dirname, '..')
const GEN_DIR = path.join(SITE_DIR, '.generated')
const DATA_PATH = path.join(GEN_DIR, 'atlas-data.json')

const SITE_NAME = 'AI Agent 应用开发体系大全'
const SITE_CODE = 'ai-agent-atlas'
const AUTHOR_NAME = '程序员青戈'
const AUTHOR_GITHUB_URL = 'https://github.com/xqnode'
const AUTHOR_BILIBILI_URL = 'https://space.bilibili.com/402779077'
const REPO_URL = 'https://github.com/xqnode/ai-agent-atlas'
const MAIN_SITE_NAME = '青戈AI小栈'
const MAIN_SITE_DOMAIN = 'ai.codenice.cn'
const MAIN_SITE_URL =
  'https://ai.codenice.cn/?utm_source=github&utm_medium=atlas_site&utm_campaign=ai-agent-atlas'
const GOOGLE_SITE_VERIFICATION = 'aUOT6ZKCqosfNSlt_0G_OgNdWm9ZtLFk70WgkGqEkRI'
const BING_SITE_VERIFICATION = 'ECC11361853BF848F8E297304AC3ADD7'
const BAIDU_SITE_VERIFICATION = 'codeva-BYSWicDUEw'

interface AtlasData {
  baseUrl: string
  origin: string
  basePath: string
  viteBase: string
  stats: {
    chapterCount: number
    volumeCount: number
    diagramSetCount: number
    diagramPlateCount: number
    chapterIllustrationCount: number
    snippetCount: number
    starterCount: number
    interviewQuestionCount: number
  }
  sidebarGroups: any[]
  pagesByRoute: Record<string, any>
  breadcrumbsByRoute: Record<string, Array<{ label: string; route: string }>>
}

function loadAtlasData(): AtlasData {
  if (!fs.existsSync(DATA_PATH)) {
    throw new Error(`缺少 ${DATA_PATH}，请先执行 node site/scripts/prepare-content.mjs`)
  }
  return JSON.parse(fs.readFileSync(DATA_PATH, 'utf8'))
}

const atlasData = loadAtlasData()

function slugifyHeading(text: string): string {
  const plain = String(text || '')
    .replace(/!?\[([^\]]*)\]\([^)]+\)/g, '$1')
    .replace(/<[^>]+>/g, ' ')
    .replace(/__/g, '')
    .replace(/[`*~]/g, '')
    .replace(/\s+/g, ' ')
    .trim()
  const slug = plain
    .toLowerCase()
    .replace(/[^\w\u4e00-\u9fff-]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .replace(/-{2,}/g, '-')
  return slug || 'section'
}

/* ---------- Offline Inline Math Markdown-it Plugin ---------- */

const MATH_SYMBOLS: Array<[string, string]> = [
  ['\\rightarrow', '&rarr;'],
  ['\\leftarrow', '&larr;'],
  ['\\approx', '&approx;'],
  ['\\times', '&times;'],
  ['\\ldots', '&hellip;'],
  ['\\cdots', '&ctdot;'],
  ['\\infty', '&infin;'],
  ['\\alpha', '&alpha;'],
  ['\\gamma', '&gamma;'],
  ['\\lambda', '&lambda;'],
  ['\\sigma', '&sigma;'],
  ['\\theta', '&theta;'],
  ['\\dots', '&hellip;'],
  ['\\cdot', '&middot;'],
  ['\\beta', '&beta;'],
  ['\\div', '&divide;'],
  ['\\leq', '&le;'],
  ['\\geq', '&ge;'],
  ['\\neq', '&ne;'],
  ['\\le', '&le;'],
  ['\\ge', '&ge;'],
  ['\\ne', '&ne;'],
  ['\\pm', '&plusmn;'],
  ['\\to', '&rarr;'],
  ['\\mu', '&mu;'],
]

const INLINE_MATH_RE = /(?<!\$)\$(?!\$|\s)([^$\n]{1,80}?)(?<!\s)\$(?!\$)/g
const CJK_RE = /[\u4e00-\u9fff]/
const PURE_NUMBER_RE = /^[0-9][0-9,._%]*$/
const MATH_SIGNAL_RE = /[A-Za-z\\+\-=*/^_{}()<>]/

function escapeHtml(s: string): string {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}

function renderInlineMathExpr(rawExpr: string): string {
  let out = escapeHtml(rawExpr.trim())
  for (const [cmd, entity] of MATH_SYMBOLS) {
    out = out.split(cmd).join(entity)
  }
  out = out.replace(/_\{([^{}]+)\}/g, '<sub>$1</sub>')
  out = out.replace(/\^\{([^{}]+)\}/g, '<sup>$1</sup>')
  out = out.replace(/_([A-Za-z0-9])/g, '<sub>$1</sub>')
  out = out.replace(/\^([A-Za-z0-9])/g, '<sup>$1</sup>')
  const parts = out.split(/(<[^>]+>|&[a-zA-Z]+;)/)
  for (let i = 0; i < parts.length; i += 2) {
    parts[i] = parts[i].replace(/\b([A-Za-z])\b/g, '<i>$1</i>')
  }
  return `<span class="math-inline">${parts.join('')}</span>`
}

function installInlineMathPlugin(md: any) {
  md.core.ruler.after('inline', 'atlas_inline_math', (state: any) => {
    for (const blockToken of state.tokens) {
      if (blockToken.type !== 'inline' || !blockToken.children) continue
      const nextChildren: any[] = []
      for (const child of blockToken.children) {
        if (child.type !== 'text' || !child.content.includes('$')) {
          nextChildren.push(child)
          continue
        }
        const src: string = child.content
        let lastIdx = 0
        let matchedAny = false
        INLINE_MATH_RE.lastIndex = 0
        let m: RegExpExecArray | null
        while ((m = INLINE_MATH_RE.exec(src)) !== null) {
          const inner = m[1]
          if (CJK_RE.test(inner) || PURE_NUMBER_RE.test(inner) || !MATH_SIGNAL_RE.test(inner)) {
            continue
          }
          matchedAny = true
          if (m.index > lastIdx) {
            const t = new state.Token('text', '', 0)
            t.content = src.slice(lastIdx, m.index)
            nextChildren.push(t)
          }
          const htmlTok = new state.Token('html_inline', '', 0)
          htmlTok.content = renderInlineMathExpr(inner)
          nextChildren.push(htmlTok)
          lastIdx = m.index + m[0].length
        }
        if (!matchedAny) {
          nextChildren.push(child)
        } else if (lastIdx < src.length) {
          const t = new state.Token('text', '', 0)
          t.content = src.slice(lastIdx)
          nextChildren.push(t)
        }
      }
      blockToken.children = nextChildren
    }
  })
}

/* ---------- Smart Data Table Column Sizing Plugin ---------- */

function visualUnits(text: string): number {
  const plain = text.replace(/<[^>]+>/g, '').trim()
  let u = 0
  for (const ch of plain) {
    u += ch.charCodeAt(0) > 127 ? 1.0 : 0.55
  }
  return u
}

function installSmartTablePlugin(md: any) {
  md.core.ruler.after('atlas_inline_math', 'atlas_smart_tables', (state: any) => {
    const tokens = state.tokens
    for (let i = 0; i < tokens.length; i++) {
      if (tokens[i].type !== 'table_open') continue
      let endIdx = i + 1
      let depth = 1
      while (endIdx < tokens.length && depth > 0) {
        if (tokens[endIdx].type === 'table_open') depth++
        else if (tokens[endIdx].type === 'table_close') depth--
        endIdx++
      }
      const tableSlice = tokens.slice(i, endIdx)
      const thTokens: any[] = []
      const thUnits: number[] = []
      const tdRows: Array<Array<{ tok: any; units: number }>> = []

      let inThead = false
      let curRow: Array<{ tok: any; units: number }> | null = null
      for (let j = 0; j < tableSlice.length; j++) {
        const t = tableSlice[j]
        if (t.type === 'thead_open') inThead = true
        else if (t.type === 'thead_close') inThead = false
        else if (t.type === 'tr_open' && !inThead) curRow = []
        else if (t.type === 'tr_close' && !inThead && curRow) {
          tdRows.push(curRow)
          curRow = null
        } else if (t.type === 'th_open') {
          const inline = tableSlice[j + 1]
          const text = inline && inline.type === 'inline' ? inline.content : ''
          thTokens.push(t)
          thUnits.push(visualUnits(text))
        } else if (t.type === 'td_open' && curRow) {
          const inline = tableSlice[j + 1]
          const text = inline && inline.type === 'inline' ? inline.content : ''
          curRow.push({ tok: t, units: visualUnits(text) })
        }
      }

      const numCols = thTokens.length
      if (numCols < 2 || tdRows.length === 0) continue

      const maxTdUnits = new Array<number>(numCols).fill(0)
      for (const row of tdRows) {
        for (let c = 0; c < Math.min(row.length, numCols); c++) {
          if (row[c].units > maxTdUnits[c]) maxTdUnits[c] = row[c].units
        }
      }

      const hasLongCol = maxTdUnits.some((u) => u > 12)
      const colClasses = new Array<string>(numCols).fill('')
      let budget = 0
      const maxBudget = numCols <= 4 ? 24 : 20
      const order = Array.from({ length: numCols }, (_, idx) => idx).sort(
        (a, b) => Math.max(thUnits[a], maxTdUnits[a]) - Math.max(thUnits[b], maxTdUnits[b]),
      )

      for (const idx of order) {
        if (!hasLongCol) break
        const colMax = Math.max(thUnits[idx], maxTdUnits[idx])
        if (thUnits[idx] <= 6.5 && maxTdUnits[idx] <= 6.5 && budget + colMax <= maxBudget) {
          colClasses[idx] = 'col-tight'
          budget += Math.max(colMax, 3)
        } else if (
          thUnits[idx] <= 9 &&
          maxTdUnits[idx] <= 12 &&
          numCols <= 4 &&
          budget + colMax <= maxBudget
        ) {
          colClasses[idx] = 'col-label'
          budget += colMax
        }
      }

      for (let c = 0; c < numCols; c++) {
        if (colClasses[c]) thTokens[c].attrJoin('class', colClasses[c])
        else if (thUnits[c] <= 7) thTokens[c].attrJoin('class', 'th-nowrap')
      }
      for (const row of tdRows) {
        for (let c = 0; c < Math.min(row.length, numCols); c++) {
          if (colClasses[c]) row[c].tok.attrJoin('class', colClasses[c])
        }
      }
      if (numCols >= 4) {
        tokens[i].attrJoin('class', 'atlas-table-wide')
      }
      if (numCols >= 5) {
        tokens[i].attrJoin('class', 'atlas-table-dense')
      }
    }
  })

  const origTableOpen =
    md.renderer.rules.table_open ||
    ((tokens: any, idx: number, options: any, _env: any, self: any) =>
      self.renderToken(tokens, idx, options))
  const origTableClose =
    md.renderer.rules.table_close ||
    ((tokens: any, idx: number, options: any, _env: any, self: any) =>
      self.renderToken(tokens, idx, options))

  md.renderer.rules.table_open = (tokens: any, idx: number, options: any, env: any, self: any) =>
    `<div class="atlas-table-wrap">${origTableOpen(tokens, idx, options, env, self)}`
  md.renderer.rules.table_close = (tokens: any, idx: number, options: any, env: any, self: any) =>
    `${origTableClose(tokens, idx, options, env, self)}</div>`
}

/* ---------- JSON-LD & Docsify Redirect Helpers ---------- */

function buildJsonLd(route: string, pageMeta: any, canonicalUrl: string): string {
  const { baseUrl, origin, basePath, breadcrumbsByRoute } = atlasData
  const authorId = `${baseUrl}#author`
  const siteId = `${baseUrl}#website`
  const mainSiteId = `https://${MAIN_SITE_DOMAIN}/#website`
  const ogImage = `${baseUrl}assets/social-preview.png`

  const graph: any[] = [
    {
      '@type': 'Person',
      '@id': authorId,
      name: AUTHOR_NAME,
      url: AUTHOR_GITHUB_URL,
      sameAs: [AUTHOR_GITHUB_URL, AUTHOR_BILIBILI_URL],
    },
    {
      '@type': 'WebSite',
      '@id': mainSiteId,
      name: MAIN_SITE_NAME,
      url: `https://${MAIN_SITE_DOMAIN}/`,
      inLanguage: 'zh-CN',
      author: { '@id': authorId },
    },
    {
      '@type': 'WebSite',
      '@id': siteId,
      name: SITE_NAME,
      alternateName: SITE_CODE,
      url: baseUrl,
      inLanguage: 'zh-CN',
      description: atlasData.pagesByRoute['/']?.description || SITE_NAME,
      author: { '@id': authorId },
      sameAs: [REPO_URL],
      relatedLink: `https://${MAIN_SITE_DOMAIN}/`,
    },
  ]

  if (pageMeta && !pageMeta.isHome) {
    graph.push({
      '@type': pageMeta.pageType || 'TechArticle',
      headline: pageMeta.title,
      name: pageMeta.title,
      description: pageMeta.description,
      url: canonicalUrl,
      inLanguage: 'zh-CN',
      dateModified: pageMeta.lastmod,
      image: ogImage,
      author: { '@id': authorId },
      isPartOf: { '@id': siteId },
      mainEntityOfPage: { '@type': 'WebPage', '@id': canonicalUrl },
      keywords: ['AI Agent', SITE_CODE, SITE_NAME, AUTHOR_NAME, MAIN_SITE_NAME],
    })
  }

  const crumbs = breadcrumbsByRoute[route] || []
  if (crumbs.length >= 2) {
    graph.push({
      '@type': 'BreadcrumbList',
      itemListElement: crumbs.map((c, idx) => ({
        '@type': 'ListItem',
        position: idx + 1,
        name: c.label,
        item: `${origin}${basePath}${c.route}`,
      })),
    })
  }

  return JSON.stringify({ '@context': 'https://schema.org', '@graph': graph }, null, 2).replace(
    /<\//g,
    '<\\/',
  )
}

function buildDocsifyRedirectCode(basePath: string): string {
  const bp = JSON.stringify(basePath)
  return `(function(){var h=location.hash||'';if(h.indexOf('#/')!==0)return;var raw=h.slice(2),qIdx=raw.indexOf('?'),id='';if(qIdx>=0){var qs=raw.slice(qIdx+1);raw=raw.slice(0,qIdx);var m=qs.match(/(?:^|&)id=([^&]+)/);if(m)id='#'+m[1];}raw=raw.replace(/\\\\/g,'/').replace(/^\\/+|\\/+$/g,'').replace(/\\/{2,}/g,'/').replace(/\\.md$/i,'');if(/(?:^|\\/)\\.\\.(?:\\/|$)/.test(raw)||/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(raw))return;var route='/';if(!raw||/^readme$/i.test(raw))route='/';else if(/^changelog$/i.test(raw))route='/changelog/';else if(/^contributing$/i.test(raw))route='/contributing/';else if(/\\/readme$/i.test(raw))route='/'+raw.replace(/\\/readme$/i,'')+'/';else route='/'+raw+'/';var bp=${bp};var dest=bp+route+id;try{var parsed=new URL(dest,location.origin);if(parsed.origin!==location.origin)return;location.replace(parsed.pathname+parsed.search+parsed.hash);}catch(e){}})();`
}

function buildPageSeoHead(route: string, pageData: any, isNotFound: boolean): HeadConfig[] {
  const meta = atlasData.pagesByRoute[route]
  const isHome = route === '/'
  const canonicalUrl = isHome
    ? atlasData.baseUrl
    : `${atlasData.origin}${atlasData.basePath}${route}`
  const docTitle = isHome
    ? `${SITE_NAME}（${SITE_CODE}）· ${AUTHOR_NAME} · 实战架构、生产排障与面试`
    : isNotFound
      ? `页面未找到 | ${SITE_NAME}（${SITE_CODE}）`
      : `${meta?.title || pageData.title} | ${SITE_NAME}（${SITE_CODE}）`
  const desc = isNotFound
    ? `《${SITE_NAME}》（${SITE_CODE}）页面未找到，请返回首页或使用站内搜索定位章节、图鉴与防坑源码。`
    : meta?.description ||
      pageData.description ||
      `《${SITE_NAME}》（${SITE_CODE}）— ${AUTHOR_NAME}开源维护的中文 AI Agent 工程手册。`
  const ogImage = `${atlasData.baseUrl}assets/social-preview.png`

  const heads: HeadConfig[] = [
    [
      'meta',
      {
        name: 'robots',
        content: isNotFound ? 'noindex, follow' : 'index, follow, max-image-preview:large',
      },
    ],
  ]

  if (!isNotFound) {
    heads.push(['link', { rel: 'canonical', href: canonicalUrl }])
  }

  heads.push(
    ['meta', { property: 'og:type', content: isHome ? 'website' : 'article' }],
    ['meta', { property: 'og:locale', content: 'zh_CN' }],
    ['meta', { property: 'og:site_name', content: `${SITE_NAME}（${SITE_CODE}）` }],
    ['meta', { property: 'og:url', content: canonicalUrl }],
    ['meta', { property: 'og:title', content: docTitle }],
    ['meta', { property: 'og:description', content: desc }],
    ['meta', { property: 'og:image', content: ogImage }],
    ['meta', { property: 'og:image:width', content: '1280' }],
    ['meta', { property: 'og:image:height', content: '640' }],
    ['meta', { property: 'og:image:alt', content: `${SITE_NAME}（${SITE_CODE}）` }],
    ['meta', { name: 'twitter:card', content: 'summary_large_image' }],
    ['meta', { name: 'twitter:title', content: docTitle }],
    ['meta', { name: 'twitter:description', content: desc }],
    ['meta', { name: 'twitter:image', content: ogImage }],
    ['script', { type: 'application/ld+json' }, buildJsonLd(route, meta, canonicalUrl)],
  )

  return heads
}

function pageRelPathToRoute(relativePath: string): string {
  const norm = relativePath.replace(/\\/g, '/')
  if (norm === 'index.md') return '/'
  if (norm === '404.md') return '/404.html'
  if (norm.endsWith('/index.md')) {
    return `/${norm.slice(0, -'/index.md'.length)}/`
  }
  return `/${norm.replace(/\.md$/, '')}/`
}

export default defineConfig({
  lang: 'zh-CN',
  title: SITE_NAME,
  titleTemplate: `:title | ${SITE_NAME}（${SITE_CODE}）`,
  description: atlasData.pagesByRoute['/']?.description || SITE_NAME,
  srcDir: '.generated',
  srcExclude: ['public/**'],
  outDir: process.env.ATLAS_OUT_DIR || '../_site',
  base: atlasData.viteBase,
  cleanUrls: true,
  appearance: true,
  lastUpdated: false,
  ignoreDeadLinks: [
    /^\/llms\.txt$/,
    /^\/sitemap\.xml$/,
    /^\/raw-md\//,
    /\.(?:png|webp|jpg|jpeg|svg)$/i,
  ],

  head: [
    ['meta', { name: 'keywords', content: `AI Agent, ${SITE_CODE}, ${SITE_NAME}, ${AUTHOR_NAME}, ${MAIN_SITE_NAME}, Context Engineering, RAG, Memory, LangGraph, MCP, Eval Harness` }],
    ['meta', { name: 'author', content: AUTHOR_NAME }],
    ['meta', { name: 'google-site-verification', content: GOOGLE_SITE_VERIFICATION }],
    ['meta', { name: 'msvalidate.01', content: BING_SITE_VERIFICATION }],
    ['meta', { name: 'baidu-site-verification', content: BAIDU_SITE_VERIFICATION }],
    ['meta', { name: 'theme-color', content: '#FFFFFF', media: '(prefers-color-scheme: light)' }],
    ['meta', { name: 'theme-color', content: '#141413', media: '(prefers-color-scheme: dark)' }],
    ['link', { rel: 'icon', type: 'image/svg+xml', href: `${atlasData.basePath}/assets/favicon.svg` }],
  ],

  markdown: {
    theme: {
      light: 'vitesse-light',
      dark: 'vitesse-dark',
    },
    anchor: {
      slugify: slugifyHeading,
    },
    container: {
      tipLabel: '提示',
      warningLabel: '注意边界',
      dangerLabel: '高危警示',
      infoLabel: '说明',
      detailsLabel: '展开查看',
    },
    config(md) {
      installInlineMathPlugin(md)
      installSmartTablePlugin(md)
    },
  },

  transformPageData(pageData) {
    const isNotFound = pageData.isNotFound || pageData.relativePath === '404.md'
    if (isNotFound) return
    const route = pageRelPathToRoute(pageData.relativePath)
    const seoHead = buildPageSeoHead(route, pageData, false)
    pageData.frontmatter.head = [...(pageData.frontmatter.head || []), ...seoHead]
  },

  transformHead({ pageData }) {
    const heads: HeadConfig[] = []
    const isNotFound = pageData.isNotFound || pageData.relativePath === '404.md'
    const route = isNotFound ? '/404.html' : pageRelPathToRoute(pageData.relativePath)

    if (isNotFound) {
      for (const entry of buildPageSeoHead('/404.html', pageData, true)) {
        const [tag, attrs, content] = entry
        const taggedAttrs = { ...(attrs || {}), 'data-atlas-404': '1' }
        heads.push(content !== undefined ? [tag, taggedAttrs, content] : [tag, taggedAttrs])
      }
    }

    if (route === '/' || isNotFound) {
      heads.push(['script', {}, buildDocsifyRedirectCode(atlasData.basePath)])
    }

    return heads
  },

  themeConfig: {
    logo: '/assets/favicon.svg',
    siteTitle: SITE_NAME,
    nav: [
      { text: '全书地图', link: '/book/', activeMatch: '^/book/(?!06-career)' },
      { text: `${atlasData.stats.diagramSetCount} 套图鉴`, link: '/diagrams/', activeMatch: '^/diagrams/' },
      { text: `${atlasData.stats.snippetCount} 段源码`, link: '/snippets/', activeMatch: '^/snippets/' },
      { text: '3 分钟模板', link: '/starters/01-rag-hybrid-acl/', activeMatch: '^/starters/' },
      { text: '简历与面试', link: '/book/06-career-and-interview/', activeMatch: '^/(?:interview/|book/06-career)' },
      { text: MAIN_SITE_NAME, link: MAIN_SITE_URL },
    ],
    sidebar: atlasData.sidebarGroups,
    socialLinks: [{ icon: 'github', link: REPO_URL }],
    outline: {
      level: [2, 3],
      label: '本页目录',
    },
    docFooter: {
      prev: '上一节',
      next: '下一节',
    },
    sidebarMenuLabel: '菜单',
    returnToTopLabel: '回到顶部',
    darkModeSwitchLabel: '阅读主题',
    lightModeSwitchTitle: '切换到浅色阅读模式',
    darkModeSwitchTitle: '切换到深色阅读模式',
    externalLinkIcon: true,
  },

  vite: {
    resolve: {
      alias: {
        '@atlas-data': DATA_PATH,
      },
    },
  },
})
