#!/usr/bin/env node
/**
 * Pre-build content staging pipeline for ai-agent-atlas VitePress site.
 *
 * Reads native GitHub Markdown & Python snippets from the repo root WITHOUT modifying
 * any source file, stages clean directory-routed Markdown (`<route>/index.md`) into
 * `site/.generated/`, copies images & SEO verification files into `site/.generated/public/`,
 * and emits `atlas-data.json`, `search-index.json`, `sitemap.xml`, and `robots.txt`.
 */

import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const SITE_DIR = path.resolve(__dirname, '..')
const ROOT_DIR = path.resolve(SITE_DIR, '..')
const GEN_DIR = path.join(SITE_DIR, '.generated')
const GEN_PUBLIC = path.join(GEN_DIR, 'public')

export const DEFAULT_BASE_URL = 'https://atlas.codenice.cn/'
export const REPO_URL = 'https://github.com/xqnode/ai-agent-atlas'
export const REPO_BLOB_BASE = `${REPO_URL}/blob/main/`
export const SITE_NAME = 'AI Agent 应用开发体系大全'
export const SITE_CODE = 'ai-agent-atlas'
export const AUTHOR_NAME = '程序员青戈'
export const AUTHOR_GITHUB_URL = 'https://github.com/xqnode'
export const AUTHOR_BILIBILI_URL = 'https://space.bilibili.com/402779077'
export const MAIN_SITE_NAME = '青戈AI小栈'
export const MAIN_SITE_DOMAIN = 'ai.codenice.cn'
export const MAIN_SITE_URL =
  'https://ai.codenice.cn/?utm_source=github&utm_medium=atlas_site&utm_campaign=ai-agent-atlas'
export const GOOGLE_SITE_VERIFICATION = 'aUOT6ZKCqosfNSlt_0G_OgNdWm9ZtLFk70WgkGqEkRI'
export const BING_SITE_VERIFICATION = 'ECC11361853BF848F8E297304AC3ADD7'
export const BAIDU_SITE_VERIFICATION = 'codeva-BYSWicDUEw'

const SKIP_DIRS = new Set([
  '.git',
  '__pycache__',
  '.ruff_cache',
  '.venv',
  'venv',
  'node_modules',
  '_site',
  '.tmp',
  'site',
])
const CONTENT_SUBDIRS = ['book', 'diagrams', 'starters', 'snippets', 'interview', 'templates']
const IMAGE_EXTS = new Set(['.png', '.jpg', '.jpeg', '.webp', '.svg'])
const CODE_LINK_EXTS = new Set(['.py', '.json', '.jsonl', '.yaml', '.yml', '.example'])
const RESERVED_OUTPUT_FILES = new Set([
  'index.html',
  '404.html',
  'sitemap.xml',
  'robots.txt',
  'search-index.json',
  'llms.txt',
  '.nojekyll',
  '.atlas-site-build',
])

const CURATED_DESCRIPTIONS = {
  'README.md':
    '程序员青戈开源维护的《AI Agent 应用开发体系大全》（ai-agent-atlas）：覆盖四层 12 模块生产架构、14 套高清图鉴、21 段开源 PR 防坑代码、2 套零依赖可跑模板与高频面试追问，延伸实战见青戈AI小栈（ai.codenice.cn）。',
  'book/README.md':
    '《AI Agent 应用开发体系大全》（ai-agent-atlas）全书 6 卷阅读导览与四层 12 模块架构地图，串联 Context、RAG、Memory、编排、多智能体、流式审批、MCP、安全、Harness、观测成本与离线评测。',
  'diagrams/README.md':
    'AI Agent 应用开发体系大全（ai-agent-atlas）14 套共 107 张高清工程架构与简历改写图鉴总目录，覆盖 12 模块全景、KV Cache、RAG、Memory、编排模式、SSE 断连、Harness、Eval 与简历红黑对照。',
  'snippets/README.md':
    '21 段源于真实高星开源项目 PR 的零依赖 Python AI Agent 生产防坑代码，涵盖 SSE 保活与断连止损、HITL 检查点审批幂等、工具目录防投毒与渐进式 Skills、MCP/A2A/AG-UI 协议守卫、纵深防御与 NL2SQL 守卫、代码沙箱最小权限边界、Harness 持久化检查点与围栏租约恢复、真实执行校验闭环与进度账本、缓存断点预算、滞回折叠、RAG 核引、记忆防投毒、多智能体写库仲裁与模型路由结构化容灾。',
}

export function normalizeBaseUrl(rawUrl) {
  const u = new URL((rawUrl || DEFAULT_BASE_URL).trim())
  if (u.protocol !== 'https:' && u.protocol !== 'http:') {
    throw new Error(`非法站点 URL：${rawUrl}`)
  }
  const origin = `${u.protocol}//${u.host}`
  let pathname = u.pathname || '/'
  if (!pathname.endsWith('/')) pathname += '/'
  const basePath = pathname.replace(/\/+$/, '')
  return {
    baseUrl: `${origin}${pathname}`,
    origin,
    basePath,
    viteBase: pathname,
  }
}

export function mdRelToRoute(relPosix) {
  const clean = relPosix.replace(/\\/g, '/').replace(/^\/+/, '')
  if (clean === 'README.md') return '/'
  if (clean === 'CHANGELOG.md') return '/changelog/'
  if (clean === 'CONTRIBUTING.md') return '/contributing/'
  if (clean.endsWith('/README.md')) {
    return `/${clean.slice(0, -'/README.md'.length)}/`
  }
  if (clean.endsWith('.md')) {
    return `/${clean.slice(0, -3)}/`
  }
  return `/${clean}`
}

export function snippetStemToRoute(stem) {
  return `/snippets/${stem}/`
}

export function hrefForRoute(route, basePath) {
  const norm = route.startsWith('/') ? route : `/${route}`
  return basePath ? `${basePath}${norm}` : norm
}

export function slugifyHeading(text, used = null) {
  const plain = cleanInlineMarkdown(text)
  let slug = plain
    .toLowerCase()
    .replace(/[^\w\u4e00-\u9fff-]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .replace(/-{2,}/g, '-')
  if (!slug) slug = 'section'
  if (!used) return slug
  let candidate = slug
  let counter = 2
  while (used.has(candidate)) {
    candidate = `${slug}-${counter}`
    counter += 1
  }
  used.add(candidate)
  return candidate
}

function unescapeHtmlBasic(s) {
  return s
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
}

export function cleanInlineMarkdown(text) {
  let s = String(text || '')
  s = s.replace(/!?\[([^\]]*)\]\([^)]+\)/g, '$1')
  s = s.replace(/<[^>]+>/g, ' ')
  s = s.replace(/__/g, '').replace(/[`*~]/g, '')
  s = unescapeHtmlBasic(s)
  return s.replace(/\s+/g, ' ').trim()
}

function trimDescription(text, maxLen = 156) {
  let cleaned = String(text || '').replace(/\s+/g, ' ').trim()
  if (cleaned.endsWith('：') || cleaned.endsWith(':')) {
    cleaned = cleaned.slice(0, -1).trimEnd() + '。'
  }
  if (cleaned.length <= maxLen) return cleaned
  const win = cleaned.slice(0, maxLen)
  for (const sep of ['。', '！', '？', '；']) {
    const idx = win.lastIndexOf(sep)
    if (idx >= 52) return win.slice(0, idx + 1)
  }
  for (const sep of ['，', ' ']) {
    const idx = win.lastIndexOf(sep)
    if (idx >= 88) return win.slice(0, idx).replace(/[，； ]+$/, '') + '…'
  }
  return win.trimEnd() + '…'
}

function extractTitle(mdText, fallback) {
  for (const line of mdText.split(/\r?\n/)) {
    const s = line.trim()
    if (s.startsWith('# ')) return cleanInlineMarkdown(s.slice(2))
    const m = s.match(/^<h1[^>]*>(.*?)<\/h1>$/i)
    if (m) return cleanInlineMarkdown(m[1])
  }
  return fallback
}

function extractCleanDescription(mdText, title, relPosix) {
  const curated = (CURATED_DESCRIPTIONS[relPosix] || '').trim()
  if (curated) return curated

  const noCode = mdText.replace(/```[\s\S]*?```/gm, '\n')
  const candidates = []
  let buf = []

  const flush = () => {
    if (!buf.length) return
    const joined = buf.join(' ')
    buf = []
    const cleaned = cleanInlineMarkdown(joined)
    if (!cleaned || cleaned.length < 16) return
    if (/^(?:返回首页|返回全书|返回仓库|返回第|上一卷|下一步)/.test(cleaned)) return
    candidates.push(cleaned)
  }

  for (const rawLine of noCode.split(/\r?\n/)) {
    let s = rawLine.trim()
    if (!s) {
      flush()
      continue
    }
    if (
      /^(?:#|\||<|---|\*\*\*|```)/.test(s) ||
      /^>\s*\[!/.test(s) ||
      /^\[返回/.test(s) ||
      /^(?:上一卷|下一步|继续阅读)[：:]/.test(s)
    ) {
      flush()
      continue
    }
    if (s.startsWith('>')) {
      s = s.replace(/^>+\s*/, '').trim()
      if (!s) continue
    }
    if (/^[-*+]\s+/.test(s)) {
      if (candidates.length) break
      continue
    }
    buf.push(s)
  }
  flush()

  const picked = candidates.find((c) => c.trim())
  if (picked) return trimDescription(picked)

  return trimDescription(
    `${title} — 收录于${AUTHOR_NAME}开源维护的《${SITE_NAME}》（${SITE_CODE}），配套高清图鉴、零依赖可跑代码与面试追问，延伸实战见${MAIN_SITE_NAME}（${MAIN_SITE_DOMAIN}）。`,
  )
}

