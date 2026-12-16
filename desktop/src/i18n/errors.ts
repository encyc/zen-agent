/** Server error frames cross the wire as codes + params so the UI can speak
 * the person's language; `message` (server-locale) stays the fallback for
 * codes this build does not know. */

import { translate, type Locale, type MessageKey } from './messages.ts'
import type { ErrorCode } from '../rpc/wire.gen.ts'

/** Exhaustive by construction: a new server code fails `tsc` until a key lands. */
const CODE_KEYS: Record<ErrorCode, MessageKey> = {
  'automations_failed': 'rpc.error.automationsFailed',
  'automations_refused': 'rpc.error.automationsRefused',
  'bot_bridge_failed': 'rpc.error.botBridgeFailed',
  'command_failed': 'rpc.error.commandFailed',
  'config_failed': 'rpc.error.configFailed',
  'ext_failed': 'rpc.error.extFailed',
  'ext_invalid_request': 'rpc.error.extInvalidRequest',
  'ext_unknown_op': 'rpc.error.extUnknownOp',
  'fs_error': 'rpc.error.fsFailed',
  'git_failed': 'rpc.error.gitFailed',
  'image_read_failed': 'rpc.error.imageReadFailed',
  'limits_failed': 'rpc.error.limitsFailed',
  'mcp_failed': 'rpc.error.mcpFailed',
  'memory_failed': 'rpc.error.memoryFailed',
  'no_project': 'rpc.error.noProject',
  'plugin_failed': 'rpc.error.pluginFailed',
  'project_busy': 'rpc.error.projectBusy',
  'project_failed': 'rpc.error.projectFailed',
  'project_invalid': 'rpc.error.projectInvalid',
  'project_running': 'rpc.error.projectRunning',
  'prompt_failed': 'rpc.error.promptFailed',
  'runs_failed': 'rpc.error.runsFailed',
  'runs_invalid': 'rpc.error.runsInvalid',
  'scheduler_inactive': 'rpc.error.schedulerInactive',
  'session_busy': 'rpc.error.sessionBusy',
  'session_failed': 'rpc.error.sessionFailed',
  'session_import_missing': 'rpc.error.sessionImportMissing',
  'session_invalid': 'rpc.error.sessionInvalid',
  'session_lease_busy': 'rpc.error.sessionLeaseBusy',
  'task_not_found': 'rpc.error.taskNotFound',
  'terminal_failed': 'rpc.error.terminalFailed',
  'terminal_invalid': 'rpc.error.terminalInvalid',
}

// Unknown codes (an older client, a newer server) still fall back to `message`.
const LOOKUP: Record<string, MessageKey | undefined> = CODE_KEYS

/** An fs frame names the op and the file's basename; either may be absent
 * (a malformed path, an old server), so each case has its own fallback. */
function localizeFs(
  frame: { params?: Record<string, string> },
  locale: Locale,
): string {
  const op = frame.params?.op
  const file = frame.params?.file
  if (op === undefined) return translate(locale, 'rpc.error.fsFailedUnknown')
  if (file === undefined || file === '') {
    return translate(locale, 'rpc.error.fsFailedNoFile', { op })
  }
  return translate(locale, 'rpc.error.fsFailed', { op, file })
}

export function localizeError(
  frame: { message?: string; code?: string; params?: Record<string, string> },
  locale: Locale = 'en',
): string {
  if (frame.code === 'fs_error') return localizeFs(frame, locale)
  const key = frame.code !== undefined ? LOOKUP[frame.code] : undefined
  if (key === undefined) return frame.message ?? ''
  return translate(locale, key, frame.params)
}
