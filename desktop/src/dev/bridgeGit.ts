/** The scripted bridge's git domain: changes, diff, log, show, and worktree
 * answers over the review panel's fixtures. */

import type { BridgeHandler } from './bridgeTypes.ts'

const handleGitChanges: BridgeHandler = (ctx, payload) => ({
  type: 'result',
  id: payload.id,
  ok: true,
  changes:
    (typeof payload.worktree === 'string'
      ? ctx.state.gitChangesByWorktree?.[payload.worktree]
      : undefined) ??
    ctx.state.gitChanges ??
    ({
      is_repo: true,
      branch: 'main',
      files: [
        { path: 'zenagent/app/git.py', state: 'staged', plus: 2, minus: 0 },
        { path: 'desktop/src/ui/rightbar/ReviewPanel.tsx', state: 'unstaged', plus: 4, minus: 1 },
        { path: 'desktop/src/ui/rightbar/gitReview.ts', state: 'untracked', plus: null, minus: null },
      ],
      untracked_more: 0,
    } as Record<string, unknown>),
})

const handleGitDiff: BridgeHandler = (ctx, payload) => ({
  type: 'result',
  id: payload.id,
  ok: true,
  diff:
    ctx.state.gitDiff ??
    ({
      text: '@@ -1,2 +1,3 @@\n context\n-old line\n+new line\n+added\n',
      binary: false,
      truncated: false,
      missing: false,
    } as Record<string, unknown>),
})

const handleGitLog: BridgeHandler = (ctx, payload) => ({
  type: 'result',
  id: payload.id,
  ok: true,
  log: {
    commits: ctx.state.gitLog ?? [
      { hash: 'ccccccc4', short: 'ccccccc', parents: ['bbbbbbb3', 'aaaaaaa2'], subject: 'merge feature', author: 'Justin', timestamp: 1763200000, refs: ['main'] },
      { hash: 'bbbbbbb3', short: 'bbbbbbb', parents: ['aaaaaaa2'], subject: 'side work', author: 'Justin', timestamp: 1763100000, refs: [] },
      { hash: 'aaaaaaa2', short: 'aaaaaaa', parents: [], subject: 'initial', author: 'Justin', timestamp: 1763000000, refs: [] },
    ],
  },
})

const handleGitShow: BridgeHandler = (ctx, payload) => ({
  type: 'result',
  id: payload.id,
  ok: true,
  show:
    ctx.state.gitShow ?? {
      found: true,
      short: 'ccccccc',
      subject: 'merge feature',
      files: [
        { path: 'src/changed.ts', additions: 2, removals: 1, diff: '@@ -1,2 +1,3 @@\n keep\n-old\n+new\n+added\n' },
      ],
    },
})

const handleGitWorktrees: BridgeHandler = (ctx, payload) => ({
  type: 'result',
  id: payload.id,
  ok: true,
  worktree: ctx.state.worktrees ?? {
    root: '/work/p',
    is_repo: true,
    is_worktree: false,
    main: '/work/p',
    branch: 'main',
    worktrees: [
      {
        path: '/work/p',
        head: 'abc12345',
        branch: 'main',
        timestamp: 1763200000,
        bare: false,
        detached: false,
        current: true,
      },
    ],
    status: { branch: 'main', staged: 0, dirty: 0, untracked: 0, clean: true },
  },
})

export const gitHandlers: Record<string, BridgeHandler> = {
  git_changes: handleGitChanges,
  git_diff: handleGitDiff,
  git_log: handleGitLog,
  git_show: handleGitShow,
  git_worktrees: handleGitWorktrees,
}
