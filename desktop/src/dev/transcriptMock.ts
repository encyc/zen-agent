/** The dev bridge's `transcript` answer, per session.
 *
 * The real host serves a session's transcript from its resident slot when one
 * holds it (`resident: true`) and from the session's file otherwise
 * (`resident: false`); a session name in the answer is what lets the client
 * guard a late reply against a switch. The mock mirrors that contract:
 * `held` is the session the project's slot is on (the boot's `--resume` or the
 * latest `session resume`), `payload.session` names an explicit target, and
 * `sessionTranscripts` overrides rows per session path. */

import type { BridgeState } from './bridgeTypes.ts'

export interface TranscriptMockState {
  /** Rows per session path; falls back to the per-project/project defaults. */
  sessionTranscripts?: Record<string, Record<string, unknown>[]>
}

export async function mockTranscript(
  state: BridgeState & TranscriptMockState,
  payload: Record<string, unknown>,
  held: string | undefined,
): Promise<Record<string, unknown>> {
  const root = typeof payload.project === 'string' ? payload.project : ''
  if (state.hangTranscriptFrom !== undefined && root === state.hangTranscriptFrom) {
    await new Promise<never>(() => {})
  }
  if (state.transcriptDelayMs !== undefined) {
    await new Promise((resolve) => setTimeout(resolve, state.transcriptDelayMs))
  }
  const session =
    typeof payload.session === 'string' && payload.session !== '' ? payload.session : (held ?? '')
  const resident = held !== undefined && session === held
  return {
    type: 'result',
    id: payload.id,
    ok: true,
    session,
    resident,
    transcript: state.sessionTranscripts?.[session] ?? state.transcripts?.[root] ?? state.transcript ?? [],
    notices: [],
    compactions: [],
    trace: state.trace ?? { runs: [], retries: [], branches: [] },
  }
}
