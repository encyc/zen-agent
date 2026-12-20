/** Pure-helper workflow tests for the Desktop Bot Workbench drawers:
 * (a) Editor secret-before-save flow & canonical BotSpec payload
 * (b) Directory importer mode="llm" and mode="fallback" drafts, selection, shared skills & apply payload
 * (c) Approval drawer state, busy disabling, and resolution handling
 * Run with `node --test tests/botWorkbench.test.ts`. */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  approvalDrawerState,
  approvalMinutesLeft,
  approvalRiskKey,
  approvalSourceLabel,
  buildApplyImportPayload,
  buildCanonicalBotSpec,
  controlFromTriggerSchedule,
  createBotEditorForm,
  initImportDraftSelections,
  saveBotEditorFlow,
  toggleImportDraftSelected,
  toggleImportDraftSharedSkill,
  triggerScheduleString,
  updateImportDraftField,
  type BotEditorForm,
} from '../src/ui/bot/botDrawerHelpers.ts'
import type {
  BotApprovalTicket,
  BotImportScanResult,
  BotSummary,
} from '../src/state/botStore.ts'
import { emptyControl } from '../src/state/scheduleControl.ts'

test('editor save flow calls setSecret before saveBot and never leaks plaintext secret', async () => {
  const calls: Array<{ op: string; arg: unknown }> = []
  const secretValue = 'super-secret-feishu-token-999'

  const form: BotEditorForm = {
    id: 'ops-bot',
    name: 'Ops Bot',
    description: 'Handles deployments',
    enabled: true,
    workspace_root: '/tmp/repo',
    model: 'gpt-4.1',
    system_prompt: 'You are an ops assistant.',
    skills_enabled: true,
    skills_allow_text: 'deploy, rollback',
    extra_skill_dirs_text: '/tmp/extra-skills',
    permission_mode: 'ask',
    triggers: [
      {
        id: 'daily-check',
        schedule: '0 9 * * *',
        prompt: 'Check service health',
        enabled: true,
        unattended_policy: 'read_only',
        deliver_channel_id: 'feishu-main',
        deliver_target_id: 'oc_123',
        control: { ...emptyControl(), kind: 'daily', at: '09:00' },
      },
    ],
    channels: [
      {
        id: 'feishu-main',
        type: 'feishu',
        transport: 'websocket',
        credentials_ref: '',
        secret_key: 'feishu_ops_secret',
        secret_value: secretValue,
      },
    ],
  }

  const res = await saveBotEditorFlow(form, {
    async setSecret(key, value) {
      calls.push({ op: 'secrets.set', arg: { key, value } })
      return `secret://${key}`
    },
    async saveBot(spec) {
      calls.push({ op: 'bots.save', arg: spec })
      return { id: 'ops-bot', name: 'Ops Bot', enabled: true, spec }
    },
  })

  assert.equal(res.ok, true)
  assert.equal(calls.length, 2)
  assert.equal(calls[0]?.op, 'secrets.set')
  assert.equal(calls[1]?.op, 'bots.save')

  const savedSpec = calls[1]?.arg as Record<string, unknown>
  assert.equal(savedSpec.kind, 'BotSpec')
  const serialized = JSON.stringify(savedSpec)
  assert.equal(serialized.includes(secretValue), false, 'plaintext secret must never appear in bots.save payload')

  const meta = savedSpec.metadata as Record<string, unknown>
  assert.equal(meta.id, 'ops-bot')
  assert.equal(meta.name, 'Ops Bot')
  assert.equal(meta.enabled, true)

  const runtime = savedSpec.runtime as Record<string, unknown>
  assert.equal(runtime.model, 'gpt-4.1')
  assert.equal(runtime.system_prompt, 'You are an ops assistant.')

  const ws = savedSpec.workspace as Record<string, unknown>
  assert.equal(ws.root, '/tmp/repo')

  const caps = savedSpec.capabilities as Record<string, unknown>
  assert.equal(caps.read_only, false)
  const skills = caps.skills as Record<string, unknown>
  assert.equal(skills.enabled, true)
  assert.deepEqual(skills.allow, ['deploy', 'rollback'])
  assert.deepEqual(skills.extra_dirs, ['/tmp/extra-skills'])

  const interaction = savedSpec.interaction as Record<string, unknown>
  const approval = interaction.approval as Record<string, unknown>
  assert.equal(approval.mode, 'ask')

  const triggers = savedSpec.triggers as Record<string, unknown>[]
  assert.equal(triggers.length, 1)
  assert.equal(triggers[0]?.schedule, '0 9 * * *')
  assert.equal(triggers[0]?.unattended_policy, 'read_only')

  const channels = savedSpec.channels as Record<string, unknown>[]
  assert.equal(channels.length, 1)
  assert.equal(channels[0]?.credentials_ref, 'secret://feishu_ops_secret')
  assert.equal('secret_value' in (channels[0] ?? {}), false)
})

