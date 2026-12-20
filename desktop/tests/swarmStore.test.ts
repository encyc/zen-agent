/** Swarm store & frameRouter wiring tests: multi-session isolation, seq dedupe,
 * auto-open on first active state, dirty worktree confirm flow, member stream
 * bridging, and approval agentId propagation. */

import assert from 'node:assert/strict'
import { beforeEach, describe, it } from 'node:test'
import type { RpcClient } from '../src/rpc/client.ts'
import type { SwarmBoardMessage, SwarmMemberRecord, SwarmSnapshotView } from '../src/rpc/types.ts'
import { handleFrame, type FrameHandling } from '../src/state/frameRouter.ts'
import { useChatStore } from '../src/state/chatStore.ts'
import {
  useApprovalStore,
  useSessionStore,
  useWorkPanelStore,
} from '../src/state/stores.ts'
import {
  openSubagent,
  commitSubagentSnapshot,
  resetSubagentLive,
  subagentRows,
} from '../src/state/subagentLive.ts'
import {
  parseSwarmMemberCallId,
  swarmMemberCallId,
  useSwarmStore,
} from '../src/state/swarmStore.ts'

const SESSION_A = '/work/p/sessions/a.jsonl'
const SESSION_B = '/work/p/sessions/b.jsonl'
const PROJECT = '/work/p'

function makeMember(overrides: Partial<SwarmMemberRecord> = {}): SwarmMemberRecord {
  return {
    name: 'backend',
    owner: 'coordinator',
    model: 'openai/gpt-5',
    workspace: 'share',
    state: 'working',
    worktree_path: '/tmp/wt-backend',
    branch: 'swarm/backend',
    base_sha: 'abc123',
    depth: 1,
    parked_since: 0,
    mentions_only: true,
    last_post_seq: 1,
    created_at: 100,
    updated_at: 100,
    forked_from: '',
    brief_seq: 1,
    ...overrides,
  }
}

function makeMessage(overrides: Partial<SwarmBoardMessage> = {}): SwarmBoardMessage {
  return {
    seq: 1,
    ts: 100,
    author: 'coordinator',
    text: '@backend implement API',
    mentions: ['backend'],
    kind: 'brief',
    ...overrides,
  }
}

function makeSnapshot(overrides: Partial<SwarmSnapshotView> = {}): SwarmSnapshotView {
  return {
    swarm_id: 'swarm-1',
    title: 'API Refactor',
    status: 'active',
    created_at: 100,
    updated_at: 100,
    coordinator_model: 'openai/gpt-5',
    members: [makeMember()],
    messages: [makeMessage()],
    head_seq: 1,
    ...overrides,
  }
}

function fakeHandling(project = PROJECT): FrameHandling {
  return {
    get: () => ({
      project,
      refreshStatus: async () => {},
      refreshSessions: async () => {},
    }),
    set: () => {},
  }
}

function fakeClient(
  handler: (payload: Record<string, unknown>) => Record<string, unknown>,
): { client: RpcClient; sent: Record<string, unknown>[] } {
  const sent: Record<string, unknown>[] = []
  const client = {
    send: async (payload: Record<string, unknown>) => {
      sent.push(payload)
      return handler(payload)
    },
  } as unknown as RpcClient
  return { client, sent }
}

