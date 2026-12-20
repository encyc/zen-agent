/** The shell's mark wherever it is drawn small. `brand.logo` is a component
 * (it takes the size), a node (used as it is), or nothing — and nothing means
 * the dial. The boot screen, the topbar and the rail all read it here, so a
 * downstream app that swaps the mark swaps it everywhere at once. */

import type { ReactNode } from 'react'
import { useShellConfig } from '../shell/index.ts'
import { PixelDial } from './PixelDial'

export function BrandMark({ size }: { size: number }) {
  const rawLogo = useShellConfig().brand?.logo
  let mark: ReactNode
  if (rawLogo === undefined) {
    mark = <PixelDial size={size} />
  } else if (typeof rawLogo === 'function') {
    const Logo = rawLogo
    mark = <Logo size={size} />
  } else {
    mark = rawLogo
  }
  return <>{mark}</>
}