test('editor save flow aborts without calling saveBot if setSecret fails', async () => {
  let saveCalled = false
  const form = createBotEditorForm()
  form.id = 'dt-bot'
  form.name = 'DingTalk Bot'
  form.channels = [
    {
      id: 'dt-1',
      type: 'dingtalk',
      transport: 'stream',
      credentials_ref: '',
      secret_key: 'dt_secret',
      secret_value: 'plain-secret-must-not-save',
    },
  ]

  const res = await saveBotEditorFlow(form, {
    async setSecret() {
      return null
    },
    async saveBot() {
      saveCalled = true
      return null
    },
  })

  assert.equal(res.ok, false)
  assert.equal(saveCalled, false)
})

test('buildCanonicalBotSpec maps read_only mode and auto approval mode cleanly', () => {
  const existingBot: BotSummary = {
    id: 'ro-bot',
    name: 'RO Bot',
    enabled: true,
    spec: {
      apiVersion: 'zenbot/v1',
      kind: 'BotSpec',
      metadata: { id: 'ro-bot', name: 'RO Bot', tenant_id: 't1', project_id: 'p1', version: 2, enabled: true, description: 'Read only' },
      runtime: { model: 'claude-sonnet', system_prompt: 'Analyze' },
      workspace: { root: '/work' },
      capabilities: { read_only: true, skills: { enabled: true, allow: ['audit'], extra_dirs: [] } },
      interaction: { approval: { mode: 'ask', timeout_sec: 300 } },
      channels: [],
      triggers: [],
    },
  }

  const form = createBotEditorForm(existingBot)
  assert.equal(form.permission_mode, 'read_only')

  const specRo = buildCanonicalBotSpec(form, {}, existingBot.spec)
  assert.equal((specRo.capabilities as Record<string, unknown>).read_only, true)
  assert.equal(((specRo.metadata as Record<string, unknown>).tenant_id), 't1')

  form.permission_mode = 'auto'
  const specAuto = buildCanonicalBotSpec(form, {}, existingBot.spec)
  assert.equal((specAuto.capabilities as Record<string, unknown>).read_only, false)
  assert.equal(
    ((specAuto.interaction as Record<string, unknown>).approval as Record<string, unknown>).mode,
    'auto',
  )
})

