import { ref } from 'vue'

export interface LightboxImage {
  src: string
  alt: string
  caption?: string
}

export interface LastReadEntry {
  route: string
  title: string
  section: string
  visitedAt: number
}

const LAST_READ_KEY = 'atlas-last-read-v2'

export const searchOpen = ref(false)
export const lightboxOpen = ref(false)
export const lightboxItems = ref<LightboxImage[]>([])
export const lightboxIndex = ref(0)

export function openSearchModal() {
  searchOpen.value = true
}

export function closeSearchModal() {
  searchOpen.value = false
}

export function openLightbox(items: LightboxImage[], startIndex = 0) {
  if (!items.length) return
  lightboxItems.value = items
  lightboxIndex.value = Math.min(Math.max(startIndex, 0), items.length - 1)
  lightboxOpen.value = true
}

export function openSingleLightbox(src: string, alt: string, caption?: string) {
  // Collect all zoomable images currently visible on page so ← / → navigates smoothly
  if (typeof document !== 'undefined') {
    const imgs = Array.from(
      document.querySelectorAll<HTMLImageElement>('img[data-atlas-zoomable="true"]'),
    )
    if (imgs.length > 0) {
      const items: LightboxImage[] = imgs.map((el) => ({
        src: el.getAttribute('src') || '',
        alt: el.getAttribute('alt') || '',
        caption: el.getAttribute('data-atlas-caption') || el.getAttribute('alt') || '',
      }))
      const idx = items.findIndex((it) => it.src === src)
      if (idx >= 0) {
        openLightbox(items, idx)
        return
      }
    }
  }
  openLightbox([{ src, alt, caption: caption || alt }], 0)
}

export function closeLightbox() {
  lightboxOpen.value = false
}

export function saveLastRead(entry: Omit<LastReadEntry, 'visitedAt'>) {
  if (typeof window === 'undefined') return
  if (!entry.route || entry.route === '/') return
  try {
    const payload: LastReadEntry = {
      ...entry,
      visitedAt: Date.now(),
    }
    window.localStorage.setItem(LAST_READ_KEY, JSON.stringify(payload))
  } catch {
    // Ignore private-mode storage errors
  }
}

export function loadLastRead(): LastReadEntry | null {
  if (typeof window === 'undefined') return null
  try {
    const raw = window.localStorage.getItem(LAST_READ_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw)
    if (
      parsed &&
      typeof parsed.route === 'string' &&
      parsed.route.startsWith('/') &&
      parsed.route !== '/' &&
      typeof parsed.title === 'string'
    ) {
      return parsed as LastReadEntry
    }
  } catch {
    return null
  }
  return null
}

export function clearLastRead() {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.removeItem(LAST_READ_KEY)
  } catch {
    // ignore
  }
}
