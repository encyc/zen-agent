/** gitStore contract: changes polling, per-file diff caching keyed by
 * path+stage, failure retention, and the 500ms transcript-growth refresh. */

import { beforeEach, mock, test } from 'node:test'
import assert from 'node:assert/strict'
import { diffKey, useGitStore } from '../src/state/gitStore.ts'
import { handleFrame, setPaneSink, type FrameHandling, type PaneSink } from '../src/state/frameRouter.ts'
import { useAppStore } from '../src/state/appStore.ts'
import { useChatStore } from '../src/state/chatStore.ts'
import { useSessionStore, useWorkPanelStore } from '../src/state/stores.ts'
import type { RpcClient } from '../src/rpc/client.ts'
import type { ChatNode } from '../src/state/chatStore.ts'
import type { GitChangesResult, GitDiffResult } from '../src/rpc/types.ts'

const changesFrame: GitChangesResult = {
  type: 'result',
  id: '',
  ok: true,
  changes: {
    is_repo: true,
    branch: 'main',
    files: [
      { path: 'a.txt', state: 'staged', plus: 2, minus: 0 },
      { path: 'b.txt', state: 'unstaged', plus: 1, minus: 0 },
      { path: 'new.txt', state: 'untracked', plus: null, minus: null },
    ],
    untracked_more: 0,
  },
}

const diffFrame: GitDiffResult = {
  type: 'result',
  id: '',
  ok: true,
  diff: { text: '@@ -0,0 +1,1 @@\n+hello\n', binary: false, truncated: false, missing: false },
}

/** Swap the appStore's client factory for a scripted one; returns the call log. */
function stubClient(frames: Record<string, unknown>) {
  const calls: string[] = []
  const client = {
    async send(payload: { type: string }) {
      calls.push(payload.type)
      const frame = frames[payload.type]
      if (frame === undefined) throw new Error(`unexpected request: ${payload.type}`)
      return frame
    },
  }
  useAppStore.setState({ client: () => client as unknown as RpcClient })
  return calls
}

beforeEach(() => {
  useWorkPanelStore.setState({ open: false })
  useChatStore.getState().reset()
  useGitStore.getState().clear()
})

test('openFile caches the diff by path and stage key', async () => {
  const calls = stubClient({ git_changes: changesFrame, git_diff: diffFrame })

  await useGitStore.getState().loadChanges()
  assert.equal(useGitStore.getState().changes?.files.length, 3)

  await useGitStore.getState().openFile('a.txt', false)
  await useGitStore.getState().openFile('a.txt', false)
  assert.equal(calls.filter((kind) => kind === 'git_diff').length, 1)

  const selected = useGitStore.getState().selected
  assert.deepEqual(selected, { kind: 'file', path: 'a.txt', staged: false })
  assert.deepEqual(useGitStore.getState().diffFor(diffKey(null, 'a.txt', false)), diffFrame.diff)
  assert.equal(useGitStore.getState().diffFor(diffKey(null, 'a.txt', true)), null)
})

test('a failed refresh keeps the previous payload and flags failure', async () => {
  stubClient({ git_changes: changesFrame })
  await useGitStore.getState().loadChanges()

  stubClient({ git_changes: { type: 'result', id: '', ok: false } })
  await useGitStore.getState().loadChanges()

  assert.equal(useGitStore.getState().failed, true)
  assert.equal(useGitStore.getState().changes?.branch, 'main')
})

test('transcript growth refreshes the panel once, debounced 500ms', async () => {
  mock.timers.enable({ apis: ['setTimeout'] })
  try {
    const calls = stubClient({ git_changes: changesFrame })
    useWorkPanelStore.setState({ open: true })

    await useGitStore.getState().loadChanges()
    assert.equal(calls.filter((kind) => kind === 'git_changes').length, 1)

    const node: ChatNode = { kind: 'user', id: 'n1', text: 'go', timestamp: 1, steering: false }
    useChatStore.setState({ nodes: [node] })
    useChatStore.setState({ nodes: [node, { ...node, id: 'n2' }] })

    mock.timers.tick(500)
    await Promise.resolve()
    await Promise.resolve()

    assert.equal(calls.filter((kind) => kind === 'git_changes').length, 2)
  } finally {
    mock.timers.reset()
  }
})

