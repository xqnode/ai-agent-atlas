#!/usr/bin/env node
/**
 * Full VitePress static site build script for ai-agent-atlas.
 *
 * Stages Markdown + 21 snippet source pages -> runs VitePress SSG build into a staging
 * directory -> verifies output safety marker -> atomically swaps into `--out` (default `_site`).
 *
 * Usage:
 *   node site/scripts/build.mjs --out _site --base-url https://atlas.codenice.cn/
 *   node site/scripts/build.mjs --out /tmp/sub --base-url https://xqnode.github.io/ai-agent-atlas/ --no-cname
 */

import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { DEFAULT_BASE_URL, normalizeBaseUrl, prepareContent } from './prepare-content.mjs'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const SITE_DIR = path.resolve(__dirname, '..')
const ROOT_DIR = path.resolve(SITE_DIR, '..')
const BUILD_MARKER_FILE = '.atlas-site-build'
const PROTECTED_SOURCE_DIRS = new Set([
  '.git',
  '.github',
  'assets',
  'book',
  'diagrams',
  'interview',
  'scripts',
  'site',
  'snippets',
  'starters',
  'templates',
  'tests',
])

function validateOutputDir(targetDir) {
  const resolvedTarget = path.resolve(targetDir)
  const resolvedRoot = path.resolve(ROOT_DIR)

  if (resolvedTarget === resolvedRoot) {
    throw new Error(`禁止将仓库根目录作为输出目录：${resolvedTarget}`)
  }
  // Refuse any ancestor of repo root
  let cur = path.dirname(resolvedRoot)
  while (true) {
    if (resolvedTarget === cur) {
      throw new Error(`禁止将仓库祖先目录作为输出目录：${resolvedTarget}`)
    }
    const parent = path.dirname(cur)
    if (parent === cur) break
    cur = parent
  }
  if (path.dirname(resolvedTarget) === resolvedTarget) {
    throw new Error(`禁止将文件系统根目录作为输出目录：${resolvedTarget}`)
  }

  const rel = path.relative(resolvedRoot, resolvedTarget)
  if (rel && !rel.startsWith('..') && !path.isAbsolute(rel)) {
    const first = rel.split(path.sep)[0]
    if (PROTECTED_SOURCE_DIRS.has(first)) {
      throw new Error(`禁止将源码目录作为静态构建输出目录：${resolvedTarget}`)
    }
  }

  if (fs.existsSync(resolvedTarget)) {
    const stat = fs.statSync(resolvedTarget)
    if (!stat.isDirectory()) {
      throw new Error(`输出路径已存在且不是目录：${resolvedTarget}`)
    }
    const entries = fs.readdirSync(resolvedTarget)
    if (entries.length > 0 && !fs.existsSync(path.join(resolvedTarget, BUILD_MARKER_FILE))) {
      throw new Error(
        `输出目录非空且缺少构建标记文件 ${BUILD_MARKER_FILE}，为防误删已中止：${resolvedTarget}`,
      )
    }
  }
  return resolvedTarget
}

function parseArgs(argv) {
  let outArg = path.join(ROOT_DIR, '_site')
  let baseUrl = process.env.ATLAS_SITE_URL || process.env.ATLAS_BASE_URL || DEFAULT_BASE_URL
  let includeCname = true
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i]
    if (a === '--out' && argv[i + 1]) {
      outArg = argv[++i]
    } else if (a.startsWith('--out=')) {
      outArg = a.slice('--out='.length)
    } else if (a === '--base-url' && argv[i + 1]) {
      baseUrl = argv[++i]
    } else if (a.startsWith('--base-url=')) {
      baseUrl = a.slice('--base-url='.length)
    } else if (a === '--no-cname') {
      includeCname = false
    } else if (a === '--help' || a === '-h') {
      console.log('Usage: node site/scripts/build.mjs [--out DIR] [--base-url URL] [--no-cname]')
      process.exit(0)
    }
  }
  const outDir = path.isAbsolute(outArg) ? outArg : path.resolve(ROOT_DIR, outArg)
  return { outDir, baseUrl, includeCname }
}

const LOCK_DIR = path.join(SITE_DIR, '.atlas-build.lock')
const LOCK_META = path.join(LOCK_DIR, 'owner.json')
const STALE_GRACE_MS = 10_000

function isProcessAlive(pid) {
  if (!Number.isInteger(pid) || pid <= 0) return false
  try {
    process.kill(pid, 0)
    return true
  } catch (err) {
    return err?.code === 'EPERM'
  }
}