function extractPlainText(mdText) {
  const noCode = mdText.replace(/```[\s\S]*?```/gm, ' ')
  const lines = []
  for (const raw of noCode.split(/\r?\n/)) {
    let s = raw.trim()
    if (!s) continue
    if (/^\|?[\s:-]+(?:\|[\s:-]+)+\|?$/.test(s)) continue
    s = s.replace(/^#{1,6}\s+/, '')
    s = s.replace(/^>+\s*(?:\[![A-Z]+\]\s*)?/, '')
    if (s.includes('|')) s = s.replace(/\|/g, ' ')
    lines.push(s)
  }
  return cleanInlineMarkdown(lines.join(' '))
}

function estimateReadingMetrics(mdText) {
  const plain = extractPlainText(mdText)
  const cjkCount = (plain.match(/[\u4e00-\u9fff]/g) || []).length
  const asciiWords = (plain.match(/[A-Za-z0-9_]+/g) || []).length
  const wordCount = cjkCount + asciiWords
  const readMinutes = Math.max(1, Math.round(wordCount / 360))
  return { wordCount, readMinutes }
}

function collectGitLastmods() {
  const map = new Map()
  try {
    const out = execFileSync(
      'git',
      ['-C', ROOT_DIR, 'log', '--format=__DATE__%cs', '--name-only'],
      { encoding: 'utf8', maxBuffer: 32 * 1024 * 1024 },
    )
    let curDate = ''
    for (const raw of out.split(/\r?\n/)) {
      const s = raw.trim()
      if (!s) continue
      if (s.startsWith('__DATE__')) {
        curDate = s.slice('__DATE__'.length)
      } else if (curDate && !map.has(s)) {
        map.set(s, curDate)
      }
    }
  } catch {
    // Fallback to file mtime
  }
  return map
}

function fileLastmod(absPath, relPosix, gitDates) {
  if (gitDates.has(relPosix)) return gitDates.get(relPosix)
  const st = fs.statSync(absPath)
  return st.mtime.toISOString().slice(0, 10)
}

function walkFiles(dir, predicate, out = []) {
  if (!fs.existsSync(dir)) return out
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.isDirectory()) {
      if (SKIP_DIRS.has(entry.name)) continue
      walkFiles(path.join(dir, entry.name), predicate, out)
    } else if (entry.isFile()) {
      const full = path.join(dir, entry.name)
      if (predicate(full)) out.push(full)
    }
  }
  return out
}

function discoverContentMarkdown() {
  const found = []
  const readme = path.join(ROOT_DIR, 'README.md')
  if (fs.existsSync(readme)) found.push(readme)
  for (const sub of CONTENT_SUBDIRS) {
    const subDir = path.join(ROOT_DIR, sub)
    if (!fs.existsSync(subDir)) continue
    const files = walkFiles(subDir, (p) => p.endsWith('.md'))
    files.sort((a, b) => {
      const ra = path.relative(subDir, a).replace(/\\/g, '/')
      const rb = path.relative(subDir, b).replace(/\\/g, '/')
      const da = ra.split('/').length
      const db = rb.split('/').length
      return da !== db ? da - db : ra.localeCompare(rb)
    })
    found.push(...files)
  }
  for (const name of ['CHANGELOG.md', 'CONTRIBUTING.md']) {
    const p = path.join(ROOT_DIR, name)
    if (fs.existsSync(p)) found.push(p)
  }
  return found
}

function resolveRelativeRepoPath(target, currentRelPosix) {
  let fragment = ''
  let pathOnly = target
  const hashIdx = pathOnly.indexOf('#')
  if (hashIdx >= 0) {
    fragment = decodeURIComponent(pathOnly.slice(hashIdx + 1))
    pathOnly = pathOnly.slice(0, hashIdx)
  }
  const qIdx = pathOnly.indexOf('?')
  if (qIdx >= 0) pathOnly = pathOnly.slice(0, qIdx)
  pathOnly = decodeURIComponent(pathOnly)
  let norm
  if (pathOnly.startsWith('/')) {
    norm = path.posix.normalize(pathOnly.replace(/^\/+/, ''))
  } else {
    const baseDir = path.posix.dirname(currentRelPosix)
    norm = path.posix.normalize(path.posix.join(baseDir === '.' ? '' : baseDir, pathOnly))
  }
  if (norm === '.') norm = ''
  return { relPosix: norm, fragment }
}

function rewriteLinkTarget(rawHref, currentRelPosix, baseUrl, snippetStems) {
  const href = rawHref.trim()
  if (!href || href.startsWith('#') || /^(?:mailto:|javascript:|data:)/i.test(href)) {
    return { href, external: false, isImage: false }
  }
  if (/^https?:\/\//i.test(href)) {
    const cleaned = href.replace(/utm_medium=docsify/g, 'utm_medium=atlas_site')
    const stripped = cleaned.replace(/\/+$/, '')
    if (
      stripped === baseUrl.replace(/\/+$/, '') ||
      stripped === 'https://xqnode.github.io/ai-agent-atlas' ||
      stripped === 'https://atlas.codenice.cn'
    ) {
      return { href: '/', external: false, isImage: false }
    }
    return { href: cleaned, external: true, isImage: false }
  }

  const { relPosix, fragment } = resolveRelativeRepoPath(href, currentRelPosix)
  const ext = path.posix.extname(relPosix).toLowerCase()

  if (ext === '.md') {
    let url = mdRelToRoute(relPosix)
    if (fragment) url += `#${encodeURIComponent(fragment)}`
    return { href: url, external: false, isImage: false }
  }

  // Redirect snippets/*.py to in-site Shiki source reading page!
  if (ext === '.py' && relPosix.startsWith('snippets/') && !relPosix.slice('snippets/'.length).includes('/')) {
    const stem = path.posix.basename(relPosix, '.py')
    if (snippetStems.has(stem)) {
      return { href: snippetStemToRoute(stem), external: false, isImage: false }
    }
  }

  if (relPosix === 'llms.txt') {
    return { href: '/llms.txt', external: false, isImage: false }
  }

  if (CODE_LINK_EXTS.has(ext) || relPosix === 'LICENSE' || relPosix === '.env.example') {
    return { href: `${REPO_BLOB_BASE}${relPosix}`, external: true, isImage: false }
  }

  if (IMAGE_EXTS.has(ext)) {
    return { href: `/${relPosix}`, external: false, isImage: true }
  }

  return { href, external: false, isImage: false }
}

/**
 * Parse top companion link row right below `# H1` (e.g. `[返回...] · [手机端：...] · [源码：...]`)
 * and remove it from body so `<AtlasDocMeta />` renders it cleanly.
 */
function extractTopRelatedLinks(mdText, currentRelPosix, baseUrl, snippetStems) {
  const lines = mdText.split(/\r?\n/)
  let h1Idx = -1
  for (let i = 0; i < Math.min(lines.length, 6); i++) {
    if (lines[i].trim().startsWith('# ')) {
      h1Idx = i
      break
    }
  }
  if (h1Idx === -1) return { mdBody: mdText, relatedLinks: [] }

  // Find first non-empty line after H1
  let metaIdx = -1
  for (let i = h1Idx + 1; i < Math.min(lines.length, h1Idx + 5); i++) {
    if (lines[i].trim()) {
      metaIdx = i
      break
    }
  }
  if (metaIdx === -1) return { mdBody: mdText, relatedLinks: [] }

  const candidate = lines[metaIdx].trim()
  if (!/^\[返回/.test(candidate)) {
    return { mdBody: mdText, relatedLinks: [] }
  }

  const linkRe = /\[([^\]]+)\]\(([^)]+)\)/g
  const relatedLinks = []
  let m
  while ((m = linkRe.exec(candidate)) !== null) {
    const rawLabel = m[1].trim()
    const rawTarget = m[2].trim()
    const resolved = rewriteLinkTarget(rawTarget, currentRelPosix, baseUrl, snippetStems)

    let kind = 'doc'
    let label = rawLabel
    if (rawLabel.startsWith('返回')) {
      kind = 'back'
      label = rawLabel
    } else if (/^(?:手机端|图鉴)/.test(rawLabel) || resolved.href.startsWith('/diagrams/')) {
      kind = 'diagram'
      label = rawLabel
        .replace(/^手机端[：:\s]*/u, '')
        .replace(/^图鉴[：:\s]*/u, '')
        .trim()
    } else if (/^源码/.test(rawLabel) || resolved.href.startsWith('/snippets/')) {
      kind = 'snippet'
      label = rawLabel.replace(/^源码[：:\s]*/u, '').trim()
    } else if (/^模板/.test(rawLabel) || resolved.href.startsWith('/starters/')) {
      kind = 'starter'
      label = rawLabel.trim()
    }

    relatedLinks.push({
      kind,
      label,
      href: resolved.href,
      external: resolved.external,
      isImage: resolved.isImage,
    })
  }

  // Remove the original meta line and insert `<AtlasDocMeta />` right after H1
  const nextLines = [...lines.slice(0, metaIdx), ...lines.slice(metaIdx + 1)]
  return { mdBody: nextLines.join('\n'), relatedLinks }
}

