/** SwarmPanel view helpers, @mention autocomplete & HTML highlighting,
 * Swarm i18n parity, and ApprovalPanel Swarm member badge extraction. */

import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { en, zh } from '../src/i18n/messages.ts'
import { swarmEn, swarmZh } from '../src/i18n/messages-swarm.ts'
import type { SwarmMemberRecord } from '../src/rpc/types.ts'
import { swarmApprovalMember } from '../src/ui/approval/approvalPreview.ts'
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

  it('ships symmetric zh/en Swarm i18n keys wired into the main catalog', () => {
    assert.deepEqual(Object.keys(swarmZh).sort(), Object.keys(swarmEn).sort())
    for (const key of Object.keys(swarmZh)) {
      assert.ok(key in zh, `missing ${key} in zh`)
      assert.ok(key in en, `missing ${key} in en`)
    }
  })
})
