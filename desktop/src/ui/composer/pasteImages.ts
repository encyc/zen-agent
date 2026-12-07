/** Clipboard image extraction for the composer (Cmd/Ctrl+V). */

export const MAX_PASTE_IMAGE_BYTES = 5 * 1024 * 1024

const IMAGE_NAME_RE = /\.(png|jpe?g|gif|webp)$/i

export interface ClipboardLike {
  items?: ArrayLike<{
    kind: string
    type: string
    getAsFile(): File | null
  }> | null
  files?: ArrayLike<File> | null
}

/** Extracts image File entries from a paste event's clipboardData. */
export function extractClipboardImages(clipboard: ClipboardLike | null): File[] {
  if (clipboard === null) return []
  const result: File[] = []
  if (clipboard.items != null && clipboard.items.length > 0) {
    for (let i = 0; i < clipboard.items.length; i += 1) {
      const item = clipboard.items[i]
      if (item.kind !== 'file') continue
      if (!item.type.startsWith('image/')) continue
      const file = item.getAsFile()
      if (file !== null) result.push(file)
    }
    if (result.length > 0) return result
  }
  if (clipboard.files != null) {
    for (let i = 0; i < clipboard.files.length; i += 1) {
      const file = clipboard.files[i]
      if (file.type.startsWith('image/') || IMAGE_NAME_RE.test(file.name)) {
        result.push(file)
      }
    }
  }
  return result
}

function readAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      if (typeof reader.result === 'string') resolve(reader.result)
      else reject(new Error('failed to read clipboard image'))
    }
    reader.onerror = () => reject(reader.error ?? new Error('failed to read clipboard image'))
    reader.readAsDataURL(file)
  })
}

/** Converts pasted image Files into data: URLs, skipping any over `maxBytes`. */
export async function readClipboardImages(
  files: readonly File[],
  maxBytes: number = MAX_PASTE_IMAGE_BYTES,
): Promise<{ dataUrls: string[]; oversized: number }> {
  const dataUrls: string[] = []
  let oversized = 0
  for (const file of files) {
    if (file.size > maxBytes) {
      oversized += 1
      continue
    }
    try {
      const url = await readAsDataUrl(file)
      if (url.startsWith('data:image/')) dataUrls.push(url)
    } catch {
      // Ignore unreadable clipboard entries.
    }
  }
  return { dataUrls, oversized }
}

/** Derives a friendly display name for a data:image/... URL. */
export function attachmentDisplayName(path: string, index: number): string {
  if (!path.startsWith('data:')) {
    return path.split(/[\\/]/).pop() ?? path
  }
  const match = /^data:image\/([a-z0-9+.-]+);base64,/i.exec(path)
  const ext = match !== null ? match[1].replace('jpeg', 'jpg') : 'png'
  return `image-${index}.${ext}`
}
