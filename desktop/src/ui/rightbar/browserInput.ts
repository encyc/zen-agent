/** Pure coordinate mapping, key classification, and base64 helpers for BrowserPanel.
 * Kept free of React / DOM globals so `node --test` covers every branch offline. */

export interface ViewportSize {
  width: number
  height: number
}

export interface RectLike {
  left: number
  top: number
  width: number
  height: number
}

export interface Point {
  x: number
  y: number
}

export interface KeyModifiers {
  alt: boolean
  ctrl: boolean
  meta: boolean
  shift: boolean
}

export interface KeyDownLike {
  key: string
  code?: string
  altKey?: boolean
  ctrlKey?: boolean
  metaKey?: boolean
  shiftKey?: boolean
  isComposing?: boolean
  keyCode?: number
}

export type KeyDisposition = 'escape' | 'paste' | 'control' | 'ignore'

const CONTROL_KEYS = new Set([
  'Enter',
  'Tab',
  'Backspace',
  'Delete',
  'ArrowLeft',
  'ArrowRight',
  'ArrowUp',
  'ArrowDown',
  'Home',
  'End',
  'PageUp',
  'PageDown',
  'F1',
  'F2',
  'F3',
  'F4',
  'F5',
  'F6',
  'F7',
  'F8',
  'F9',
  'F10',
  'F11',
  'F12',
])

/** Compute the centered aspect-fit draw box inside a canvas rect. */
export function fitViewportRect(
  containerWidth: number,
  containerHeight: number,
  viewport: ViewportSize,
): { offsetX: number; offsetY: number; drawWidth: number; drawHeight: number } {
  if (containerWidth <= 0 || containerHeight <= 0 || viewport.width <= 0 || viewport.height <= 0) {
    return { offsetX: 0, offsetY: 0, drawWidth: 0, drawHeight: 0 }
  }
  const scale = Math.min(containerWidth / viewport.width, containerHeight / viewport.height)
  const drawWidth = viewport.width * scale
  const drawHeight = viewport.height * scale
  return {
    offsetX: (containerWidth - drawWidth) / 2,
    offsetY: (containerHeight - drawHeight) / 2,
    drawWidth,
    drawHeight,
  }
}

/** Map client pointer coordinates onto page CSS pixels (clamped to viewport). */
export function mapPointerToViewport(
  clientX: number,
  clientY: number,
  rect: RectLike,
  viewport: ViewportSize,
): Point | null {
  const fit = fitViewportRect(rect.width, rect.height, viewport)
  if (fit.drawWidth <= 0 || fit.drawHeight <= 0) return null
  const localX = clientX - rect.left - fit.offsetX
  const localY = clientY - rect.top - fit.offsetY
  if (localX < 0 || localY < 0 || localX > fit.drawWidth || localY > fit.drawHeight) {
    return null
  }
  const x = Math.round((localX / fit.drawWidth) * viewport.width)
  const y = Math.round((localY / fit.drawHeight) * viewport.height)
  return {
    x: Math.max(0, Math.min(viewport.width, x)),
    y: Math.max(0, Math.min(viewport.height, y)),
  }
}

export function extractModifiers(event: KeyDownLike): KeyModifiers {
  return {
    alt: event.altKey === true,
    ctrl: event.ctrlKey === true,
    meta: event.metaKey === true,
    shift: event.shiftKey === true,
  }
}

/** Classify a keydown during takeover:
 * - Escape always releases takeover (never forwarded to app or page).
 * - Cmd+V / Ctrl+V stays un-prevented so the native `paste` event fires.
 * - IME composition keys are ignored until `compositionend` sends `browser_text`.
 * - Control keys and modifier chords forward via `browser_key`.
 * - Bare printable keys go through the hidden input so IME + dead keys work. */
export function classifyKeyDown(event: KeyDownLike): KeyDisposition {
  if (event.key === 'Escape') return 'escape'
  if (event.isComposing === true || event.keyCode === 229 || event.key === 'Process') {
    return 'ignore'
  }
  const hasPrimaryMod = event.metaKey === true || event.ctrlKey === true
  if (hasPrimaryMod && !event.altKey && event.key.toLowerCase() === 'v') {
    return 'paste'
  }
  if (CONTROL_KEYS.has(event.key)) return 'control'
  if (hasPrimaryMod || event.altKey === true) {
    if (event.key === 'Meta' || event.key === 'Control' || event.key === 'Alt' || event.key === 'Shift') {
      return 'ignore'
    }
    return 'control'
  }
  return 'ignore'
}

export function hostnameOrTitle(url: string | null, title: string | null): string {
  if (url !== null && url !== '') {
    try {
      const parsed = new URL(url)
      if (parsed.hostname) return parsed.hostname
    } catch {
      // fall through to title/url
    }
  }
  if (title !== null && title.trim() !== '') return title.trim()
  return url ?? ''
}

/** Decode base64 bytes into a Blob without creating a `blob:` URL (CSP-safe). */
export function base64ToBlob(base64: string, mime = 'image/jpeg'): Blob {
  const binary = atob(base64)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i)
  }
  return new Blob([bytes], { type: mime })
}