describe('swarmStore & frameRouter integration', () => {
  beforeEach(() => {
    useSwarmStore.getState().reset()
    useWorkPanelStore.setState({
      open: false,
      homeOpen: false,
      tabs: [{ id: 'files', kind: 'files' }],
      activeId: 'files',
    })
    useSessionStore.setState({ currentPath: SESSION_A })
    useChatStore.getState().reset()
    useApprovalStore.getState().clear()
    resetSubagentLive()
  })

  it('deduplicates and sorts board messages by seq and isolates snapshots across sessions', () => {
    const store = useSwarmStore.getState()
    store.applySwarmState(
      SESSION_A,
      makeSnapshot({
        messages: [
          makeMessage({ seq: 3, text: 'third' }),
          makeMessage({ seq: 1, text: 'first' }),
          makeMessage({ seq: 3, text: 'third-updated' }),
        ],
        head_seq: 3,
      }),
    )
    store.applyBoardMessage(SESSION_A, makeMessage({ seq: 2, text: 'second' }))
    store.applyBoardMessage(SESSION_A, makeMessage({ seq: 2, text: 'second-dup' }))
    store.applySwarmState(
      SESSION_B,
      makeSnapshot({ swarm_id: 'swarm-2', title: 'Other Session', messages: [], head_seq: 0 }),
    )

    const snapA = useSwarmStore.getState().sessions[SESSION_A]
    const snapB = useSwarmStore.getState().sessions[SESSION_B]
    assert.ok(snapA)
    assert.ok(snapB)
    assert.deepEqual(
      snapA.messages.map((m) => [m.seq, m.text]),
      [
        [1, 'first'],
        [2, 'second-dup'],
        [3, 'third-updated'],
      ],
    )
    assert.equal(snapB.title, 'Other Session')
    assert.equal(snapB.messages.length, 0)
  })

  it('updates and inserts roster members on swarm_member_update', () => {
    const store = useSwarmStore.getState()
    store.applySwarmState(SESSION_A, makeSnapshot())
    store.applyMemberUpdate(SESSION_A, makeMember({ name: 'backend', state: 'waiting' }))
    store.applyMemberUpdate(SESSION_A, makeMember({ name: 'frontend', state: 'working' }))

    const members = useSwarmStore.getState().sessions[SESSION_A]?.members ?? []
    assert.deepEqual(
      members.map((m) => [m.name, m.state]),
      [
        ['backend', 'waiting'],
        ['frontend', 'working'],
      ],
    )
  })

  it('auto-opens RightPanel on first active swarm_state for current session only', () => {
    // Background session must NOT auto-open RightPanel.
    handleFrame(
      {
        type: 'event',
        project: PROJECT,
        session: SESSION_B,
        event: {
          type: 'swarm_state',
          session_path: SESSION_B,
          ...makeSnapshot({ swarm_id: 'bg-swarm' }),
        } as never,
      },
      fakeHandling(),
    )
    assert.equal(useWorkPanelStore.getState().open, false)
    assert.ok(useSwarmStore.getState().sessions[SESSION_B])

    // Active session first swarm_state(status="active") opens RightPanel on 'swarm' tab.
    handleFrame(
      {
        type: 'event',
        project: PROJECT,
        session: SESSION_A,
        event: {
          type: 'swarm_state',
          session_path: SESSION_A,
          ...makeSnapshot(),
        } as never,
      },
      fakeHandling(),
    )
    assert.equal(useWorkPanelStore.getState().open, true)
    assert.equal(useWorkPanelStore.getState().activeId, 'swarm')
    assert.equal(useChatStore.getState().nodes.length, 0)

    // User closes panel; subsequent swarm_state does NOT hijack panel open again.
    useWorkPanelStore.getState().closePanel()
    handleFrame(
      {
        type: 'event',
        project: PROJECT,
        session: SESSION_A,
        event: {
          type: 'swarm_state',
          session_path: SESSION_A,
          ...makeSnapshot({ title: 'Updated Title' }),
        } as never,
      },
      fakeHandling(),
    )
    assert.equal(useWorkPanelStore.getState().open, false)
    assert.equal(useSwarmStore.getState().sessions[SESSION_A]?.title, 'Updated Title')
  })

  it('handles dirty worktree confirmation on killMember and retries with force=true', async () => {
    useSwarmStore.getState().applySwarmState(SESSION_A, makeSnapshot())
    const { client, sent } = fakeClient((payload) => {
      if (payload.force !== true) {
        return {
          type: 'result',
          id: '1',
          ok: false,
          session_path: SESSION_A,
          action: 'kill_member',
          message: 'dirty worktree',
          dirty: true,
          diff_stat: '1 file changed, 10 insertions(+)',
          changed_files: ['src/api.ts'],
          unmerged_commits: 2,
        }
      }
      return {
        type: 'result',
        id: '2',
        ok: true,
        session_path: SESSION_A,
        action: 'kill_member',
        message: 'killed backend',
      }
    })

    const firstOk = await useSwarmStore.getState().killMember(client, 'backend', SESSION_A)
    assert.equal(firstOk, false)
    const confirm = useSwarmStore.getState().dirtyConfirm
    assert.ok(confirm)
    assert.equal(confirm.action, 'kill_member')
    assert.equal(confirm.memberName, 'backend')
    assert.deepEqual(confirm.changedFiles, ['src/api.ts'])
    assert.equal(confirm.unmergedCommits, 2)

    const secondOk = await useSwarmStore.getState().confirmDirtyAction(client)
    assert.equal(secondOk, true)
    assert.equal(useSwarmStore.getState().dirtyConfirm, null)
    assert.equal(sent.length, 2)
    assert.equal(sent[0]?.force, false)
    assert.equal(sent[1]?.force, true)
  })

  it('posts board messages via swarm_post and opens member transcript tabs with live streaming', async () => {
    useSwarmStore.getState().applySwarmState(SESSION_A, makeSnapshot())
    const { client, sent } = fakeClient(() => ({
      type: 'result',
      id: '1',
      ok: true,
      session_path: SESSION_A,
      message: makeMessage({ seq: 2, author: 'user', text: '@backend check tests', kind: 'message' }),
    }))

    const posted = await useSwarmStore.getState().postMessage(client, '@backend check tests', SESSION_A)
    assert.equal(posted, true)
    assert.equal(sent[0]?.type, 'swarm_post')
    assert.equal(sent[0]?.text, '@backend check tests')
    assert.equal(useSwarmStore.getState().sessions[SESSION_A]?.messages.length, 2)

    useSwarmStore.getState().openMemberTranscript('backend', SESSION_A)
    const callId = swarmMemberCallId(SESSION_A, 'backend')
    assert.deepEqual(parseSwarmMemberCallId(callId), { sessionPath: SESSION_A, name: 'backend' })
    assert.equal(useWorkPanelStore.getState().activeId, `subagent:${callId}`)

    // Bridge swarm_member_stream into subagentLive once opened.
    openSubagent(callId)
    commitSubagentSnapshot(callId, { transcript: [] }, 0)
    handleFrame(
      {
        type: 'event',
        project: PROJECT,
        session: SESSION_A,
        event: {
          type: 'swarm_member_stream',
          session_path: SESSION_A,
          member: 'backend',
          event: { type: 'message_update', delta: 'Hello from worker' },
        } as never,
      },
      fakeHandling(),
    )
    const rows = subagentRows(callId)
    assert.ok(rows && rows.length === 1)
    assert.equal(rows[0]?.kind, 'assistant')
    if (rows[0]?.kind === 'assistant') {
      assert.equal(rows[0].text, 'Hello from worker')
    }
  })

  it('buffers swarm_member_stream frames while snapshot is in flight and replays on commit', () => {
    useSwarmStore.getState().applySwarmState(SESSION_A, makeSnapshot())
    const callId = swarmMemberCallId(SESSION_A, 'frontend')

    // Panel opened, snapshot still in flight (subagentRows(callId) === null).
    openSubagent(callId)
    assert.equal(subagentRows(callId), null)

    handleFrame(
      {
        type: 'event',
        project: PROJECT,
        session: SESSION_A,
        event: {
          type: 'swarm_member_stream',
          session_path: SESSION_A,
          member: 'frontend',
          event: { type: 'message_update', delta: 'Buffered ' },
        } as never,
      },
      fakeHandling(),
    )
    handleFrame(
      {
        type: 'event',
        project: PROJECT,
        session: SESSION_A,
        event: {
          type: 'swarm_member_stream',
          session_path: SESSION_A,
          member: 'frontend',
          event: { type: 'message_update', delta: 'chunk' },
        } as never,
      },
      fakeHandling(),
    )

    // Still waiting for snapshot -> still null.
    assert.equal(subagentRows(callId), null)

    // Snapshot lands -> buffered frames replay on top.
    commitSubagentSnapshot(callId, { transcript: [] }, 0)
    const rows = subagentRows(callId)
    assert.ok(rows && rows.length === 1)
    assert.equal(rows[0]?.kind, 'assistant')
    if (rows[0]?.kind === 'assistant') {
      assert.equal(rows[0].text, 'Buffered chunk')
    }
  })

  it('preserves agentId on approval_request frames for Swarm member badges', () => {
    handleFrame(
      {
        type: 'event',
        project: PROJECT,
        session: SESSION_A,
        event: {
          type: 'approval_request',
          request_id: 'req-1',
          tool_name: 'bash',
          args: '{"command":"pytest"}',
          agentId: 'swarm:backend',
        },
      },
      fakeHandling(),
    )
    const [approval] = useApprovalStore.getState().queue
    assert.ok(approval)
    assert.equal(approval.agentId, 'swarm:backend')
  })
})