test('growth while the panel is closed does not refresh', async () => {
  mock.timers.enable({ apis: ['setTimeout'] })
  try {
    const calls = stubClient({ git_changes: changesFrame })
    await useGitStore.getState().loadChanges()

    const node: ChatNode = { kind: 'user', id: 'n1', text: 'go', timestamp: 1, steering: false }
    useChatStore.setState({ nodes: [node] })
    mock.timers.tick(500)
    await Promise.resolve()

    assert.equal(calls.filter((kind) => kind === 'git_changes').length, 1)
  } finally {
    mock.timers.reset()
  }
})


test('setScope previews another worktree and keys its diff separately', async () => {
  const calls: { type: string; worktree?: string; path?: string; staged?: boolean }[] = []
  const client = {
    async send(payload: { type: string; worktree?: string; path?: string; staged?: boolean }) {
      calls.push(payload)
      if (payload.type === 'git_changes') {
        return {
          ...changesFrame,
          changes: { ...changesFrame.changes, branch: 'feature' },
        }
      }
      return payload.worktree
        ? { ...diffFrame, diff: { ...diffFrame.diff, text: 'scoped' } }
        : diffFrame
    },
  }
  useAppStore.setState({ client: () => client as unknown as RpcClient })

  await useGitStore.getState().openFile('a.txt', false)
  const beforeScope = calls.length
  useGitStore.getState().setScope({ path: '/work/p-feature', branch: 'feature' })
  await new Promise((resolve) => setTimeout(resolve, 0))

  const scoped = { path: '/work/p-feature', branch: 'feature' }
  const scopedCalls = calls.slice(beforeScope)
  assert.equal(useGitStore.getState().scope?.branch, 'feature')
  assert.equal(useGitStore.getState().selected, null)
  assert.deepEqual(
    scopedCalls.filter((call) => call.type === 'git_changes').map((call) => call.worktree),
    ['/work/p-feature'],
  )

  await useGitStore.getState().openFile('a.txt', false)
  assert.deepEqual(
    calls
      .slice(beforeScope)
      .filter((call) => call.type === 'git_diff')
      .map((call) => call.worktree),
    ['/work/p-feature'],
  )
  // The same path in two worktrees must not share a cache entry.
  assert.equal(useGitStore.getState().diffFor(diffKey(scoped, 'a.txt', false))?.text, 'scoped')
  assert.equal(useGitStore.getState().diffFor(diffKey(null, 'a.txt', false))?.text, diffFrame.diff.text)
})

// ---- graph: log paging and keyed refresh -------------------------------------

const logPage1: Record<string, unknown> = {
  type: 'result', id: '', ok: true,
  log: {
    commits: [
      { hash: 'c', short: 'c123456', parents: ['b'], subject: 'third', author: 'a', timestamp: 3, refs: ['main'] },
      { hash: 'b', short: 'b123456', parents: ['a'], subject: 'second', author: 'a', timestamp: 2, refs: [] },
    ],
  },
}
const logPage2: Record<string, unknown> = {
  type: 'result', id: '', ok: true,
  log: {
    commits: [
      { hash: 'a', short: 'a123456', parents: [], subject: 'first', author: 'a', timestamp: 1, refs: [] },
    ],
  },
}
const logHead: Record<string, unknown> = {
  type: 'result', id: '', ok: true,
  log: {
    commits: [
      { hash: 'd', short: 'd123456', parents: ['c'], subject: 'new head', author: 'a', timestamp: 4, refs: ['main'] },
      { hash: 'c', short: 'c123456', parents: ['b'], subject: 'third', author: 'a', timestamp: 3, refs: [] },
      { hash: 'b', short: 'b123456', parents: ['a'], subject: 'second', author: 'a', timestamp: 2, refs: [] },
    ],
  },
}