test('importer handles mode="llm" and mode="fallback", toggles selection/shared skills, and builds apply payload', () => {
  const llmScan: BotImportScanResult = {
    directory: '/tmp/skills',
    mode: 'llm',
    shared_skills: ['git-notes', 'logger'],
    skills: [
      { name: 'review', description: 'Code review', skill_dir: '/tmp/skills/review', file_path: '/tmp/skills/review/SKILL.md' },
      { name: 'deploy', description: 'Deploy svc', skill_dir: '/tmp/skills/deploy', file_path: '/tmp/skills/deploy/SKILL.md' },
      { name: 'git-notes', description: 'Git notes', skill_dir: '/tmp/skills/git-notes', file_path: '/tmp/skills/git-notes/SKILL.md' },
    ],
    drafts: [
      {
        id: 'reviewer',
        name: 'Reviewer',
        description: 'Reviews PRs',
        system_prompt: 'Review carefully.',
        skills_allow: ['review'],
        extra_skill_dirs: ['/tmp/skills'],
        workspace_root: '/tmp/skills',
        read_only: true,
      },
      {
        id: 'deployer',
        name: 'Deployer',
        description: 'Deploys services',
        system_prompt: 'Deploy safely.',
        skills_allow: ['deploy'],
        extra_skill_dirs: ['/tmp/skills'],
        workspace_root: '/tmp/skills',
        read_only: true,
      },
    ],
  }

  let items = initImportDraftSelections(llmScan)
  assert.equal(items.length, 2)
  assert.deepEqual(items[0]?.sharedSkills, ['git-notes', 'logger'])

  // Deselect deployer, toggle off 'logger' on reviewer, edit reviewer name
  items = toggleImportDraftSelected(items, 1)
  items = toggleImportDraftSharedSkill(items, 0, 'logger')
  items = updateImportDraftField(items, 0, { name: 'Senior Reviewer', description: 'Strict PR reviewer' })

  const payload = buildApplyImportPayload(items)
  assert.equal(payload.length, 1)
  assert.equal(payload[0]?.id, 'reviewer')
  assert.equal(payload[0]?.name, 'Senior Reviewer')
  assert.equal(payload[0]?.description, 'Strict PR reviewer')
  assert.deepEqual(payload[0]?.skills_allow, ['review', 'git-notes'])

  // Fallback mode
  const fallbackScan: BotImportScanResult = {
    directory: '/tmp/skills',
    mode: 'fallback',
    warning: 'LLM unavailable; fell back to 1:1 mapping',
    shared_skills: [],
    skills: [],
    drafts: [
      {
        id: 'skill-a',
        name: 'Skill A',
        description: 'Fallback draft',
        system_prompt: 'Use skill-a.',
        skills_allow: ['skill-a'],
        extra_skill_dirs: ['/tmp/skills'],
        workspace_root: '/tmp/skills',
        read_only: true,
      },
    ],
  }
  const fbItems = initImportDraftSelections(fallbackScan)
  assert.equal(fbItems.length, 1)
  const fbPayload = buildApplyImportPayload(fbItems)
  assert.equal(fbPayload.length, 1)
  assert.equal(fbPayload[0]?.id, 'skill-a')
})

test('approval drawer state disables while busy and clears pending state when resolved', () => {
  const pendingTicket: BotApprovalTicket = {
    ticket_id: 'tk-1',
    trace_id: 'tr-1',
    session_key: 't1:p1:ops-bot:feishu:oc_chat:th_1',
    bot_id: 'ops-bot',
    request_id: 'req-1',
    tool_name: 'run_command',
    args_preview: '{"cmd":"ls"}',
    risk_level: 'high',
    state: 'pending',
    expires_at: new Date(Date.now() + 5 * 60_000).toISOString(),
  }

  assert.equal(approvalRiskKey('high'), 'high')
  assert.equal(approvalRiskKey('medium'), 'medium')
  assert.equal(approvalRiskKey('unknown'), 'low')
  assert.equal(approvalSourceLabel(pendingTicket), 'feishu')
  assert.equal(approvalMinutesLeft(pendingTicket.expires_at, Date.now()), 5)

  const idleState = approvalDrawerState(pendingTicket, null, null)
  assert.equal(idleState.found, true)
  assert.equal(idleState.pending, true)
  assert.equal(idleState.busy, false)
  assert.equal(idleState.canDecide, true)

  const busyState = approvalDrawerState(pendingTicket, 'tk-1', 'ticket:tk-1')
  assert.equal(busyState.busy, true)
  assert.equal(busyState.canDecide, false)

  const resolvedTicket: BotApprovalTicket = {
    ...pendingTicket,
    state: 'approved',
    decided_by: 'desktop-user',
  }
  const resolvedState = approvalDrawerState(resolvedTicket, null, null)
  assert.equal(resolvedState.pending, false)
  assert.equal(resolvedState.decided, true)
  assert.equal(resolvedState.canDecide, false)

  const missingState = approvalDrawerState(undefined, null, null)
  assert.equal(missingState.found, false)
  assert.equal(missingState.canDecide, false)
})