function acquireBuildLock() {
  const token = `${process.pid}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      // Atomic directory creation eliminates empty-file race between create & write
      fs.mkdirSync(LOCK_DIR)
      fs.writeFileSync(LOCK_META, JSON.stringify({ pid: process.pid, token, ts: Date.now() }), 'utf8')
      return () => {
        try {
          const cur = JSON.parse(fs.readFileSync(LOCK_META, 'utf8'))
          if (cur.token === token) {
            fs.rmSync(LOCK_DIR, { recursive: true, force: true })
          }
        } catch {}
      }
    } catch (err) {
      if (err?.code !== 'EEXIST') throw err
      let holder = null
      try {
        holder = JSON.parse(fs.readFileSync(LOCK_META, 'utf8'))
      } catch {}
      let dirAgeMs = 0
      try {
        dirAgeMs = Date.now() - fs.statSync(LOCK_DIR).mtimeMs
      } catch {}
      // Only reclaim if owner metadata exists with a dead PID, OR empty lock dir exceeded grace window
      const canReclaim =
        (holder && !isProcessAlive(Number(holder.pid))) ||
        (!holder && dirAgeMs > STALE_GRACE_MS)
      if (canReclaim) {
        try {
          fs.rmSync(LOCK_DIR, { recursive: true, force: true })
          continue
        } catch {}
      }
      throw new Error(
        `检测到另一个站点构建进程（PID ${holder?.pid || 'initializing'}）正在占用 site/.generated/，已中止并发构建。`,
      )
    }
  }
  throw new Error('无法获取构建互斥锁 site/.atlas-build.lock')
}

function main() {
  const { outDir, baseUrl, includeCname } = parseArgs(process.argv.slice(2))
  const { baseUrl: normBaseUrl } = normalizeBaseUrl(baseUrl)
  const targetDir = validateOutputDir(outDir)

  const releaseLock = acquireBuildLock()
  fs.mkdirSync(path.dirname(targetDir), { recursive: true })
  const stageDir = path.join(path.dirname(targetDir), `.${path.basename(targetDir)}.staging-${process.pid}`)
  const backupDir = path.join(path.dirname(targetDir), `.${path.basename(targetDir)}.backup-${process.pid}`)
  fs.rmSync(stageDir, { recursive: true, force: true })
  fs.rmSync(backupDir, { recursive: true, force: true })

  let movedOldToBackup = false
  let movedStageToTarget = false

  try {
    process.env.ATLAS_BUILD_LOCK_HELD = '1'
    const data = prepareContent({ baseUrl: normBaseUrl, includeCname })
    console.log(
      `[atlas] 已同步 ${data.routes.length} 个页面（${data.stats.chapterCount} 章深挖 · ${data.stats.diagramSetCount} 套 ${data.stats.diagramPlateCount} 张图鉴 · ${data.stats.snippetCount} 段源码页）`,
    )

    const vitepressBin = path.join(SITE_DIR, 'node_modules', 'vitepress', 'bin', 'vitepress.js')
    if (!fs.existsSync(vitepressBin)) {
      throw new Error('缺少 site/node_modules/vitepress，请先执行 npm --prefix site install')
    }
    execFileSync(process.execPath, [vitepressBin, 'build'], {
      cwd: SITE_DIR,
      stdio: 'inherit',
      env: {
        ...process.env,
        ATLAS_BASE_URL: normBaseUrl,
        ATLAS_OUT_DIR: stageDir,
        ATLAS_NO_CNAME: includeCname ? '0' : '1',
      },
    })

    fs.writeFileSync(path.join(stageDir, BUILD_MARKER_FILE), 'ai-agent-atlas vitepress build output\n', 'utf8')

    // Re-validate target immediately before swapping to guard against TOCTOU directory creation
    validateOutputDir(targetDir)

    if (fs.existsSync(targetDir)) {
      fs.renameSync(targetDir, backupDir)
      movedOldToBackup = true
    }
    fs.renameSync(stageDir, targetDir)
    movedStageToTarget = true

    if (movedOldToBackup) {
      fs.rmSync(backupDir, { recursive: true, force: true })
    }

    console.log(`[atlas] VitePress 构建完成：${data.routes.length} 个页面 -> ${targetDir} (${normBaseUrl})`)
  } catch (err) {
    if (movedOldToBackup && !movedStageToTarget && fs.existsSync(backupDir) && !fs.existsSync(targetDir)) {
      try {
        fs.renameSync(backupDir, targetDir)
      } catch {}
    }
    fs.rmSync(stageDir, { recursive: true, force: true })
    throw err
  } finally {
    releaseLock()
  }
}

main()
