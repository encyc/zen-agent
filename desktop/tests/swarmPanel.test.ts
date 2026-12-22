/** SwarmPanel view helpers, @mention autocomplete & HTML highlighting,
 * Swarm i18n parity, and ApprovalPanel Swarm member badge extraction. */

import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { en, zh } from '../src/i18n/messages.ts'
import { swarmEn, swarmZh } from '../src/i18n/messages-swarm.ts'
import type { SwarmMemberRecord } from '../src/rpc/types.ts'
import { swarmApprovalMember } from '../src/ui/approval/approvalPreview.ts'
import { buildSwarmGraph, computeFitScale } from '../src/ui/rightbar/swarmGraphLayout.ts'
import {
  activeMemberCounts,
  classifyBoardMessage,
  extractAtMentionQuery,
  filterBoardMessages,
  filterMentionCandidates,
  formatBoardTime,
  highlightMentionsInHtml,
  insertMention,
  memberDotState,
  shortModelName,
  summarizeBoardMessage,
} from '../src/ui/rightbar/swarmViewHelpers.ts'

function member(name: string, state: SwarmMemberRecord['state'] = 'working'): SwarmMemberRecord {
  return {
    name,
    owner: 'coordinator',
    model: 'anthropic/claude-sonnet-4',
    workspace: 'share',
    state,
    worktree_path: '',
    branch: '',
    base_sha: '',
    depth: 1,
    parked_since: 0,
    mentions_only: true,
    last_post_seq: 0,
    created_at: 0,
    updated_at: 0,
    forked_from: '',
    brief_seq: 0,
  }
}

