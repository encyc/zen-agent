import { App } from '../App'
import { ShellProvider } from './context.tsx'
import { DEFAULT_SHELL_CONFIG } from './defaults.ts'
import type { ZenShellConfig } from './types.ts'

export function ZenShellApp({ config }: { config?: ZenShellConfig }) {
  return (
    <ShellProvider config={config ?? DEFAULT_SHELL_CONFIG}>
      <App />
    </ShellProvider>
  )
}
