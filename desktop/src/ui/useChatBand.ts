/** The conversation band, measured where the conversation is drawn.
 *
 * The band used to be a fixed 760px token written once on `html`, so widening
 * the window only grew the gutters: the transcript, the composer and the ask
 * card stayed the same width. It is now the width of the box that hosts the
 * conversation, less one gutter on each side, capped at `CHAT_BAND_MAX`
 * (1000px) so prose line length does not grow without bound on a very wide
 * screen — a number only the DOM knows, because a box's width is the sum of a
 * drag, a fold, the work panel and the window at once.
 *
 * The hook publishes `--ds-chat-content-width` on the host element, so its
 * whole subtree — transcript, composer, ask card, notice banner — resizes
 * together and the sidebar and work rail are left alone. Two hosts call it:
 * the shell's center column (AppFrame) and each session pane's body
 * (PaneView), so a split screen gives each conversation its own measure
 * instead of one shared shell value.
 *
 * The host is tracked in state through a callback ref, not a ref object: the
 * center column leaves the tree while the work panel is fullscreen, and a ref
 * object with an empty dependency list never re-binds to the new element — the
 * band would drop back to the token's default each time the panel came back.
 */

import { useCallback, useLayoutEffect, useState } from 'react'
import { chatBand } from './columns'

export function useChatBand<T extends HTMLElement>() {
  const [node, setNode] = useState<T | null>(null)
  const ref = useCallback((element: T | null) => setNode(element), [])

  useLayoutEffect(() => {
    if (node === null) return
    const publish = () => {
      node.style.setProperty(
        '--ds-chat-content-width',
        `${chatBand(node.getBoundingClientRect().width)}px`,
      )
    }
    publish()
    const observer = new ResizeObserver(publish)
    observer.observe(node)
    return () => {
      observer.disconnect()
      node.style.removeProperty('--ds-chat-content-width')
    }
  }, [node])

  return ref
}
