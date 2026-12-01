/** The remembered working directory shared by boot and the project switcher.
 *
 * Extracted from `appStore.ts` (that file may only shrink under the
 * architecture budget) so `rpc/client.ts` can forget a stale cwd without
 * loading the store module, which would close the boot cycle. */

import { homeDir } from '@tauri-apps/api/path'

const LAST_CWD_KEY = 'zen.last.cwd'

/** First-launch host: the user's home folder, so the chat shell can start
 * without a project picker. `undefined` falls through to zen's own cwd. */
export async function defaultProjectCwd(): Promise<string | undefined> {
  try {
    const home = await homeDir()
    return home === '' ? undefined : home
  } catch {
    return undefined
  }
}

export function lastProjectCwd(): string {
  try {
    return localStorage.getItem(LAST_CWD_KEY) ?? ''
  } catch {
    return ''
  }
}

/** Drop a remembered cwd that no longer exists on disk (the shell reports
 * the drop via `StartReport.cwdDropped`). */
export function forgetLastProjectCwd(): void {
  try {
    localStorage.removeItem(LAST_CWD_KEY)
  } catch {
    // ignore
  }
}

/** Remember where the resident host is serving from. */
export function rememberProjectCwd(root: string): void {
  try {
    localStorage.setItem(LAST_CWD_KEY, root)
  } catch {
    // ignore
  }
}
