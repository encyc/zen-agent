export function resolveText(value: string | (() => string) | undefined, fallback = ''): string {
  if (value === undefined) return fallback
  return typeof value === 'function' ? value() : value
}

export function filterBuiltinIds<T extends { id?: string; kind?: string }>(
  items: readonly T[],
  allowed: readonly string[] | undefined,
): T[] {
  if (allowed === undefined) return [...items]
  const set = new Set(allowed)
  return items.filter((item) => {
    const key = item.id ?? item.kind ?? ''
    return set.has(key)
  })
}

export function mergeExtensionItems<T extends { id: string }>(
  builtins: readonly T[],
  extensions: readonly T[] | undefined,
): T[] {
  if (!extensions || extensions.length === 0) return [...builtins]
  const seen = new Set(builtins.map((item) => item.id))
  const merged = [...builtins]
  for (const ext of extensions) {
    if (seen.has(ext.id)) {
      const idx = merged.findIndex((item) => item.id === ext.id)
      if (idx >= 0) merged[idx] = ext
    } else {
      seen.add(ext.id)
      merged.push(ext)
    }
  }
  return merged
}
