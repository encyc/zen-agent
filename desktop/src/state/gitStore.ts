/** Git tab state: the changes list and the per-file diff detail.
 *
 * `loadChanges` is polled (mounted, manual, 500ms after transcript growth, and
 * 500ms after tool completions across the primary session or open split panes
 * while the work panel is open); per-file diffs are cached per scope+path+stage
 * key and invalidated whenever that scope reloads `loadChanges`. A failed
 * refresh keeps the last payload and flags `failed`, so the panel can offer
 * retry over stale data instead of flashing empty.
 */

import { create } from 'zustand'
import { useAppStore } from './appStore.ts'
import { useChatStore } from './chatStore.ts'
import { onToolExecutionEnd } from './frameRouter.ts'
import { useWorkPanelStore } from './stores.ts'
import type { GitChangesPayload, GitChangesResult, GitCommit, GitDiffPayload, GitDiffResult, GitLogResult, GitShowPayload, GitShowResult } from '../rpc/types.ts'
import { mergeCommits } from '../shared/lanes.ts'

const REQUEST_TIMEOUT_MS = 8000
const COMMIT_TIMEOUT_MS = 65_000
const REFRESH_DEBOUNCE_MS = 500
const LOG_PAGE_SIZE = 100

export type GitWriteResult = { ok: true } | { ok: false; error: string | null }
export type GitCommitResult =
  | { ok: true; hash: string; subject: string }
  | { ok: false; error: string | null }

function errorMessage(err: unknown): string | null {
  if (err instanceof Error && err.message.trim() !== '') return err.message.trim()
  return null
}

export interface GitSelection {
  kind: 'file'
  path: string
  staged: boolean
}

export interface GitCommitSelection {
  kind: 'commit'
  hash: string
}

/** A read-only preview of another linked worktree. `null` means the project
 * root the runtime is serving: the normal review surface. */
export interface GitScope {
  path: string
  branch: string
}

/** One diff cache key: the same path means different content per worktree. */
export function diffKey(scope: GitScope | null, path: string, staged: boolean): string {
  return `${scope?.path ?? ''}:${path}:${staged ? 's' : 'w'}`
}

/** Monotonic generation bumped on every cache invalidation or clear so a
 * slow in-flight `git_diff` response can never overwrite fresher cache state. */
let diffGeneration = 0

/** Monotonic sequence for `loadChanges` so an older background poll cannot
 * overwrite fresher state after a write op or scope change. */
let changesSeq = 0

function invalidateScopeDiffs(scope: GitScope | null): void {
  diffGeneration += 1
  const prefix = `${scope?.path ?? ''}:`
  for (const key of [...diffCache.keys()]) {
    if (key.startsWith(prefix)) diffCache.delete(key)
  }
}

function sameScope(a: GitScope | null, b: GitScope | null): boolean {
  return (a?.path ?? null) === (b?.path ?? null)
}

interface GitState {
  changes: GitChangesPayload | null
  selected: GitSelection | GitCommitSelection | null
  scope: GitScope | null
  failed: boolean
  mutating: boolean
  /** The graph page: accumulated commits (paged appends, keyed refreshes). */
  log: GitCommit[] | null
  hasMoreLog: boolean
  setScope(scope: GitScope | null): void
  loadChanges(): Promise<void>
  loadLog(): Promise<void>
  loadMoreLog(): Promise<void>
  openFile(path: string, staged: boolean): Promise<void>
  openCommit(hash: string): Promise<void>
  stageFile(path: string): Promise<GitWriteResult>
  unstageFile(path: string): Promise<GitWriteResult>
  discardFile(path: string, untracked: boolean): Promise<GitWriteResult>
  commitStaged(message: string): Promise<GitCommitResult>
  diffFor(key: string): GitDiffPayload | null
  showFor(hash: string): GitShowPayload | null
  clear(): void
}

/** Keyed by scope + `path:('s'|'w')` — staged/unstaged views differ, and so
 * does the same path in two worktrees. */
const diffCache = new Map<string, GitDiffPayload>()

/** Commit shows, keyed by the hash the graph asked for. */
const showCache = new Map<string, GitShowPayload>()

/** Where the next graph page starts: the accumulated length. */
let logSkip = 0

/** One tail page at a time: the scroll handler and the sentinel both fire at
 * the bottom, and two concurrent pages would advance `logSkip` twice (the
 * reader silently loses a page). */
let loadingMore = false

