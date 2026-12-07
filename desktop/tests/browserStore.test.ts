import assert from 'node:assert/strict'
import { beforeEach, describe, it } from 'node:test'
import { parseBrowserViewState, useBrowserStore } from '../src/state/browserStore.ts'
import { handleFrame } from '../src/state/frameRouter.ts'
import { useChatStore } from '../src/state/chatStore.ts'
import { useSessionStore, useWorkPanelStore } from '../src/state/stores.ts'

describe('browserStore & frameRouter short-circuit', () => {
  beforeEach(() => {
    useBrowserStore.getState().resetView()
    useBrowserStore.getState().resetRunAutoOpen()
    useWorkPanelStore.setState({ open: false, homeOpen: false, tabs: [], activeId: '' })
    useSessionStore.setState({ currentPath: '/sessions/a.jsonl' })
    useChatStore.getState().reset()
  })

  it('auto-opens once per run on starting/live and respects manual close until next run', () => {
    const store = useBrowserStore.getState()
    // Unavailable does NOT auto-open.
    store.applyStateEvent({ phase: 'unavailable', reason: '没找到 Chrome' }, { allowAutoOpen: true })
    assert.equal(useWorkPanelStore.getState().open, false)

    // Starting auto-opens and activates browser tab.
    store.applyStateEvent({ phase: 'starting' }, { allowAutoOpen: true })
    assert.equal(useWorkPanelStore.getState().open, true)
    assert.equal(useWorkPanelStore.getState().activeId, 'browser')

    // User closes browser tab -> subsequent live state in same run does NOT re-open.
    useWorkPanelStore.getState().closeTab('browser')
    useBrowserStore.getState().markUserClosedTab()
    useBrowserStore.getState().applyStateEvent(
      { phase: 'live', url: 'https://example.com/' },
      { allowAutoOpen: true },
    )
    assert.equal(useWorkPanelStore.getState().open, false)

    // Next run resets suppression.
    useBrowserStore.getState().resetRunAutoOpen()
    useBrowserStore.getState().applyStateEvent(
      { phase: 'live', url: 'https://example.com/' },
      { allowAutoOpen: true },
    )
    assert.equal(useWorkPanelStore.getState().open, true)
    assert.equal(useWorkPanelStore.getState().activeId, 'browser')
  })

  it('short-circuits browser frames before chatStore and ignores background sessions', () => {
    const handling = {
      get: () => ({
        project: '/proj/p',
        refreshStatus: async () => {},
        refreshSessions: async () => {},
      }),
      set: () => {},
    }

    // Background session state must be ignored.
    handleFrame(
      {
        type: 'event',
        project: '/proj/p',
        session: '/sessions/b.jsonl',
        event: { type: 'browser', kind: 'state', phase: 'live', url: 'https://bg.test/' },
      },
      handling,
    )
    assert.equal(useBrowserStore.getState().view.phase, 'off')
    assert.equal(useWorkPanelStore.getState().open, false)

    // Current session frame event must NOT touch chatStore or browserStore.
    handleFrame(
      {
        type: 'event',
        project: '/proj/p',
        session: '/sessions/a.jsonl',
        event: {
          type: 'browser',
          kind: 'frame',
          seq: 1,
          width: 1280,
          height: 800,
          data: 'AAAA',
        },
      },
      handling,
    )
    assert.equal(useChatStore.getState().nodes.length, 0)

    // Current session state event updates store and opens panel.
    handleFrame(
      {
        type: 'event',
        project: '/proj/p',
        session: '/sessions/a.jsonl',
        event: {
          type: 'browser',
          kind: 'state',
          phase: 'live',
          url: 'https://example.com/',
          takeover: true,
          waiting_calls: 1,
        },
      },
      handling,
    )
    const parsed = parseBrowserViewState({
      phase: 'live',
      url: 'https://example.com/',
      takeover: true,
      waiting_calls: 1,
    })
    assert.deepEqual(useBrowserStore.getState().view, parsed)
    assert.equal(useWorkPanelStore.getState().activeId, 'browser')
  })
})