test('empty model and workspace_root serialize to null', () => {
  const form = createBotEditorForm()
  form.id = 'minimal-bot'
  form.name = 'Minimal'
  form.model = '   '
  form.workspace_root = ''

  const spec = buildCanonicalBotSpec(form, {})
  const runtime = spec.runtime as Record<string, unknown>
  const workspace = spec.workspace as Record<string, unknown>
  assert.equal(runtime.model, null)
  assert.equal(workspace.root, null)
})

test('triggerScheduleString and controlFromTriggerSchedule round-trip all Schedule.parse kinds', () => {
  const cases: Array<{ expected: string; kind: string }> = [
    { expected: 'once 2026-12-31 23:59', kind: 'once' },
    { expected: 'monthly last@09:30', kind: 'monthly' },
    { expected: 'every 90m', kind: 'interval' },
    { expected: 'every 24h@15', kind: 'interval' },
    { expected: 'daily 08:05', kind: 'daily' },
    { expected: 'weekly 1,3,5@14:00', kind: 'weekly' },
    { expected: '15 10 * * 1-5', kind: 'cron' },
  ]

  for (const tc of cases) {
    const control = controlFromTriggerSchedule(tc.expected)
    assert.equal(control.kind, tc.kind, `kind mismatch for ${tc.expected}`)
    assert.equal(triggerScheduleString(control), tc.expected, `round-trip mismatch for ${tc.expected}`)
  }
})

test('saveBotEditorFlow surfaces backend notice on setSecret and saveBot failures', async () => {
  const form = createBotEditorForm()
  form.id = 'err-bot'
  form.channels = [
    {
      id: 'feishu-1',
      type: 'feishu',
      transport: 'websocket',
      credentials_ref: '',
      secret_key: 'k1',
      secret_value: 'secret-val',
    },
  ]

  const secretFail = await saveBotEditorFlow(form, {
    async setSecret() {
      return null
    },
    async saveBot() {
      return null
    },
    getNotice: () => 'Keychain locked: permission denied',
  })
  assert.equal(secretFail.ok, false)
  assert.equal(secretFail.error, 'Keychain locked: permission denied')

  const saveFail = await saveBotEditorFlow(form, {
    async setSecret(key) {
      return `secret://${key}`
    },
    async saveBot() {
      return null
    },
    getNotice: () => 'BotSpecError: invalid trigger schedule',
  })
  assert.equal(saveFail.ok, false)
  assert.equal(saveFail.error, 'BotSpecError: invalid trigger schedule')
})

test('editing triggers preserves existing timezone, concurrency, and quiet_hours', () => {
  const existingBot: BotSummary = {
    id: 'tz-bot',
    name: 'TZ Bot',
    enabled: true,
    spec: {
      apiVersion: 'zenbot/v1',
      kind: 'BotSpec',
      metadata: { id: 'tz-bot', name: 'TZ Bot', enabled: true },
      runtime: { model: null, system_prompt: '' },
      workspace: { root: null },
      capabilities: { read_only: true, skills: { enabled: true, allow: null, extra_dirs: [] } },
      interaction: { approval: { mode: 'ask' } },
      channels: [],
      triggers: [
        {
          id: 'morning-report',
          type: 'cron',
          schedule: 'daily 09:00',
          timezone: 'Asia/Shanghai',
          concurrency: 'skip',
          quiet_hours: { start: '22:00', end: '07:00' },
          prompt: 'Send summary',
          deliver_to: { channel_id: 'feishu-1', target_id: 'oc_999' },
          unattended_policy: 'read_only',
          enabled: true,
        },
      ],
    },
  }

  const form = createBotEditorForm(existingBot)
  const spec = buildCanonicalBotSpec(form, {}, existingBot.spec)
  const triggers = spec.triggers as Record<string, unknown>[]
  assert.equal(triggers.length, 1)
  assert.equal(triggers[0]?.timezone, 'Asia/Shanghai')
  assert.equal(triggers[0]?.concurrency, 'skip')
  assert.deepEqual(triggers[0]?.quiet_hours, { start: '22:00', end: '07:00' })
})