/**
 * Transform Markdown body outside fenced code blocks:
 *  - Rewrite relative links & images to clean routes / `/snippets/<stem>/` / `/public` image paths
 *  - Convert standalone centered chapter diagrams `<p align="center"><img ...></p>` to `<AtlasFigure />`
 *  - Convert consecutive Markdown gallery image tables to `<AtlasGallery />`
 *  - Insert `<AtlasDocMeta />` right under H1 (for non-home pages)
 */
function transformMarkdownBody(mdText, currentRelPosix, baseUrl, snippetStems, { isHome = false } = {}) {
  const parts = []
  // Split preserving fenced code blocks intact
  const fenceRe = /(^|\r?\n)(```[^\n]*\r?\n[\s\S]*?\r?\n```)(?=\r?\n|$)/g
  let last = 0
  let fm
  while ((fm = fenceRe.exec(mdText)) !== null) {
    parts.push({ type: 'prose', text: mdText.slice(last, fm.index + fm[1].length) })
    parts.push({ type: 'code', text: fm[2] })
    last = fm.index + fm[0].length
  }
  parts.push({ type: 'prose', text: mdText.slice(last) })

  const rewriteProse = (prose) => {
    let out = prose

    // 1. Convert Markdown image gallery tables (2 or 3 cols of <img ...>) into <AtlasGallery />
    out = out.replace(
      /(?:^|\n)\|([^\n]+)\|\r?\n\|([:\s|-]+)\|\r?\n\|([^\n]*<img\b[^\n]*)\|/gi,
      (full, headerRow, _sepRow, bodyRow) => {
        const headers = headerRow.split('|').map((s) => s.trim())
        const cells = bodyRow.split('|').map((s) => s.trim())
        if (headers.length < 2 || headers.length !== cells.length) return full
        const items = []
        for (let i = 0; i < cells.length; i++) {
          const imgM = cells[i].match(/<img\b([^>]*)>/i)
          if (!imgM) return full
          const attrs = imgM[1]
          const srcM = attrs.match(/\bsrc=["']([^"']+)["']/i)
          const altM = attrs.match(/\balt=["']([^"']+)["']/i)
          if (!srcM) return full
          const resolved = rewriteLinkTarget(srcM[1], currentRelPosix, baseUrl, snippetStems)
          items.push({
            src: resolved.href,
            alt: altM ? unescapeHtmlBasic(altM[1]) : cleanInlineMarkdown(headers[i]),
            caption: cleanInlineMarkdown(headers[i]),
          })
        }
        const cols = Math.min(Math.max(items.length, 2), 3)
        const jsonAttr = JSON.stringify(items).replace(/'/g, '&#39;')
        return `\n<!--ATLAS_GALLERY_START:${cols}-->${jsonAttr}<!--ATLAS_GALLERY_END-->`
      },
    )

    // Merge consecutive gallery markers with the same column count into one smooth exhibition grid
    let prev = null
    while (prev !== out) {
      prev = out
      out = out.replace(
        /<!--ATLAS_GALLERY_START:(\d+)-->(\[[\s\S]*?\])<!--ATLAS_GALLERY_END-->\s*<!--ATLAS_GALLERY_START:\1-->(\[[\s\S]*?\])<!--ATLAS_GALLERY_END-->/g,
        (_m, cols, a, b) => {
          const merged = [...JSON.parse(a), ...JSON.parse(b)]
          return `<!--ATLAS_GALLERY_START:${cols}-->${JSON.stringify(merged)}<!--ATLAS_GALLERY_END-->`
        },
      )
    }

    out = out.replace(
      /<!--ATLAS_GALLERY_START:(\d+)-->(\[[\s\S]*?\])<!--ATLAS_GALLERY_END-->/g,
      (_m, cols, jsonStr) => {
        const safeJson = jsonStr.replace(/'/g, '&#39;')
        return `\n<AtlasGallery :cols="${cols}" :items='${safeJson}' />\n`
      },
    )

    // 2. Convert standalone centered <p align="center"><img ...></p> into <AtlasFigure />
    out = out.replace(
      /<p\s+align=["']center["']>\s*<img\b([^>]*)>\s*<\/p>/gi,
      (full, attrs) => {
        const srcM = attrs.match(/\bsrc=["']([^"']+)["']/i)
        const altM = attrs.match(/\balt=["']([^"']+)["']/i)
        const widthM = attrs.match(/\bwidth=["']?(\d+)["']?/i)
        if (!srcM) return full
        const resolved = rewriteLinkTarget(srcM[1], currentRelPosix, baseUrl, snippetStems)
        const alt = altM ? unescapeHtmlBasic(altM[1]).replace(/"/g, '&quot;') : ''
        const maxW = widthM ? ` :max-width="${widthM[1]}"` : ''
        return `<AtlasFigure src="${resolved.href}" alt="${alt}"${maxW} />`
      },
    )

    // 3. Convert linked centered plate <p align="center"><a href="..."><img ...></a></p>
    out = out.replace(
      /<p\s+align=["']center["']>\s*<a\b([^>]*)>\s*<img\b([^>]*)>\s*<\/a>\s*<\/p>/gi,
      (full, aAttrs, imgAttrs) => {
        const hrefM = aAttrs.match(/\bhref=["']([^"']+)["']/i)
        const srcM = imgAttrs.match(/\bsrc=["']([^"']+)["']/i)
        const altM = imgAttrs.match(/\balt=["']([^"']+)["']/i)
        const widthM = imgAttrs.match(/\bwidth=["']?(\d+)["']?/i)
        if (!hrefM || !srcM) return full
        const rHref = rewriteLinkTarget(hrefM[1], currentRelPosix, baseUrl, snippetStems)
        const rSrc = rewriteLinkTarget(srcM[1], currentRelPosix, baseUrl, snippetStems)
        const alt = altM ? unescapeHtmlBasic(altM[1]).replace(/"/g, '&quot;') : ''
        const maxW = widthM ? ` :max-width="${widthM[1]}"` : ''
        return `<AtlasFigure src="${rSrc.href}" alt="${alt}" href="${rHref.href}"${maxW} />`
      },
    )

    // 4. Rewrite Markdown links & images (properly handling inline `code` inside link labels while skipping standalone `code`)
    const inlineTokenRe =
      /(!?\[(?:[^\]`]|`[^`\n]+`)*\]\()([^)\s]+)((?:\s+"[^"]*")?\))|(`[^`\n]+`)|(<(?:a|img)\b[^>]*?\b(?:href|src)=["'])([^"']+)(["'])/gi
    out = out.replace(
      inlineTokenRe,
      (m, mdOpen, mdTarget, mdClose, inlineCode, htmlOpen, htmlTarget, htmlClose) => {
        if (inlineCode) return inlineCode
        if (mdOpen && mdTarget) {
          const resolved = rewriteLinkTarget(mdTarget, currentRelPosix, baseUrl, snippetStems)
          return `${mdOpen}${resolved.href}${mdClose}`
        }
        if (htmlOpen && htmlTarget) {
          if (htmlTarget.startsWith('/')) return m
          const resolved = rewriteLinkTarget(htmlTarget, currentRelPosix, baseUrl, snippetStems)
          return `${htmlOpen}${resolved.href}${htmlClose}`
        }
        return m
      },
    )
    return out
  }

  let transformed = parts.map((p) => (p.type === 'prose' ? rewriteProse(p.text) : p.text)).join('')

  if (!isHome) {
    // Inject <AtlasDocMeta /> right after the first `# H1` heading
    transformed = transformed.replace(/^(# .+)$/m, '$1\n\n<AtlasDocMeta />')
  }

  // Legacy Docsify renamed heading anchor compatibility (without modifying source Markdown)
  if (currentRelPosix === 'book/04-runtime-and-evals/README.md') {
    transformed = transformed.replace(
      /^## 本卷立刻可跑的代码资产$/m,
      '<span id="本卷立刻可核对的工程要点" class="atlas-compat-anchor" aria-hidden="true" />\n\n## 本卷立刻可跑的代码资产',
    )
  }

  return transformed
}

/**
 * Extract H2 / H3 sections with matching anchor IDs for MiniSearch section-level indexing.
 */
function extractSectionsForSearch(mdText, pageMeta, basePath) {
  const sections = []
  const usedIds = new Set()
  const lines = mdText.split(/\r?\n/)
  let inFence = false
  let curHeading = ''
  let curAnchor = ''
  let curBuf = []

  const flush = () => {
    const plain = extractPlainText(curBuf.join('\n'))
    if (!curHeading && !plain) return
    const routeUrl = hrefForRoute(pageMeta.route, basePath)
    const fullUrl = curAnchor ? `${routeUrl}#${encodeURIComponent(curAnchor)}` : routeUrl
    sections.push({
      id: `${pageMeta.route}#${curAnchor || 'top'}`,
      route: pageMeta.route,
      url: fullUrl,
      pageTitle: pageMeta.title,
      heading: curHeading || pageMeta.title,
      section: pageMeta.section,
      category: pageMeta.category,
      content: plain.slice(0, 2600),
    })
  }

  for (const line of lines) {
    if (/^\s*```/.test(line)) {
      inFence = !inFence
      continue
    }
    if (inFence) continue
    const hm = line.match(/^(#{2,3})\s+(.+?)\s*$/)
    if (hm) {
      flush()
      curHeading = cleanInlineMarkdown(hm[2])
      curAnchor = slugifyHeading(curHeading, usedIds)
      curBuf = []
      continue
    }
    if (!line.trim().startsWith('# ')) {
      curBuf.push(line)
    }
  }
  flush()

  if (sections.length === 0) {
    sections.push({
      id: `${pageMeta.route}#top`,
      route: pageMeta.route,
      url: hrefForRoute(pageMeta.route, basePath),
      pageTitle: pageMeta.title,
      heading: pageMeta.title,
      section: pageMeta.section,
      category: pageMeta.category,
      content: pageMeta.description,
    })
  }
  return sections
}

/**
 * Parse snippets/README.md table to extract incident summary + upstream PR references per .py file.
 */
function parseSnippetsCatalog() {
  const readmePath = path.join(ROOT_DIR, 'snippets', 'README.md')
  const map = new Map()
  if (!fs.existsSync(readmePath)) return map
  const text = fs.readFileSync(readmePath, 'utf8')
  for (const line of text.split(/\r?\n/)) {
    if (!line.startsWith('| [')) continue
    const cols = line
      .split('|')
      .slice(1, -1)
      .map((c) => c.trim())
    if (cols.length < 4) continue
    const fileM = cols[0].match(/\[([^\]]+\.py)\]\(([^)]+)\)/)
    if (!fileM) continue
    const fileName = fileM[1]
    const stem = path.posix.basename(fileName, '.py')
    const prs = []
    const prRe = /\[([^\]]+)\]\((https?:\/\/[^)]+)\)/g
    let pm
    while ((pm = prRe.exec(cols[2])) !== null) {
      prs.push({ label: pm[1], url: pm[2] })
    }
    map.set(stem, {
      fileName,
      stem,
      problem: cols[1],
      upstreamMarkdown: cols[2],
      prs,
      runCmd: cols[3].replace(/`/g, '').trim(),
    })
  }
  return map
}

function extractPythonDocstring(pyText) {
  const m = pyText.match(/^\s*(?:"""([\s\S]*?)"""|'''([\s\S]*?)''')/)
  if (!m) return ''
  return (m[1] || m[2] || '').trim()
}

/**
 * Discover which chapters reference each snippet stem (for back-links on /snippets/<stem>/).
 */
function mapSnippetsToChapters(bookMdFiles) {
  const map = new Map()
  for (const mdPath of bookMdFiles) {
    const rel = path.relative(ROOT_DIR, mdPath).replace(/\\/g, '/')
    if (!rel.startsWith('book/') || rel.endsWith('README.md')) continue
    const text = fs.readFileSync(mdPath, 'utf8')
    const title = extractTitle(text, path.basename(mdPath, '.md'))
    const route = mdRelToRoute(rel)
    const re = /snippets\/([a-z0-9_]+)\.py/g
    let m
    const seen = new Set()
    while ((m = re.exec(text)) !== null) {
      const stem = m[1]
      if (seen.has(stem)) continue
      seen.add(stem)
      if (!map.has(stem)) map.set(stem, [])
      map.get(stem).push({ title, route })
    }
  }
  return map
}

/**
 * Parse diagrams/README.md to build structured volume-grouped metadata for the 14 diagram sets.
 */
function parseDiagramWallCatalog(gitDates) {
  const readmePath = path.join(ROOT_DIR, 'diagrams', 'README.md')
  const text = fs.readFileSync(readmePath, 'utf8')
  const groups = []
  let currentGroup = null

  for (const line of text.split(/\r?\n/)) {
    const h2 = line.match(/^##\s+(.+)$/)
    if (h2) {
      const grpTitle = h2[1].trim()
      currentGroup = { title: grpTitle, anchorId: slugifyHeading(grpTitle), items: [] }
      groups.push(currentGroup)
      continue
    }
    if (!currentGroup || !line.startsWith('| [')) continue
    const cols = line
      .split('|')
      .slice(1, -1)
      .map((c) => c.trim())
    if (cols.length < 4) continue
    const linkM = cols[0].match(/\[\*\*([^\]]+)\*\*\]\(([^)]+)\)|\[([^\]]+)\]\(([^)]+)\)/)
    if (!linkM) continue
    const title = (linkM[1] || linkM[3]).trim()
    const target = (linkM[2] || linkM[4]).trim()
    const slug = target.split('/')[0]
    const dirAbs = path.join(ROOT_DIR, 'diagrams', slug)
    const imgFiles = fs.existsSync(dirAbs)
      ? fs
          .readdirSync(dirAbs)
          .filter((f) => /\.(png|webp)$/i.test(f))
          .sort()
      : []
    const coverFile = imgFiles[0] || '01.png'

    // Extract linked chapter/volume entry
    let chapterLabel = ''
    let chapterRoute = ''
    const chM = cols[3].match(/\[(?:\*\*)?([^\]]+?)(?:\*\*)?\]\(([^)]+)\)/)
    if (chM) {
      chapterLabel = cleanInlineMarkdown(chM[1])
      const resolved = resolveRelativeRepoPath(chM[2], 'diagrams/README.md')
      chapterRoute = mdRelToRoute(resolved.relPosix)
    }

    currentGroup.items.push({
      slug,
      title,
      route: `/diagrams/${slug}/`,
      count: imgFiles.length || Number(cols[1]) || 0,
      summary: cleanInlineMarkdown(cols[2]),
      cover: `/diagrams/${slug}/${coverFile}`,
      chapterLabel,
      chapterRoute,
      lastmod: fileLastmod(path.join(dirAbs, 'README.md'), `diagrams/${slug}/README.md`, gitDates),
    })
  }
  return groups.filter((g) => g.items.length > 0)
}

function classifyCategory(relPosix) {
  if (relPosix.startsWith('diagrams/')) return '图鉴'
  if (relPosix.startsWith('snippets/')) return '源码'
  if (relPosix.startsWith('interview/')) return '面试题'
  if (relPosix.startsWith('starters/')) return '模板'
  if (relPosix.startsWith('book/')) return '章节'
  return '全书'
}

function inferSectionAndMeta(relPosix, sidebarGroups) {
  const route = mdRelToRoute(relPosix)
  if (relPosix === 'README.md') {
    return { section: '首页总览', priority: '1.0', pageType: 'WebSite' }
  }
  if (relPosix === 'CHANGELOG.md' || relPosix === 'CONTRIBUTING.md') {
    return { section: '版本与协作', priority: '0.5', pageType: 'TechArticle' }
  }
  for (const grp of sidebarGroups) {
    if (grp.items.some((it) => it.link === route)) {
      const isLeaf =
        relPosix.startsWith('book/') ||
        relPosix.startsWith('interview/') ||
        relPosix.startsWith('starters/') ||
        relPosix.startsWith('snippets/')
      const priority =
        relPosix.startsWith('starters/') || relPosix.startsWith('snippets/')
          ? '0.9'
          : isLeaf && !relPosix.endsWith('README.md')
            ? '0.9'
            : '0.8'
      const pageType =
        relPosix.endsWith('README.md') &&
        (relPosix.startsWith('book/') || relPosix.startsWith('diagrams/'))
          ? 'CollectionPage'
          : 'TechArticle'
      return { section: grp.text, priority, pageType }
    }
  }
  if (relPosix.startsWith('diagrams/')) {
    return { section: '高清图鉴画廊', priority: '0.8', pageType: 'CollectionPage' }
  }
  if (relPosix.startsWith('book/')) {
    return { section: '全书正文', priority: '0.9', pageType: 'TechArticle' }
  }
  return { section: '全书目录', priority: '0.8', pageType: 'TechArticle' }
}

/**
 * Build VitePress collapsible sidebar from `_sidebar.md` while expanding ALL 14 diagram sets
 * and ALL 21 snippet source pages so every page in the site has proper sidebar highlighting & pager.
 */
function buildSidebarTree(diagramGroups, snippetCatalogList) {
  const raw = fs.readFileSync(path.join(ROOT_DIR, '_sidebar.md'), 'utf8')
  const groups = []
  let current = null

  for (const line of raw.split(/\r?\n/)) {
    if (!line.trim()) continue
    const linkM = line.match(/^(\s*)\*\s+\[([^\]]+)\]\(([^)]+)\)\s*$/)
    if (linkM) {
      const [, indent, label, target] = linkM
      const link = target.startsWith('http') ? target : mdRelToRoute(target)
      // Skip root home link inside doc sidebar (brand logo returns home)
      if (indent.length === 0 && link === '/') continue
      if (indent.length === 0) {
        groups.push({
          text: label.trim(),
          link,
          items: [],
        })
        current = null
      } else {
        if (!current) {
          current = { text: '目录', collapsed: true, items: [] }
          groups.push(current)
        }
        current.items.push({ text: label.trim(), link })
      }
      continue
    }
    const groupM = line.match(/^\*\s+(.+?)\s*$/)
    if (groupM) {
      current = {
        text: groupM[1].trim(),
        collapsed: true,
        items: [],
      }
      groups.push(current)
    }
  }

  // Upgrade "高清图鉴画廊" group to include ALL 14 diagram galleries
  const totalPlates = diagramGroups.reduce(
    (sum, g) => sum + g.items.reduce((s, it) => s + it.count, 0),
    0,
  )
  const totalSets = diagramGroups.reduce((sum, g) => sum + g.items.length, 0)
  const allDiagramItems = [
    { text: `全套图鉴画廊墙（${totalSets} 套）`, link: '/diagrams/' },
    ...diagramGroups.flatMap((g) =>
      g.items.map((it) => ({
        text: `${it.title}（${it.count} 张）`,
        link: it.route,
      })),
    ),
  ]

  const diagramGrpIdx = groups.findIndex((g) => g.text.includes('高清图鉴画廊'))
  if (diagramGrpIdx >= 0) {
    groups[diagramGrpIdx] = {
      text: `高清图鉴画廊（${totalSets} 套 · ${totalPlates} 张）`,
      collapsed: true,
      items: allDiagramItems,
    }
  }

  // Add dedicated collapsible group for all 21 in-site snippet source pages right after 第五卷
  const snippetItems = [
    { text: `全部 ${snippetCatalogList.length} 段防坑代码总表`, link: '/snippets/' },
    ...snippetCatalogList.map((s) => ({
      text: s.stem.replace(/_/g, '_<wbr>'),
      link: snippetStemToRoute(s.stem),
    })),
  ]
  const vol5Idx = groups.findIndex((g) => g.text.includes('第五卷'))
  const snippetGroup = {
    text: `生产防坑源码库（${snippetCatalogList.length} 段）`,
    collapsed: true,
    items: snippetItems,
  }
  if (vol5Idx >= 0) {
    groups.splice(vol5Idx + 1, 0, snippetGroup)
  } else {
    groups.push(snippetGroup)
  }

  return groups
}

function buildFourLayerModules(snippetStems) {
  return [
    {
      id: 'layer-1',
      code: 'L1',
      name: '输入与知识层',
      subtitle: '决定模型每轮看到什么证据、账单贵不贵、数据会不会越权串库',
      volumeRoute: '/book/01-input-and-knowledge/',
      modules: [
        {
          id: 'context',
          num: '01',
          name: 'Context & KV Cache',
          zhName: '上下文工程与缓存机制',
          status: '已完稿',
          pain: 'system 开头混入秒级时间或滑动窗口左移，前缀缓存命中率从 99% 掉到 9%，TTFT 慢 11 倍。',
          chapterRoute: '/book/01-input-and-knowledge/01-context-and-kv-cache/',
          chapterLabel: '精读第 01 章',
          diagramRoute: '/diagrams/context-kv-cache/',
          diagramLabel: 'KV Cache 8 张图鉴',
          codeRoute: snippetStems.has('context_hysteresis_compact')
            ? '/snippets/context_hysteresis_compact/'
            : '/snippets/',
          codeLabel: '双水位折叠源码',
          extraCodeRoute: snippetStems.has('prompt_cache_budget')
            ? '/snippets/prompt_cache_budget/'
            : null,
          extraCodeLabel: '4 断点预算控制',
        },
        {
          id: 'rag',
          num: '02',
          name: 'Enterprise RAG',
          zhName: '企业级 RAG 与防错治理',
          status: '已完稿',
          pain: '纯向量漏搜精准编号、召回近 100% 仍答错、仅靠提示词防跨租户越权被注入一击即穿。',
          chapterRoute: '/book/01-input-and-knowledge/02-enterprise-rag-and-grounding/',
          chapterLabel: '精读第 02 章',
          diagramRoute: '/diagrams/rag-high-recall-pitfalls/',
          diagramLabel: 'RAG 消融 6 张图鉴',
          codeRoute: '/starters/01-rag-hybrid-acl/',
          codeLabel: '模板 01 · SQL 权限隔离',
          extraCodeRoute: snippetStems.has('rag_citation_verifier')
            ? '/snippets/rag_citation_verifier/'
            : null,
          extraCodeLabel: '句级引用核验',
        },
        {
          id: 'memory',
          num: '03',
          name: 'Memory 4 Layers',
          zhName: '长期记忆 4 层与防投毒',
          status: '已完稿',
          pain: '离线巩固覆写新版或复活已删记忆，外部网页借离线巩固两步提权把恶意指令写进顶层记忆。',
          chapterRoute: '/book/01-input-and-knowledge/03-memory-4-layers-and-poisoning-defense/',
          chapterLabel: '精读第 03 章',
          diagramRoute: '/diagrams/memory-4-layers/',
          diagramLabel: '长期记忆 8 张图鉴',
          codeRoute: snippetStems.has('memory_consolidation_cas')
            ? '/snippets/memory_consolidation_cas/'
            : '/snippets/',
          codeLabel: '三条件 CAS 巩固',
          extraCodeRoute: snippetStems.has('memory_poisoning_acl_guard')
            ? '/snippets/memory_poisoning_acl_guard/'
            : null,
          extraCodeLabel: '防投毒与作用域隔离',
        },
      ],
    },
    {
      id: 'layer-2',
      code: 'L2',
      name: '编排、协作与模型层',
      subtitle: '决定 Agent 是稳定交差的数字员工，还是失控烧钱的死循环脚本',
      volumeRoute: '/book/02-orchestration-and-model/',
      modules: [
        {
          id: 'orchestration',
          num: '04',
          name: 'Orchestration',
          zhName: '运行全流程与 8 种编排模式',
          status: '已完稿',
          pain: '把能写死流程的业务硬塞进全自主循环，或并发子任务击穿父预算、慢分支拖死整单。',
          chapterRoute: '/book/02-orchestration-and-model/04-agent-lifecycle-and-orchestration-patterns/',
          chapterLabel: '精读第 04 章',
          diagramRoute: '/diagrams/agent-8-patterns/',
          diagramLabel: '8 种模式 9 张图鉴',
          codeRoute: snippetStems.has('agent_loop_circuit_breaker')
            ? '/snippets/agent_loop_circuit_breaker/'
            : '/snippets/',
          codeLabel: '四维循环硬熔断',
          extraCodeRoute: snippetStems.has('orchestration_router_fanout_guard')
            ? '/snippets/orchestration_router_fanout_guard/'
            : null,
          extraCodeLabel: '路由并发回滚护栏',
        },
        {
          id: 'multi-agent',
          num: '05',
          name: 'Multi-Agent',
          zhName: '多智能体协作与拆分红线',
          status: '已完稿',
          pain: '无脑拆多 Agent 带来 4 倍 Token 与上下文失真；子 Agent 反向回呼成环、并发写库互相覆盖。',
          chapterRoute: '/book/02-orchestration-and-model/05-multi-agent-collaboration-and-boundaries/',
          chapterLabel: '精读第 05 章',
          diagramRoute: '/diagrams/interview-4-tradeoffs/',
          diagramLabel: '4 组架构选型图鉴',
          codeRoute: snippetStems.has('multi_agent_delegation_guard')
            ? '/snippets/multi_agent_delegation_guard/'
            : '/snippets/',
          codeLabel: '委派防环与权限收窄',
          extraCodeRoute: snippetStems.has('multi_agent_write_arbiter')
            ? '/snippets/multi_agent_write_arbiter/'
            : null,
          extraCodeLabel: '单点写库仲裁器',
        },
        {
          id: 'model-router',
          num: '06',
          name: 'Model Router',
          zhName: '模型路由、结构化输出与容灾',
          status: '已完稿',
          pain: '主模型限流或首包超时无容灾；首包发出后贸然切备脏拼半截回答；Strict Schema 漏校验放行脏字段。',
          chapterRoute: '/book/02-orchestration-and-model/06-model-router-structured-output-and-failover/',
          chapterLabel: '精读第 06 章',
          diagramRoute: '/diagrams/system-design-12-modules/',
          diagramLabel: '12 模块设计图鉴',
          codeRoute: snippetStems.has('model_router_failover_guard')
            ? '/snippets/model_router_failover_guard/'
            : '/snippets/',
          codeLabel: '三态熔断与首包切备',
          extraCodeRoute: snippetStems.has('structured_output_schema_guard')
            ? '/snippets/structured_output_schema_guard/'
            : null,
          extraCodeLabel: '结构化输出自修正',
        },
      ],
    },
    {
      id: 'layer-3',
      code: 'L3',
      name: '交互、协议与执行安全层',
      subtitle: '兜住所有接触真实生产库、外部工具、流式连接与高危写操作的安全闸门',
      volumeRoute: '/book/03-interaction-and-safety/',
      modules: [
        {
          id: 'streaming-hitl',
          num: '07',
          name: 'Streaming & HITL',
          zhName: '流式断连止损与人工审批',
          status: '已完稿',
          pain: '前端关页后上游仍在空跑扣费；max_tokens 截断被尾包清零；挂起审批期间库存漂移仍按旧数据扣单。',
          chapterRoute: '/book/03-interaction-and-safety/07-streaming-disconnect-and-hitl/',
          chapterLabel: '精读第 07 章',
          diagramRoute: '/diagrams/sse-disconnect-prs/',
          diagramLabel: 'SSE 断连 PR 6 图',
          codeRoute: '/starters/02-agent-hitl-idempotent/',
          codeLabel: '模板 02 · HITL 幂等',
          extraCodeRoute: snippetStems.has('sse_cancel_and_truncation')
            ? '/snippets/sse_cancel_and_truncation/'
            : null,
          extraCodeLabel: 'SSE 断连止损源码',
        },
        {
          id: 'tools-mcp',
          num: '08',
          name: 'Tools, MCP & Skills',
          zhName: '工具目录、Skills 与三协议线',
          status: '已完稿',
          pain: '几十个工具全塞上下文炸账单且描述遭 Tool Poisoning 投毒；MCP 取消漏关会话或 Bearer 跨服重放。',
          chapterRoute: '/book/03-interaction-and-safety/08-tools-mcp-skills-and-protocols/',
          chapterLabel: '精读第 08 章',
          diagramRoute: '/diagrams/agent-lifecycle/',
          diagramLabel: '运行全流程 8 图',
          codeRoute: snippetStems.has('tool_catalog_acl_and_skills_guard')
            ? '/snippets/tool_catalog_acl_and_skills_guard/'
            : '/snippets/',
          codeLabel: '工具目录与 Skills 守卫',
          extraCodeRoute: snippetStems.has('mcp_a2a_agui_protocol_guard')
            ? '/snippets/mcp_a2a_agui_protocol_guard/'
            : null,
          extraCodeLabel: 'MCP / A2A / AG-UI 守卫',
        },
        {
          id: 'security-sandbox',
          num: '09',
          name: 'Security & Sandbox',
          zhName: '纵深防御、NL2SQL 与代码沙箱',
          status: '已完稿',
          pain: '正则判 SELECT 被 CTE/条件注释绕过删库；流式脱敏跨分片切裂手机号；沙箱直接暴露云元数据 SSRF。',
          chapterRoute: '/book/03-interaction-and-safety/09-security-nl2sql-and-sandbox/',
          chapterLabel: '精读第 09 章',
          diagramRoute: '/diagrams/production-6-pitfalls/',
          diagramLabel: '6 大生产事故流程图',
          codeRoute: snippetStems.has('security_defense_and_nl2sql_guard')
            ? '/snippets/security_defense_and_nl2sql_guard/'
            : '/snippets/',
          codeLabel: '纵深防御与 NL2SQL',
          extraCodeRoute: snippetStems.has('code_sandbox_boundary_guard')
            ? '/snippets/code_sandbox_boundary_guard/'
            : null,
          extraCodeLabel: '代码沙箱边界守卫',
        },
      ],
    },
    {
      id: 'layer-4',
      code: 'L4',
      name: '运行、治理与离线评测层',
      subtitle: '让长任务崩溃不重扣、账单 1 分钟追因、改 Prompt 发版前有回归防退化',
      volumeRoute: '/book/04-runtime-and-evals/',
      modules: [
        {
          id: 'harness',
          num: '10',
          name: 'Harness Engineering',
          zhName: 'Harness 4 层与长任务断点恢复',
          status: '已完稿',
          pain: '进程崩在退款工具半空中重启重复扣款；旧 Worker 失联复活覆写新进度；模型没跑测试口头假完成。',
          chapterRoute: '/book/04-runtime-and-evals/10-harness-engineering-and-checkpoint-recovery/',
          chapterLabel: '精读第 10 章',
          diagramRoute: '/diagrams/harness-4-layers/',
          diagramLabel: 'Harness 4 层 7 图',
          codeRoute: snippetStems.has('harness_durable_checkpoint_guard')
            ? '/snippets/harness_durable_checkpoint_guard/'
            : '/snippets/',
          codeLabel: '持久化检查点与围栏',
          extraCodeRoute: snippetStems.has('execution_verification_loop_guard')
            ? '/snippets/execution_verification_loop_guard/'
            : null,
          extraCodeLabel: '真实执行校验闭环',
        },
        {
          id: 'observability',
          num: '11',
          name: 'Observability',
          zhName: '可观测追踪与 Token 成本治理',
          status: '卷览 + 图鉴',
          pain: '只打黑盒日志无法复现第 7 步为什么乱调工具；账单暴涨找不到是哪类租户还是前缀缓存击穿。',
          chapterRoute: '/book/04-runtime-and-evals/',
          chapterLabel: '查看第四卷导览',
          diagramRoute: '/diagrams/system-design-12-modules/',
          diagramLabel: '模块 13 观测成本图',
          codeRoute: '/book/05-troubleshooting-and-reading/',
          codeLabel: '上线底线与排障清单',
          extraCodeRoute: null,
          extraCodeLabel: null,
        },
        {
          id: 'evals',
          num: '12',
          name: 'Eval Harness',
          zhName: '离线评测与发版防退化',
          status: '图鉴 + 实跑评测',
          pain: '改两句 Prompt 手测 3 条就发版，把老场景改崩；评测只看模型嘴上答得像，不核数据库真态与方差。',
          chapterRoute: '/book/04-runtime-and-evals/',
          chapterLabel: '查看第四卷导览',
          diagramRoute: '/diagrams/eval-harness/',
          diagramLabel: 'Eval 离线评测 8 图',
          codeRoute: '/starters/01-rag-hybrid-acl/',
          codeLabel: '10 题分组离线评测脚本',
          extraCodeRoute: null,
          extraCodeLabel: null,
        },
      ],
    },
  ]
}

function escapeXml(s) {
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;')
}

function buildSitemapXml(pages, baseUrl, origin, basePath) {
  const lines = [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
  ]
  for (const page of pages) {
    const loc = page.isHome ? baseUrl : `${origin}${hrefForRoute(page.route, basePath)}`
    lines.push(
      '  <url>',
      `    <loc>${escapeXml(loc)}</loc>`,
      `    <lastmod>${escapeXml(page.lastmod)}</lastmod>`,
      `    <priority>${escapeXml(page.priority)}</priority>`,
      '  </url>',
    )
  }
  lines.push('</urlset>')
  return lines.join('\n') + '\n'
}

function copyDirImages(subDir) {
  const srcRoot = path.join(ROOT_DIR, subDir)
  if (!fs.existsSync(srcRoot)) return
  const files = walkFiles(srcRoot, (p) => IMAGE_EXTS.has(path.extname(p).toLowerCase()))
  for (const src of files) {
    const rel = path.relative(ROOT_DIR, src)
    const dst = path.join(GEN_PUBLIC, rel)
    fs.mkdirSync(path.dirname(dst), { recursive: true })
    fs.copyFileSync(src, dst)
  }
}

function writeFileUtf8(absPath, content) {
  fs.mkdirSync(path.dirname(absPath), { recursive: true })
  fs.writeFileSync(absPath, content, { encoding: 'utf8' })
}

function yamlEscape(s) {
  return JSON.stringify(String(s ?? ''))
}

function buildFrontmatter(obj) {
  const lines = ['---']
  for (const [k, v] of Object.entries(obj)) {
    if (v === undefined) continue
    if (typeof v === 'boolean' || typeof v === 'number') {
      lines.push(`${k}: ${v}`)
    } else if (typeof v === 'string') {
      lines.push(`${k}: ${yamlEscape(v)}`)
    } else {
      lines.push(`${k}: ${JSON.stringify(v)}`)
    }
  }
  lines.push('---', '')
  return lines.join('\n')
}

export function prepareContent(options = {}) {
  const rawBaseUrl = options.baseUrl || process.env.ATLAS_BASE_URL || DEFAULT_BASE_URL
  const includeCname =
    options.includeCname !== undefined
      ? Boolean(options.includeCname)
      : process.env.ATLAS_NO_CNAME !== '1'
  const { baseUrl, origin, basePath, viteBase } = normalizeBaseUrl(rawBaseUrl)

  // Clean .generated completely so deleted pages never linger
  fs.rmSync(GEN_DIR, { recursive: true, force: true })
  fs.mkdirSync(GEN_PUBLIC, { recursive: true })

  const gitDates = collectGitLastmods()
  const mdFiles = discoverContentMarkdown()
  const snippetFiles = fs
    .readdirSync(path.join(ROOT_DIR, 'snippets'))
    .filter((f) => f.endsWith('.py'))
    .sort()
  const snippetStems = new Set(snippetFiles.map((f) => path.basename(f, '.py')))
  const snippetsCatalogMap = parseSnippetsCatalog()
  const snippetToChapters = mapSnippetsToChapters(mdFiles)
  const diagramGroups = parseDiagramWallCatalog(gitDates)

  // Build ordered snippet catalog list (preserving snippets/README.md table order, plus any unlisted .py)
  const snippetCatalogList = []
  const seenStems = new Set()
  for (const [stem, info] of snippetsCatalogMap.entries()) {
    if (snippetStems.has(stem)) {
      snippetCatalogList.push(info)
      seenStems.add(stem)
    }
  }
  for (const f of snippetFiles) {
    const stem = path.basename(f, '.py')
    if (!seenStems.has(stem)) {
      snippetCatalogList.push({
        fileName: f,
        stem,
        problem: '生产级零依赖 Python Agent 防坑封装。',
        upstreamMarkdown: '',
        prs: [],
        runCmd: `python snippets/${f}`,
      })
    }
  }

  const sidebarGroups = buildSidebarTree(diagramGroups, snippetCatalogList)
  const pages = []
  const searchSections = []

  // Live repo stats (computed directly from repo files — zero stale hardcoded numbers)
  const chapterFiles = mdFiles.filter((p) => {
    const rel = path.relative(ROOT_DIR, p).replace(/\\/g, '/')
    return /^book\/\d{2}-[^/]+\/\d{2}-.+\.md$/.test(rel)
  })
  const chapterAssets = walkFiles(path.join(ROOT_DIR, 'book'), (p) =>
    p.replace(/\\/g, '/').includes('/assets/') && p.endsWith('.png'),
  )
  const totalDiagramSets = diagramGroups.reduce((sum, g) => sum + g.items.length, 0)
  const totalDiagramPlates = diagramGroups.reduce(
    (sum, g) => sum + g.items.reduce((s, it) => s + it.count, 0),
    0,
  )
  const starterDirs = fs
    .readdirSync(path.join(ROOT_DIR, 'starters'), { withFileTypes: true })
    .filter((d) => d.isDirectory() && fs.existsSync(path.join(ROOT_DIR, 'starters', d.name, 'README.md')))
  const interviewText = fs.readFileSync(path.join(ROOT_DIR, 'interview', 'top-20-questions.md'), 'utf8')
  const interviewQCount = (interviewText.match(/^###\s+\d+\./gm) || []).length

  const stats = {
    chapterCount: chapterFiles.length,
    volumeCount: 6,
    diagramSetCount: totalDiagramSets,
    diagramPlateCount: totalDiagramPlates,
    chapterIllustrationCount: chapterAssets.length,
    snippetCount: snippetFiles.length,
    starterCount: starterDirs.length,
    interviewQuestionCount: interviewQCount,
  }

  // 1. Stage all 41 repo Markdown files into site/.generated/<route>/index.md
  for (const absPath of mdFiles) {
    const relPosix = path.relative(ROOT_DIR, absPath).replace(/\\/g, '/')
    const rawMd = fs.readFileSync(absPath, 'utf8')
    const route = mdRelToRoute(relPosix)
    const isHome = relPosix === 'README.md'
    const isDiagramIndex = relPosix === 'diagrams/README.md'
    const title = extractTitle(rawMd, path.basename(absPath, '.md'))
    const description = extractCleanDescription(rawMd, title, relPosix)
    const { section, priority, pageType } = inferSectionAndMeta(relPosix, sidebarGroups)
    const category = classifyCategory(relPosix)
    const lastmod = fileLastmod(absPath, relPosix, gitDates)
    const { wordCount, readMinutes } = estimateReadingMetrics(rawMd)

    // Save raw original Markdown for "一键复制本页 Markdown（喂给 AI）"
    const rawMdFileName =
      route === '/'
        ? 'index.md'
        : `${route.replace(/^\/|\/$/g, '').replace(/\//g, '__')}.md`
    writeFileUtf8(path.join(GEN_PUBLIC, 'raw-md', rawMdFileName), rawMd)

    const pageMeta = {
      relPosix,
      route,
      title,
      description,
      section,
      category,
      lastmod,
      priority,
      pageType,
      isHome,
      wordCount,
      readMinutes,
      rawMdPath: `/raw-md/${rawMdFileName}`,
      githubUrl: `${REPO_BLOB_BASE}${relPosix}`,
      editUrl: `${REPO_URL}/edit/main/${relPosix}`,
    }

    let stagedMd = ''
    if (isHome) {
      const fm = buildFrontmatter({
        layout: 'page',
        pageClass: 'atlas-home-page',
        title: `${SITE_NAME}（${SITE_CODE}）· ${AUTHOR_NAME} · 实战架构、生产排障与面试`,
        titleTemplate: false,
        description,
        sidebar: false,
        aside: false,
        atlasRoute: '/',
        atlasRelPath: relPosix,
        atlasSection: section,
        atlasCategory: category,
        atlasLastmod: lastmod,
        atlasPageType: pageType,
      })
      stagedMd = `${fm}<AtlasHome />\n`
    } else if (isDiagramIndex) {
      const { relatedLinks } = extractTopRelatedLinks(rawMd, relPosix, baseUrl, snippetStems)
      const fm = buildFrontmatter({
        title,
        description,
        aside: false,
        atlasRoute: route,
        atlasRelPath: relPosix,
        atlasSection: section,
        atlasCategory: category,
        atlasLastmod: lastmod,
        atlasPageType: pageType,
        atlasWordCount: wordCount,
        atlasReadMinutes: readMinutes,
        atlasRawMdPath: pageMeta.rawMdPath,
        atlasGithubUrl: pageMeta.githubUrl,
        atlasEditUrl: pageMeta.editUrl,
        atlasRelatedLinks: relatedLinks,
      })
      stagedMd = `${fm}# ${title}\n\n<AtlasDocMeta />\n\n<AtlasDiagramWall />\n`
    } else {
      const { mdBody, relatedLinks } = extractTopRelatedLinks(rawMd, relPosix, baseUrl, snippetStems)
      const transformedBody = transformMarkdownBody(mdBody, relPosix, baseUrl, snippetStems, {
        isHome: false,
      })
      const fm = buildFrontmatter({
        title,
        description,
        atlasRoute: route,
        atlasRelPath: relPosix,
        atlasSection: section,
        atlasCategory: category,
        atlasLastmod: lastmod,
        atlasPageType: pageType,
        atlasWordCount: wordCount,
        atlasReadMinutes: readMinutes,
        atlasRawMdPath: pageMeta.rawMdPath,
        atlasGithubUrl: pageMeta.githubUrl,
        atlasEditUrl: pageMeta.editUrl,
        atlasRelatedLinks: relatedLinks,
      })
      stagedMd = `${fm}${transformedBody}\n`
    }

    const outMdPath = isHome
      ? path.join(GEN_DIR, 'index.md')
      : path.join(GEN_DIR, route.replace(/^\/|\/$/g, ''), 'index.md')
    writeFileUtf8(outMdPath, stagedMd)

    pages.push(pageMeta)
    if (isHome) {
      const homeBase = hrefForRoute('/', basePath)
      searchSections.push(
        {
          id: '/#top',
          route: '/',
          url: homeBase,
          pageTitle: pageMeta.title,
          heading: `${SITE_NAME}（首页总览）`,
          section: pageMeta.section,
          category: '全书',
          content: `${pageMeta.description} 四层 12 模块生产架构 ${stats.chapterCount} 章深挖 ${stats.diagramSetCount} 套 ${stats.diagramPlateCount} 张图鉴 ${stats.snippetCount} 段防坑源码`,
        },
        {
          id: '/#sec-roles',
          route: '/',
          url: `${homeBase}#sec-roles`,
          pageTitle: pageMeta.title,
          heading: '按目标选一条速通路线（校招 / 后端转 AI / 上线排雷）',
          section: pageMeta.section,
          category: '全书',
          content: '校招 实习 跳槽突击 后端转 AI 应用工程落地 上线前排雷 二面防问穿 速通路线 简历红黑改写 高频面试 20 题',
        },
        {
          id: '/#sec-arch-map',
          route: '/',
          url: `${homeBase}#sec-arch-map`,
          pageTitle: pageMeta.title,
          heading: '四层 12 模块交互架构地图',
          section: pageMeta.section,
          category: '全书',
          content: '输入与知识层 Context KV Cache RAG Memory 编排与模型层 Orchestration Multi-Agent Model Router 交互与安全层 Streaming HITL Tools MCP Skills Security NL2SQL 沙箱 运行与评测层 Harness Observability Evals',
        },
        {
          id: '/#sec-quickstart',
          route: '/',
          url: `${homeBase}#sec-quickstart`,
          pageTitle: pageMeta.title,
          heading: '3 分钟本机零依赖跑通',
          section: pageMeta.section,
          category: '全书',
          content: 'Python 3.10+ 零重依赖 免 Key 离线演示 混合检索 SQL 权限硬隔离 人工审批暂停 8 线程并发幂等 阿里云百炼 LLM_API_KEY',
        },
      )
    } else {
      searchSections.push(...extractSectionsForSearch(rawMd, pageMeta, basePath))
    }
  }

  // 2. Auto-generate all 21 in-site Shiki source reading pages under /snippets/<stem>/
  for (const item of snippetCatalogList) {
    const absPy = path.join(ROOT_DIR, 'snippets', item.fileName)
    const relPosix = `snippets/${item.fileName}`
    const route = snippetStemToRoute(item.stem)
    const pyCode = fs.readFileSync(absPy, 'utf8')
    const docstring = extractPythonDocstring(pyCode)
    const firstDocLine = docstring.split(/\r?\n/)[0]?.trim() || item.problem
    const title = `${item.fileName} · 生产防坑源码`
    const description = trimDescription(
      `${item.fileName}：${cleanInlineMarkdown(item.problem || firstDocLine)}（零依赖 Python 3.10+，支持单文件运行自检）。`,
    )
    const lastmod = fileLastmod(absPy, relPosix, gitDates)
    const lineCount = pyCode.split(/\r?\n/).length
    const linkedChapters = snippetToChapters.get(item.stem) || []

    const rawMdFileName = `snippets__${item.stem}.md`
    const aiMarkdown = [
      `# ${item.fileName}`,
      '',
      `> ${cleanInlineMarkdown(item.problem || firstDocLine)}`,
      '',
      `自检命令：\`${item.runCmd}\``,
      '',
      '```python',
      pyCode.trimEnd(),
      '```',
      '',
    ].join('\n')
    writeFileUtf8(path.join(GEN_PUBLIC, 'raw-md', rawMdFileName), aiMarkdown)

    const relatedLinks = [
      {
        kind: 'back',
        label: `返回全部 ${snippetFiles.length} 段防坑代码`,
        href: '/snippets/',
        external: false,
        isImage: false,
      },
      ...linkedChapters.map((ch) => ({
        kind: 'doc',
        label: `关联章节：${ch.title.replace(/^第\s*(\d+)\s*章[：:]\s*/, '第 $1 章 · ')}`,
        href: ch.route,
        external: false,
        isImage: false,
      })),
      {
        kind: 'snippet',
        label: 'GitHub 原始 .py 文件',
        href: `${REPO_BLOB_BASE}${relPosix}`,
        external: true,
        isImage: false,
      },
    ]

    const prLines =
      item.prs && item.prs.length
        ? `\n## 真实上游开源 PR 与实证参考\n\n<div class="atlas-pr-chips">\n${item.prs.map((p) => `<a class="atlas-pr-chip" href="${p.url}" target="_blank" rel="noopener">${p.label}</a>`).join('\n')}\n</div>\n`
        : ''

    // Choose a fence delimiter that cannot collide with backticks inside Python docstrings
    const fence = pyCode.includes('````') ? '`````' : '````'
    const bodyLines = [
      `# ${item.fileName}`,
      '',
      '<AtlasDocMeta />',
      '',
      `> [!IMPORTANT] 解决的线上事故`,
      `> ${item.problem || firstDocLine}`,
      '',
      '## 3 秒本机零依赖自检',
      '',
      '```bash',
      item.runCmd,
      '```',
      prLines.trimEnd(),
      '',
      `## 完整零依赖 Python 源码（共 ${lineCount} 行）`,
      '',
      `${fence}python:line-numbers`,
      pyCode.trimEnd(),
      `${fence}`,
      '',
    ].filter((l) => l !== undefined)

    const fm = buildFrontmatter({
      title,
      description,
      atlasRoute: route,
      atlasRelPath: relPosix,
      atlasSection: `生产防坑源码库（${snippetFiles.length} 段）`,
      atlasCategory: '源码',
      atlasLastmod: lastmod,
      atlasPageType: 'TechArticle',
      atlasWordCount: lineCount,
      atlasWordUnit: '行代码',
      atlasReadMinutes: Math.max(2, Math.round(lineCount / 90)),
      atlasRawMdPath: `/raw-md/${rawMdFileName}`,
      atlasGithubUrl: `${REPO_BLOB_BASE}${relPosix}`,
      atlasEditUrl: `${REPO_URL}/edit/main/${relPosix}`,
      atlasRelatedLinks: relatedLinks,
    })

    const stagedMd = `${fm}${bodyLines.join('\n')}\n`
    writeFileUtf8(path.join(GEN_DIR, 'snippets', item.stem, 'index.md'), stagedMd)

    const pageMeta = {
      relPosix,
      route,
      title,
      description,
      section: `生产防坑源码库（${snippetFiles.length} 段）`,
      category: '源码',
      lastmod,
      priority: '0.8',
      pageType: 'TechArticle',
      isHome: false,
      wordCount: lineCount,
      readMinutes: Math.max(2, Math.round(lineCount / 90)),
      rawMdPath: `/raw-md/${rawMdFileName}`,
      githubUrl: `${REPO_BLOB_BASE}${relPosix}`,
      editUrl: `${REPO_URL}/edit/main/${relPosix}`,
    }
    pages.push(pageMeta)

    // Index snippet metadata + docstring + key symbols (def/class names) for fast Chinese/symbol search
    const cleanDocLead = cleanInlineMarkdown(firstDocLine)
      .replace(/[（(][^）)]*(?:零第三方依赖|兼容\s*Python)[^）)]*[）)]/g, '')
      .replace(/[。．.\s]+$/, '')
      .trim()
    const shortLead = cleanDocLead.length > 40 ? `${cleanDocLead.slice(0, 40)}…` : cleanDocLead
    const symbolMatches = Array.from(pyCode.matchAll(/^(?:class|def|async def)\s+([A-Za-z_][A-Za-z0-9_]*)/gm))
      .map((m) => m[1])
      .slice(0, 40)
    searchSections.push({
      id: `${route}#top`,
      route,
      url: hrefForRoute(route, basePath),
      pageTitle: item.fileName,
      heading: shortLead ? `${item.fileName} — ${shortLead}` : item.fileName,
      section: '生产防坑源码库',
      category: '源码',
      content: `${item.fileName} ${cleanInlineMarkdown(item.problem)} ${cleanInlineMarkdown(docstring)} ${symbolMatches.join(' ')}`,
    })
  }

  // 3. Copy static images, brand assets, llms.txt, .nojekyll, and site/public verification files
  const rootAssetsDir = path.join(ROOT_DIR, 'assets')
  if (fs.existsSync(rootAssetsDir)) {
    for (const entry of fs.readdirSync(rootAssetsDir)) {
      const src = path.join(rootAssetsDir, entry)
      if (fs.statSync(src).isFile() && IMAGE_EXTS.has(path.extname(entry).toLowerCase())) {
        const dst = path.join(GEN_PUBLIC, 'assets', entry)
        fs.mkdirSync(path.dirname(dst), { recursive: true })
        fs.copyFileSync(src, dst)
      }
    }
  }
  copyDirImages('diagrams')
  copyDirImages('book')
  copyDirImages('starters')

  const llmsSrc = path.join(ROOT_DIR, 'llms.txt')
  if (fs.existsSync(llmsSrc)) {
    fs.copyFileSync(llmsSrc, path.join(GEN_PUBLIC, 'llms.txt'))
  }
  writeFileUtf8(path.join(GEN_PUBLIC, '.nojekyll'), '')

  // site/public/* verification files (verbatim, preserving zero-BOM bytes)
  const sitePublicDir = path.join(SITE_DIR, 'public')
  const isGithubIo = new URL(origin).hostname.toLowerCase().endsWith('.github.io')
  const copiedPublic = []
  if (fs.existsSync(sitePublicDir)) {
    for (const name of fs.readdirSync(sitePublicDir).sort()) {
      const src = path.join(sitePublicDir, name)
      if (!fs.statSync(src).isFile()) continue
      if (RESERVED_OUTPUT_FILES.has(name)) {
        throw new Error(`site/public/${name} 与站点保留输出文件冲突，禁止覆盖`)
      }
      if (name === 'CNAME' && (!includeCname || isGithubIo)) continue
      fs.copyFileSync(src, path.join(GEN_PUBLIC, name))
      copiedPublic.push(name)
    }
  }

  // 4. Write sitemap.xml, robots.txt, and search-index.json
  writeFileUtf8(
    path.join(GEN_PUBLIC, 'sitemap.xml'),
    buildSitemapXml(pages, baseUrl, origin, basePath),
  )
  writeFileUtf8(
    path.join(GEN_PUBLIC, 'robots.txt'),
    `User-agent: *\nAllow: /\n\nSitemap: ${baseUrl}sitemap.xml\n`,
  )

  const searchPayload = {
    version: 2,
    pages: pages.map((p) => ({
      title: p.title,
      section: p.section,
      category: p.category,
      url: hrefForRoute(p.route, basePath),
      description: p.description,
    })),
    sections: searchSections,
  }
  writeFileUtf8(path.join(GEN_PUBLIC, 'search-index.json'), JSON.stringify(searchPayload))

  // 5. Build breadcrumb lookup map & write atlas-data.json for VitePress config + Vue components
  const pagesByRoute = Object.fromEntries(pages.map((p) => [p.route, p]))
  const breadcrumbsByRoute = {}
  for (const p of pages) {
    if (p.isHome) {
      breadcrumbsByRoute[p.route] = []
      continue
    }
    const crumbs = [{ label: '首页', route: '/' }]
    const segs = p.route.replace(/^\/|\/$/g, '').split('/').filter(Boolean)
    let accum = ''
    for (let i = 0; i < segs.length - 1; i++) {
      accum = `${accum.replace(/\/+$/, '')}/${segs[i]}/`
      if (pagesByRoute[accum]) {
        const parent = pagesByRoute[accum]
        const shortTitle = parent.title.split('（')[0].split('：')[0].split(' · ')[0].trim()
        crumbs.push({ label: shortTitle || parent.title, route: accum })
      }
    }
    crumbs.push({ label: p.title, route: p.route })
    breadcrumbsByRoute[p.route] = crumbs
  }

  const atlasData = {
    baseUrl,
    origin,
    basePath,
    viteBase,
    includeCname,
    stats,
    sidebarGroups,
    diagramGroups,
    fourLayers: buildFourLayerModules(snippetStems),
    pagesByRoute,
    breadcrumbsByRoute,
    routes: pages.map((p) => p.route),
    copiedPublic,
  }
  writeFileUtf8(path.join(GEN_DIR, 'atlas-data.json'), JSON.stringify(atlasData, null, 2))

  return atlasData
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const lockDir = path.join(SITE_DIR, '.atlas-build.lock')
  if (process.env.ATLAS_BUILD_LOCK_HELD !== '1' && fs.existsSync(lockDir)) {
    throw new Error('检测到另一个站点构建进程正在占用 site/.generated/，已中止并发写入。')
  }
  const args = process.argv.slice(2)
  let baseUrl = process.env.ATLAS_BASE_URL || DEFAULT_BASE_URL
  let includeCname = process.env.ATLAS_NO_CNAME !== '1'
  for (let i = 0; i < args.length; i++) {
    if (args[i] === '--base-url' && args[i + 1]) {
      baseUrl = args[++i]
    } else if (args[i] === '--no-cname') {
      includeCname = false
    }
  }
  const data = prepareContent({ baseUrl, includeCname })
  console.log(
    `[prepare] staged ${data.routes.length} routes (${data.stats.chapterCount} chapters, ${data.stats.diagramSetCount} diagram sets / ${data.stats.diagramPlateCount} plates, ${data.stats.snippetCount} snippet pages) -> site/.generated/`,
  )
}