test('loadLog pages and loadMoreLog appends until a short page', async () => {
  const calls = stubClient({ git_log: logPage1 })
  await useGitStore.getState().loadLog()
  assert.equal(useGitStore.getState().log?.length, 2)
  assert.equal(useGitStore.getState().hasMoreLog, true)

  stubClient({ git_log: logPage2 })
  await useGitStore.getState().loadMoreLog()
  assert.deepEqual(useGitStore.getState().log?.map((c) => c.hash), ['c', 'b', 'a'])
  // A page shorter than the limit ends the history.
  assert.equal(useGitStore.getState().hasMoreLog, false)
  assert.ok(calls.every((kind) => kind === 'git_log'))
})


test('concurrent tail loads fetch a single page', async () => {
  let release: (value: unknown) => void = () => {}
  const skipped: number[] = []
  const client = {
    async send(payload: { type: string; skip?: number }) {
      skipped.push(Number(payload.skip ?? 0))
      if (payload.skip === 2) {
        return new Promise((resolve) => {
          release = resolve
        })
      }
      return logPage1
    },
  }
  useAppStore.setState({ client: () => client as unknown as RpcClient })
  await useGitStore.getState().loadLog()

  const first = useGitStore.getState().loadMoreLog()
  const second = useGitStore.getState().loadMoreLog()
  release(logPage2)
  await Promise.all([first, second])

  // The second call is suppressed; the cursor moved exactly once.
  assert.deepEqual(skipped, [0, 2])
  assert.deepEqual(useGitStore.getState().log?.map((commit) => commit.hash), ['c', 'b', 'a'])
})

test('a log refresh prepends new commits and keeps the loaded tail', async () => {
  stubClient({ git_log: logPage1 })
  await useGitStore.getState().loadLog()
  stubClient({ git_log: logPage2 })
  await useGitStore.getState().loadMoreLog()

  stubClient({ git_log: logHead })
  await useGitStore.getState().loadLog()
  assert.deepEqual(useGitStore.getState().log?.map((c) => c.hash), ['d', 'c', 'b', 'a'])
})

test('openCommit caches the show payload by hash', async () => {
  const calls = stubClient({
    git_log: logPage1,
    git_show: {
      type: 'result', id: '', ok: true,
      show: { found: true, short: 'c123456', subject: 'third', files: [] },
    },
  })
  await useGitStore.getState().loadLog()
  await useGitStore.getState().openCommit('c')
  await useGitStore.getState().openCommit('c')
  assert.equal(calls.filter((kind) => kind === 'git_show').length, 1)
  const selected = useGitStore.getState().selected
  assert.deepEqual(selected, { kind: 'commit', hash: 'c' })
  assert.equal(useGitStore.getState().showFor('c')?.subject, 'third')
})

test('loadChanges invalidates cached diffs for the active scope and reloads the selected file', async () => {
  let version = 1
  const calls: string[] = []
  const client = {
    async send(payload: { type: string }) {
      calls.push(payload.type)
      if (payload.type === 'git_changes') return changesFrame
      if (payload.type === 'git_diff') {
        return {
          ...diffFrame,
          diff: { ...diffFrame.diff, text: `@@ v${version} @@\n+line ${version}\n` },
        }
      }
      throw new Error(`unexpected request: ${payload.type}`)
    },
  }
  useAppStore.setState({ client: () => client as unknown as RpcClient })

  await useGitStore.getState().loadChanges()
  await useGitStore.getState().openFile('b.txt', false)
  assert.equal(useGitStore.getState().diffFor(diffKey(null, 'b.txt', false))?.text, '@@ v1 @@\n+line 1\n')

  version = 2
  await useGitStore.getState().loadChanges()
  await new Promise((resolve) => setTimeout(resolve, 0))

  // loadChanges invalidated the stale v1 entry and refreshed the open selection.
  assert.equal(useGitStore.getState().diffFor(diffKey(null, 'b.txt', false))?.text, '@@ v2 @@\n+line 2\n')
  assert.equal(calls.filter((kind) => kind === 'git_diff').length, 2)
})

