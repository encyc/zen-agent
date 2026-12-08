/** The runtime spawn configuration a downstream shell hands over.
 *
 * A leaf module with zero imports: both `state/prefs.ts` (which composes the
 * child's flags) and tests read it without pulling any store or React code,
 * and `ShellProvider` writes it at render time. The config is a process-wide
 * singleton — every window spawns the same downstream app. */

export interface ShellSpawnConfig {
  /** 激活已注册的 ZenAppSpec：追加 `--app <id>`。 */
  app?: string
  /** 完整替换默认标志列表；`--app` 与 `--resume` 仍在其后追加。 */
  args?: readonly string[]
}

let current: ShellSpawnConfig = {}

/** Install this window's spawn config. `undefined` resets to the defaults. */
export function setSpawnConfig(config: ShellSpawnConfig | undefined): void {
  current = config ?? {}
}

/** The spawn config in effect (defaults when nothing was installed). */
export function getSpawnConfig(): ShellSpawnConfig {
  return current
}
