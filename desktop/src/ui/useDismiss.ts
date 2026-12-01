/** Closing a floating surface: a pointer going down outside it, or Escape.
 * Seven menus and popovers hand-rolled this, and the copies had drifted — some
 * captured Escape, some did not; two restored focus, five only closed. Every
 * copy also carried the same two traps: `ref.current?.contains(...)` tests a
 * possibly-null ref, and `event.target` needs a cast before it can be compared.
 *
 * The variations are the options here rather than seven subtly different
 * effects: the shared half is the pointerdown test and the listener
 * bookkeeping. */

import { useEffect, useRef, type RefObject } from 'react'

export interface UseDismissOptions {
  /** Elements whose descendants count as inside. One ref is the common case; a
   * menu rendered next to its trigger passes both. Not a dependency — ref
   * objects are stable for the component's life, only `.current` moves. */
  inside: readonly RefObject<HTMLElement | null>[]
  /** No listeners are installed while this is false. */
  active: boolean
  /** An outside pointerdown, or Escape when no `onEscape` is given. */
  onDismiss(): void
  /** Escape only, when it must differ: a menu that restores focus as it
   * closes, rather than just disappearing. */
  onEscape?(): void
  /** Listen for Escape in the capture phase and swallow it, so a document
   * listener below does not also act on the key — App's cancels the run, and a
   * menu closing should not cancel what the menu sits on top of. */
  captureEscape?: boolean
  /** Also swallow the key's default action. Only a surface that owns the
   * keyboard while it is open needs this. */
  preventDefaultEscape?: boolean
  /** Extra test for a surface that is not a descendant of `inside`: a trigger
   * row that toggles rather than closes on a second click. */
  isInside?(target: Node): boolean
}

export function useDismiss({
  inside,
  active,
  onDismiss,
  onEscape,
  captureEscape = false,
  preventDefaultEscape = false,
  isInside,
}: UseDismissOptions): void {
  // Latest-ref: the callbacks are usually fresh closures, and tearing down and
  // rebuilding the listeners on every render just to keep them in step is
  // worse than one field write.
  const latest = useRef({ inside, onDismiss, onEscape, isInside })
  latest.current = { inside, onDismiss, onEscape, isInside }

  useEffect(() => {
    if (!active) return

    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node
      const outside =
        !latest.current.inside.some((ref) => ref.current?.contains(target) === true) &&
        latest.current.isInside?.(target) !== true
      if (outside) latest.current.onDismiss()
    }

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      if (preventDefaultEscape) event.preventDefault()
      ;(latest.current.onEscape ?? latest.current.onDismiss)()
      if (captureEscape) {
        event.stopPropagation()
        event.stopImmediatePropagation()
      }
    }

    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('keydown', onKeyDown, captureEscape)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown, captureEscape)
    }
  }, [active, captureEscape, preventDefaultEscape])
}