test('a slow in-flight git_diff does not overwrite cache after loadChanges invalidation', async () => {
  let resolveSlow: (value: unknown) => void = () => {}
  let diffCalls = 0
  const client = {
    async send(payload: { type: string }) {
      if (payload.type === 'git_changes') return changesFrame
      if (payload.type === 'git_diff') {
        diffCalls += 1
        if (diffCalls === 1) {
          return new Promise((resolve) => {
            resolveSlow = resolve
          })
        }
        return {
          ...diffFrame,
          diff: { ...diffFrame.diff, text: '@@ fresh v2 @@' },
        }
      }
      throw new Error(`unexpected request: ${payload.type}`)
    },
  }
  useAppStore.setState({ client: () => client as unknown as RpcClient })

  const slowOpen = useGitStore.getState().openFile('b.txt', false)
  // While diff #1 is still in flight, loadChanges invalidates and triggers diff #2.
  await useGitStore.getState().loadChanges()
  await new Promise((resolve) => setTimeout(resolve, 0))
  assert.equal(useGitStore.getState().diffFor(diffKey(null, 'b.txt', false))?.text, '@@ fresh v2 @@')

  // Now the slow stale v1 response finally resolves; it must be dropped.
  resolveSlow({
    ...diffFrame,
    diff: { ...diffFrame.diff, text: '@@ stale v1 @@' },
  })
  await slowOpen
  assert.equal(useGitStore.getState().diffFor(diffKey(null, 'b.txt', false))?.text, '@@ fresh v2 @@')
})

test('loadChanges clears selected file when it disappears from the change list', async () => {
  let includeB = true
  const client = {
    async send(payload: { type: string }) {
      if (payload.type === 'git_changes') {
        return {
          ...changesFrame,
          changes: {
            ...changesFrame.changes,
            files: includeB
              ? changesFrame.changes.files
              : changesFrame.changes.files.filter((file) => file.path !== 'b.txt'),
          },
        }
      }
      if (payload.type === 'git_diff') return diffFrame
      throw new Error(`unexpected request: ${payload.type}`)
    },
  }
  useAppStore.setState({ client: () => client as unknown as RpcClient })

  await useGitStore.getState().loadChanges()
  await useGitStore.getState().openFile('b.txt', false)
  assert.deepEqual(useGitStore.getState().selected, { kind: 'file', path: 'b.txt', staged: false })

  includeB = false
  await useGitStore.getState().loadChanges()
  assert.equal(useGitStore.getState().selected, null)
})

test('tool_execution_end from primary session or split pane refreshes git changes', async () => {
  mock.timers.enable({ apis: ['setTimeout'] })
  try {
    const calls = stubClient({ git_changes: changesFrame })
    useWorkPanelStore.setState({ open: true })
    useSessionStore.getState().setCurrent('/work/p/sessions/main.jsonl')

    const paneSession = '/work/p/sessions/pane.jsonl'
    const sink: PaneSink = {
      hasPane: (session) => session === paneSession,
      applyEvent: () => {},
      applyUsage: () => {},
      paneFailure: () => {},
      sessionEnded: () => {},
    }
    setPaneSink(sink)
    const handling: FrameHandling = {
      get: () => ({
        project: '/work/p',
        refreshStatus: async () => {},
        refreshSessions: async () => {},
      }),
      set: () => {},
    }

    // Tool finishing in a split pane does not grow primary useChatStore.nodes,
    // yet must still trigger a debounced git_changes refresh.
    handleFrame(
      {
        type: 'event',
        project: '/work/p',
        session: paneSession,
        event: { type: 'tool_execution_end', tool_call_id: 'c1', tool_name: 'edit_file' },
      },
      handling,
    )
    mock.timers.tick(500)
    await Promise.resolve()
    await Promise.resolve()
    assert.equal(calls.filter((kind) => kind === 'git_changes').length, 1)

    // Tool finishing in the primary session also refreshes even without node count growth.
    handleFrame(
      {
        type: 'event',
        project: '/work/p',
        session: '/work/p/sessions/main.jsonl',
        event: { type: 'tool_execution_end', tool_call_id: 'c2', tool_name: 'edit_file' },
      },
      handling,
    )
    mock.timers.tick(500)
    await Promise.resolve()
    await Promise.resolve()
    assert.equal(calls.filter((kind) => kind === 'git_changes').length, 2)
  } finally {
    setPaneSink(null)
    mock.timers.reset()
  }
})