test('approvalSourceLabel maps desktop-room, prefixed IM channels, cron/trigger, and unknown fallback', () => {
  const mk = (channel: string): BotApprovalTicket => ({
    ticket_id: 'tk-src',
    trace_id: 'tr-src',
    session_key: `t1:p1:bot:${channel}:chat_1:th_1`,
    bot_id: 'bot',
    request_id: 'req-1',
    tool_name: 'bash',
    args_preview: '{}',
    risk_level: 'low',
    state: 'pending',
  })
  assert.equal(approvalSourceLabel(mk('desktop-room')), 'desktop')
  assert.equal(approvalSourceLabel(mk('desktop')), 'desktop')
  assert.equal(approvalSourceLabel(mk('web')), 'desktop')
  assert.equal(approvalSourceLabel(mk('room')), 'desktop')
  assert.equal(approvalSourceLabel(mk('feishu-1')), 'feishu')
  assert.equal(approvalSourceLabel(mk('feishu')), 'feishu')
  assert.equal(approvalSourceLabel(mk('dingtalk-prod')), 'dingtalk')
  assert.equal(approvalSourceLabel(mk('cron')), 'cron')
  assert.equal(approvalSourceLabel(mk('trigger')), 'cron')
  assert.equal(approvalSourceLabel(mk('custom-unknown-ch')), 'desktop')
})

test('editing existing bot preserves non-feishu channel type, routing, and extra fields', () => {
  const existingBot: BotSummary = {
    id: 'multi-ch',
    name: 'Multi Channel',
    enabled: true,
    spec: {
      apiVersion: 'zenbot/v1',
      kind: 'BotSpec',
      metadata: { id: 'multi-ch', name: 'Multi Channel', enabled: true },
      runtime: { model: null, system_prompt: '' },
      workspace: { root: null },
      capabilities: { read_only: true, skills: { enabled: true, allow: null, extra_dirs: [] } },
      interaction: { approval: { mode: 'ask' } },
      channels: [
        {
          id: 'slack-eng',
          type: 'slack',
          transport: 'socket',
          credentials_ref: 'secret://slack/eng',
          routing: { dm_policy: 'open', group_policy: 'keyword', session_scope: 'chat', keywords: ['ops'] },
          custom_flag: true,
        },
        {
          id: 'mock-1',
          type: 'mock',
          transport: 'memory',
          credentials_ref: '',
        },
      ],
      triggers: [],
    },
  }

  const form = createBotEditorForm(existingBot)
  assert.equal(form.channels[0]?.type, 'slack')
  assert.equal(form.channels[1]?.type, 'mock')

  const spec = buildCanonicalBotSpec(form, {}, existingBot.spec)
  assert.equal(spec.kind, 'BotSpec')
  const channels = spec.channels as Record<string, unknown>[]
  assert.equal(channels.length, 2)
  assert.equal(channels[0]?.type, 'slack')
  assert.equal(channels[0]?.transport, 'socket')
  assert.deepEqual(channels[0]?.routing, {
    dm_policy: 'open',
    group_policy: 'keyword',
    session_scope: 'chat',
    keywords: ['ops'],
  })
  assert.equal(channels[0]?.custom_flag, true)
  assert.equal(channels[1]?.type, 'mock')
  assert.equal(channels[1]?.transport, 'memory')
})

test('unchecking a shared skill removes it from draft.skills_allow as well', () => {
  const scan: BotImportScanResult = {
    directory: '/tmp/skills',
    mode: 'llm',
    shared_skills: ['logger'],
    skills: [],
    drafts: [
      {
        id: 'worker',
        name: 'Worker',
        description: 'Worker bot',
        system_prompt: 'Do work.',
        skills_allow: ['analyze', 'logger'],
        extra_skill_dirs: [],
        workspace_root: '/tmp/skills',
        read_only: true,
      },
    ],
  }

  let items = initImportDraftSelections(scan)
  items = toggleImportDraftSharedSkill(items, 0, 'logger')
  const payload = buildApplyImportPayload(items)
  assert.deepEqual(payload[0]?.skills_allow, ['analyze'])
})
