/** Whether a page is scrolled far enough for its sticky header to sit on top
 * of content. The header is always `position: sticky`; the flag only adds the
 * hairline that separates it from what slides underneath, so the boundary is
 * invisible while the page is at rest and appears exactly when needed. */

import { useState, type UIEvent } from 'react'

export function useStuckHead(threshold = 4): {
  stuck: boolean
  onScroll(event: UIEvent<HTMLElement>): void
} {
  const [stuck, setStuck] = useState(false)
  return {
    stuck,
    onScroll(event) {
      const next = event.currentTarget.scrollTop > threshold
      setStuck((previous) => (previous === next ? previous : next))
    },
  }
}