export const useGitStore = create<GitState>((set, get) => ({
  changes: null,
  selected: null,
  scope: null,
  failed: false,
  mutating: false,
  log: null,
  hasMoreLog: true,

  setScope: (scope) => {
    changesSeq += 1
    set({ scope, selected: null })
    // The scoped working tree's list is a different question; reload it now
    // rather than letting a stale list sit under the preview banner.
    void get().loadChanges()
  },

  loadChanges: async () => {
    const scope = get().scope
    const seq = ++changesSeq
    try {
      const result = await useAppStore
        .getState()
        .client()
        .send<GitChangesResult>(
          { type: 'git_changes', ...(scope ? { worktree: scope.path } : {}) },
          REQUEST_TIMEOUT_MS,
        )
      if (result.ok !== true) throw new Error('git_changes failed')
      if (seq !== changesSeq || !sameScope(get().scope, scope)) return
      invalidateScopeDiffs(scope)
      const selected = get().selected
      const selectedFile = selected?.kind === 'file' ? selected : null
      let nextSelected = selected
      let reloadFile: GitSelection | null = null
      if (selectedFile !== null) {
        const exact = result.changes.files.find(
          (file) =>
            file.path === selectedFile.path &&
            (selectedFile.staged ? file.state === 'staged' : file.state !== 'staged'),
        )
        if (exact !== undefined) {
          reloadFile = selectedFile
        } else {
          // A file that moved between staged/unstaged keeps its detail pane open
          // and follows its new side instead of kicking the reviewer back to empty.
          const moved = result.changes.files.find((file) => file.path === selectedFile.path)
          if (moved !== undefined) {
            const followed: GitSelection = {
              kind: 'file',
              path: moved.path,
              staged: moved.state === 'staged',
            }
            nextSelected = followed
            reloadFile = followed
          } else {
            nextSelected = null
          }
        }
      }
      set({
        changes: result.changes,
        selected: nextSelected,
        failed: false,
      })
      if (reloadFile !== null) {
        void get().openFile(reloadFile.path, reloadFile.staged)
      }
    } catch {
      if (seq !== changesSeq || !sameScope(get().scope, scope)) return
      set({ failed: true })
    }
  },

  loadLog: async () => {
    try {
      const result = await useAppStore
        .getState()
        .client()
        .send<GitLogResult>({ type: 'git_log', limit: LOG_PAGE_SIZE, skip: 0 }, REQUEST_TIMEOUT_MS)
      if (result.ok !== true) throw new Error('git_log failed')
      logSkip = result.log.commits.length
      set((state) => ({
        // A keyed merge: new commits go in front, an already-loaded tail
        // (paged before the refresh) keeps its order.
        log: state.log === null ? result.log.commits : mergeCommits(state.log, result.log.commits),
        hasMoreLog: true,
        failed: false,
      }))
    } catch {
      set({ failed: true })
    }
  },

  loadMoreLog: async () => {
    if (loadingMore) return
    const { log, hasMoreLog } = get()
    if (log === null || !hasMoreLog) return
    loadingMore = true
    const skip = logSkip
    try {
      const result = await useAppStore
        .getState()
        .client()
        .send<GitLogResult>(
          { type: 'git_log', limit: LOG_PAGE_SIZE, skip },
          REQUEST_TIMEOUT_MS,
        )
      if (result.ok !== true) throw new Error('git_log failed')
      // A refresh that re-keyed the head while this page was in flight moved
      // the cursor; its merge wins and this stale page is dropped.
      if (logSkip !== skip) return
      const known = new Set(log.map((commit) => commit.hash))
      const fresh = result.log.commits.filter((commit) => !known.has(commit.hash))
      logSkip += result.log.commits.length
      set({
        log: [...log, ...fresh],
        // A short page (or an empty one) ends the history.
        hasMoreLog: result.log.commits.length >= LOG_PAGE_SIZE,
      })
    } catch {
      set({ failed: true })
    } finally {
      loadingMore = false
    }
  },

  openCommit: async (hash) => {
    set({ selected: { kind: 'commit', hash } })
    if (showCache.has(hash)) return
    try {
      const result = await useAppStore
        .getState()
        .client()
        .send<GitShowResult>({ type: 'git_show', commit: hash }, REQUEST_TIMEOUT_MS)
      if (result.ok !== true) throw new Error('git_show failed')
      showCache.set(hash, result.show)
      const current = get().selected
      if (current?.kind === 'commit' && current.hash === hash) {
        set({ selected: { kind: 'commit', hash } })
      }
    } catch {
      // Uncached: the detail view keeps its loading affordance.
    }
  },

  showFor: (hash) => showCache.get(hash) ?? null,

  openFile: async (path, staged) => {
    const selection: GitSelection = { kind: 'file', path, staged }
    set({ selected: selection })
    const scope = get().scope
    const key = diffKey(scope, path, staged)
    if (diffCache.has(key)) return
    const gen = diffGeneration
    try {
      const result = await useAppStore
        .getState()
        .client()
        .send<GitDiffResult>(
          { type: 'git_diff', path, staged, ...(scope ? { worktree: scope.path } : {}) },
          REQUEST_TIMEOUT_MS,
        )
      if (result.ok !== true) throw new Error('git_diff failed')
      if (gen !== diffGeneration || !sameScope(get().scope, scope)) return
      diffCache.set(key, result.diff)
      if (get().selected === selection) set({ selected: { ...selection } })
    } catch {
      // Uncached: the detail view keeps its loading/retire affordance.
    }
  },

  diffFor: (key) => diffCache.get(key) ?? null,

  stageFile: async (path) => {
    if (get().scope !== null || get().mutating) return { ok: false, error: null }
    set({ mutating: true })
    try {
      const result = await useAppStore
        .getState()
        .client()
        .send<{ ok?: boolean; message?: string }>({ type: 'git_stage', path }, REQUEST_TIMEOUT_MS)
      if (result.ok !== true) return { ok: false, error: result.message ?? null }
      const sel = get().selected
      if (sel?.kind === 'file' && sel.path === path && !sel.staged) {
        set({ selected: { kind: 'file', path, staged: true } })
      }
      await get().loadChanges()
      return { ok: true }
    } catch (err) {
      return { ok: false, error: errorMessage(err) }
    } finally {
      set({ mutating: false })
    }
  },

  unstageFile: async (path) => {
    if (get().scope !== null || get().mutating) return { ok: false, error: null }
    set({ mutating: true })
    try {
      const result = await useAppStore
        .getState()
        .client()
        .send<{ ok?: boolean; message?: string }>({ type: 'git_unstage', path }, REQUEST_TIMEOUT_MS)
      if (result.ok !== true) return { ok: false, error: result.message ?? null }
      const sel = get().selected
      if (sel?.kind === 'file' && sel.path === path && sel.staged) {
        set({ selected: { kind: 'file', path, staged: false } })
      }
      await get().loadChanges()
      return { ok: true }
    } catch (err) {
      return { ok: false, error: errorMessage(err) }
    } finally {
      set({ mutating: false })
    }
  },

  discardFile: async (path, untracked) => {
    if (get().scope !== null || get().mutating) return { ok: false, error: null }
    set({ mutating: true })
    try {
      const result = await useAppStore
        .getState()
        .client()
        .send<{ ok?: boolean; message?: string }>(
          { type: 'git_discard', path, untracked },
          REQUEST_TIMEOUT_MS,
        )
      if (result.ok !== true) return { ok: false, error: result.message ?? null }
      await get().loadChanges()
      return { ok: true }
    } catch (err) {
      return { ok: false, error: errorMessage(err) }
    } finally {
      set({ mutating: false })
    }
  },

  commitStaged: async (message) => {
    if (get().scope !== null || get().mutating) return { ok: false, error: null }
    const trimmed = message.trim()
    if (trimmed === '') return { ok: false, error: null }
    set({ mutating: true })
    try {
      const result = await useAppStore
        .getState()
        .client()
        .send<{ ok?: boolean; hash?: string; subject?: string; message?: string }>(
          { type: 'git_commit', message: trimmed },
          COMMIT_TIMEOUT_MS,
        )
      if (result.ok !== true) return { ok: false, error: result.message ?? null }
      await Promise.all([get().loadChanges(), get().loadLog()])
      return {
        ok: true,
        hash: result.hash ?? '',
        subject: result.subject ?? trimmed.split('\n')[0],
      }
    } catch (err) {
      return { ok: false, error: errorMessage(err) }
    } finally {
      set({ mutating: false })
    }
  },

  clear: () => {
    if (refreshTimer !== null) {
      clearTimeout(refreshTimer)
      refreshTimer = null
    }
    changesSeq += 1
    diffGeneration += 1
    diffCache.clear()
    showCache.clear()
    logSkip = 0
    set({
      changes: null,
      selected: null,
      scope: null,
      failed: false,
      mutating: false,
      log: null,
      hasMoreLog: true,
    })
  },
}))

let refreshTimer: ReturnType<typeof setTimeout> | null = null

function scheduleGitRefresh(): void {
  if (!useWorkPanelStore.getState().open) return
  if (refreshTimer !== null) clearTimeout(refreshTimer)
  refreshTimer = setTimeout(() => {
    refreshTimer = null
    if (!useWorkPanelStore.getState().open) return
    const git = useGitStore.getState()
    void git.loadChanges()
    if (git.log !== null) void git.loadLog()
  }, REFRESH_DEBOUNCE_MS)
}

/** Agent tool calls append transcript nodes; while the work panel is open a
 * burst of growth collapses into one delayed refresh. */
useChatStore.subscribe((state, prev) => {
  if (state.nodes.length === prev.nodes.length) return
  scheduleGitRefresh()
})

/** Tool completions in either the primary session or any open split pane
 * refresh the work panel even when the primary transcript length is unchanged. */
onToolExecutionEnd(scheduleGitRefresh)