test('stageFile, unstageFile, discardFile, and commitStaged send RPCs and refresh', async () => {
  const sent: Record<string, unknown>[] = []
  let bState: 'unstaged' | 'staged' = 'unstaged'
  const client = {
    async send(payload: Record<string, unknown>) {
      sent.push(payload)
      if (payload.type === 'git_stage' && payload.path === 'b.txt') bState = 'staged'
      if (payload.type === 'git_changes') {
        return {
          ...changesFrame,
          changes: {
            ...changesFrame.changes,
            files: [
              { path: 'a.txt', state: 'staged', plus: 2, minus: 0 },
              { path: 'b.txt', state: bState, plus: 1, minus: 0 },
              { path: 'new.txt', state: 'untracked', plus: null, minus: null },
            ],
          },
        }
      }
      if (payload.type === 'git_diff') return diffFrame
      if (payload.type === 'git_log') return logPage1
      if (payload.type === 'git_commit') {
        return { type: 'result', id: '', ok: true, hash: 'abc1234', subject: 'feat: test' }
      }
      return { type: 'result', id: '', ok: true }
    },
  }
  useAppStore.setState({ client: () => client as unknown as RpcClient })

  await useGitStore.getState().openFile('b.txt', false)
  assert.deepEqual(await useGitStore.getState().stageFile('b.txt'), { ok: true })
  // Staging the open file keeps it selected and follows its new staged state.
  assert.deepEqual(useGitStore.getState().selected, { kind: 'file', path: 'b.txt', staged: true })

  assert.deepEqual(await useGitStore.getState().unstageFile('a.txt'), { ok: true })
  assert.deepEqual(await useGitStore.getState().discardFile('new.txt', true), { ok: true })
  const committed = await useGitStore.getState().commitStaged('feat: test')
  assert.deepEqual(committed, { ok: true, hash: 'abc1234', subject: 'feat: test' })

  assert.deepEqual(
    sent.filter((p) => ['git_stage', 'git_unstage', 'git_discard', 'git_commit'].includes(String(p.type))),
    [
      { type: 'git_stage', path: 'b.txt' },
      { type: 'git_unstage', path: 'a.txt' },
      { type: 'git_discard', path: 'new.txt', untracked: true },
      { type: 'git_commit', message: 'feat: test' },
    ],
  )

  // Read-only worktree preview scope rejects all write mutations.
  useGitStore.setState({ scope: { path: '/work/wt', branch: 'feat' } })
  assert.equal((await useGitStore.getState().stageFile('b.txt')).ok, false)
  assert.equal((await useGitStore.getState().commitStaged('nope')).ok, false)
})

test('a stale loadChanges response cannot overwrite a newer refresh', async () => {
  let resolveSlow: (value: unknown) => void = () => {}
  let call = 0
  const client = {
    async send(payload: Record<string, unknown>) {
      if (payload.type !== 'git_changes') throw new Error(`unexpected ${String(payload.type)}`)
      call += 1
      if (call === 1) {
        return new Promise((resolve) => {
          resolveSlow = resolve
        })
      }
      return {
        type: 'result',
        id: '',
        ok: true,
        changes: { is_repo: true, branch: 'main', files: [], untracked_more: 0 },
      }
    },
  }
  useAppStore.setState({ client: () => client as unknown as RpcClient })

  const slow = useGitStore.getState().loadChanges()
  await useGitStore.getState().loadChanges()
  assert.deepEqual(useGitStore.getState().changes?.files, [])

  resolveSlow(changesFrame)
  await slow
  // The stale first poll was dropped and did not resurrect old files.
  assert.deepEqual(useGitStore.getState().changes?.files, [])
})
