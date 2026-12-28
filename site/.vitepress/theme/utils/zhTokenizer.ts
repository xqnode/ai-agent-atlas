/**
 * Shared Chinese + English tokenizer for MiniSearch (works identically in Node build & browser).
 * Uses Intl.Segmenter('zh-CN') plus CJK bigrams & ASCII word splitting so both natural Chinese
 * phrases ("上下文工程", "断点恢复") and short substrings ("围栏", "投毒", "越权") match reliably.
 */

const CJK_RUN_RE = /[\u4e00-\u9fff]+/g
const TOKEN_SPLIT_RE = /[\u4e00-\u9fff]+|[a-z0-9]+(?:[._-][a-z0-9]+)*/gi

let zhSegmenter: Intl.Segmenter | null = null
try {
  if (typeof Intl !== 'undefined' && typeof Intl.Segmenter === 'function') {
    zhSegmenter = new Intl.Segmenter('zh-CN', { granularity: 'word' })
  }
} catch {
  zhSegmenter = null
}

export function tokenizeZh(text: string): string[] {
  if (!text) return []
  const tokens: string[] = []
  const seen = new Set<string>()
  const push = (t: string) => {
    const clean = t.trim().toLowerCase()
    if (clean && !seen.has(clean)) {
      seen.add(clean)
      tokens.push(clean)
    }
  }

  const rawMatches = text.match(TOKEN_SPLIT_RE) || []
  for (const raw of rawMatches) {
    if (CJK_RUN_RE.test(raw)) {
      CJK_RUN_RE.lastIndex = 0
      // 1. Word segmentation via Intl.Segmenter
      if (zhSegmenter) {
        for (const seg of zhSegmenter.segment(raw)) {
          if (seg.isWordLike && seg.segment.trim()) {
            push(seg.segment)
          }
        }
      }
      // 2. Overlapping CJK bigrams (+ single char when len === 1) for exact Chinese substring hits
      const chars = Array.from(raw)
      if (chars.length === 1) {
        push(chars[0])
      } else {
        for (let i = 0; i < chars.length - 1; i++) {
          push(chars[i] + chars[i + 1])
        }
        // Also emit single CJK chars for short 1-char technical terms (e.g., 锁/环/表) when run is short
        if (chars.length <= 4) {
          for (const ch of chars) push(ch)
        }
      }
    } else {
      const low = raw.toLowerCase()
      push(low)
      // Split compound identifiers like kv_cache / nl2sql / prompt-cache / mcp_a2a
      if (/[._-]/.test(low)) {
        for (const part of low.split(/[._-]+/)) {
          if (part.length >= 2) push(part)
        }
      }
    }
  }
  return tokens
}

export function processTermZh(term: string): string | null {
  const clean = term.trim().toLowerCase()
  return clean.length > 0 ? clean : null
}