describe('SwarmPanel view helpers', () => {
  it('maps member states to StateDot tones and computes active counts', () => {
    assert.equal(memberDotState('working'), 'running')
    assert.equal(memberDotState('waiting'), 'idle')
    assert.equal(memberDotState('stopped'), 'warning')
    assert.equal(memberDotState('killed'), 'error')

    const counts = activeMemberCounts([
      member('backend', 'working'),
      member('frontend', 'waiting'),
      member('docs', 'stopped'),
      member('old', 'killed'),
    ])
    assert.deepEqual(counts, { total: 4, alive: 3, working: 1 })
    assert.equal(shortModelName('anthropic/claude-sonnet-4'), 'claude-sonnet-4')
    assert.equal(shortModelName('gpt-5'), 'gpt-5')
  })

  it('detects @mention query at cursor, filters candidates, and inserts mention cleanly', () => {
    assert.deepEqual(extractAtMentionQuery('hello @back', 11), { start: 6, query: 'back' })
    assert.deepEqual(extractAtMentionQuery('@', 1), { start: 0, query: '' })
    assert.equal(extractAtMentionQuery('email@domain.com', 16), null)

    const members = [
      member('backend', 'working'),
      member('frontend', 'waiting'),
      member('dead', 'killed'),
    ]
    assert.deepEqual(filterMentionCandidates(members, ''), ['all', 'coordinator', 'backend', 'frontend'])
    assert.deepEqual(filterMentionCandidates(members, 'back'), ['backend'])
    assert.deepEqual(filterMentionCandidates(members, 'al'), ['all'])

    const inserted = insertMention('please @ba check', 10, { start: 7, query: 'ba' }, 'backend')
    assert.deepEqual(inserted, { text: 'please @backend  check', cursor: 16 })
  })

  it('highlights @mentions in rendered HTML while skipping code and pre blocks', () => {
    const html =
      '<p>Hi @backend and @all, see <code>@pytest.fixture</code></p><pre><code>@backend</code></pre>'
    const highlighted = highlightMentionsInHtml(html, ['backend', 'all'])
    assert.ok(highlighted.includes('<span class="swarm-mention">@backend</span>'))
    assert.ok(highlighted.includes('<span class="swarm-mention">@all</span>'))
    assert.ok(highlighted.includes('<code>@pytest.fixture</code>'))
    assert.ok(highlighted.includes('<pre><code>@backend</code></pre>'))
  })

  it('extracts Swarm member badge name from approval agentId', () => {
    assert.equal(swarmApprovalMember('swarm:backend'), 'backend')
    assert.equal(swarmApprovalMember('swarm:ui-1'), 'ui-1')
    assert.equal(swarmApprovalMember('swarm:'), null)
    assert.equal(swarmApprovalMember('subagent:abc'), null)
    assert.equal(swarmApprovalMember(null), null)
    assert.equal(swarmApprovalMember(undefined), null)
  })

  it('classifies board cards, builds clean collapsed summaries, and formats timestamps', () => {
    assert.equal(classifyBoardMessage({ kind: 'brief', text: '@backend own auth' }), 'brief')
    assert.equal(classifyBoardMessage({ kind: 'error', text: 'boom' }), 'error')
    assert.equal(classifyBoardMessage({ kind: 'system', text: 'killed backend' }), 'system')
    assert.equal(
      classifyBoardMessage({ kind: 'message', text: '@coordinator [done] all tests pass' }),
      'done',
    )
    assert.equal(
      classifyBoardMessage({ kind: 'message', text: '@verifier please check #4' }),
      'message',
    )

    assert.equal(
      summarizeBoardMessage('@coordinator [done] **Auth refactor** passed `pytest`.\nDetails below'),
      'Auth refactor passed pytest. Details below',
    )
    assert.equal(summarizeBoardMessage('```py\nprint(1)\n```\nFixed bug'), '[code] Fixed bug')
    const truncated = summarizeBoardMessage('a'.repeat(150), 20)
    assert.equal(truncated.length, 20)
    assert.ok(truncated.endsWith('…'))

    assert.equal(formatBoardTime(0), '')
    assert.match(formatBoardTime(1734744000), /^\d{2}:\d{2}$/)

    const sample = [
      { seq: 1, ts: 1, author: 'coordinator', text: '@backend own auth', mentions: ['backend'], kind: 'brief' as const },
      { seq: 2, ts: 2, author: 'backend', text: '@coordinator [done] fixed', mentions: ['coordinator'], kind: 'message' as const },
      { seq: 3, ts: 3, author: 'tests', text: 'boom', mentions: [], kind: 'error' as const },
    ]
    assert.equal(filterBoardMessages(sample, 'all').length, 3)
    assert.deepEqual(
      filterBoardMessages(sample, 'done').map((m) => m.seq),
      [2],
    )
    assert.deepEqual(
      filterBoardMessages(sample, 'error').map((m) => m.seq),
      [3],
    )
  })

  it('builds a layered Swarm topology graph with rich headlines, active handoffs, and fit scale', () => {
    const helper: SwarmMemberRecord = { ...member('helper-a', 'waiting'), owner: 'backend', depth: 2 }
    const members = [member('backend', 'working'), member('verifier', 'waiting'), helper]
    const msgs = [
      { seq: 1, ts: 1, author: 'coordinator', text: '@backend build auth', mentions: ['backend'], kind: 'brief' as const },
      { seq: 2, ts: 2, author: 'backend', text: '@verifier check #1', mentions: ['verifier'], kind: 'message' as const },
      { seq: 3, ts: 3, author: 'backend', text: '@verifier [done] ready', mentions: ['verifier'], kind: 'message' as const },
      { seq: 4, ts: 4, author: 'verifier', text: '@coordinator [done] LGTM', mentions: ['coordinator'], kind: 'message' as const },
    ]
    const graph = buildSwarmGraph(members, msgs, true, 2)
    assert.equal(graph.nodes.length, 4)
    const coord = graph.nodes.find((n) => n.id === 'coordinator')
    const back = graph.nodes.find((n) => n.id === 'backend')
    const h = graph.nodes.find((n) => n.id === 'helper-a')
    assert.ok(coord && back && h)
    assert.ok(coord.y < back.y && back.y < h.y)
    assert.equal(back.hasDone, true)
    assert.equal(back.briefSummary, 'build auth')
    assert.equal(back.headline, 'ready')

    const spawnEdges = graph.edges.filter((e) => e.kind === 'spawn')
    assert.equal(spawnEdges.length, 3)
    const coordToBack = graph.edges.find(
      (e) => e.kind === 'handoff' && e.from === 'coordinator' && e.to === 'backend',
    )
    assert.ok(coordToBack)
    assert.equal(coordToBack.active, true)

    const backToVerifier = graph.edges.find(
      (e) => e.kind === 'handoff' && e.from === 'backend' && e.to === 'verifier',
    )
    assert.ok(backToVerifier)
    assert.equal(backToVerifier.count, 2)
    assert.deepEqual(backToVerifier.messageSeqs, [2, 3])
    assert.equal(backToVerifier.hasDone, true)

    assert.equal(computeFitScale(400, 300, 800, 600), 1)
    assert.ok(computeFitScale(800, 600, 400, 300) >= 0.45)
  })

  it('ships symmetric zh/en Swarm i18n keys wired into the main catalog', () => {
    assert.deepEqual(Object.keys(swarmZh).sort(), Object.keys(swarmEn).sort())
    for (const key of Object.keys(swarmZh)) {
      assert.ok(key in zh, `missing ${key} in zh`)
      assert.ok(key in en, `missing ${key} in en`)
    }
  })
})
