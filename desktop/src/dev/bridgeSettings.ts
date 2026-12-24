/** The scripted bridge's settings domain: secrets, skills, limits, and MCP
 * server rows — the panels under Settings that read and write config. */

import type { BridgeHandler } from './bridgeTypes.ts'

/** The one builtin the scripted catalog knows. Its key is `DEEPSEEK_API_KEY`,
 * the same env the fake secrets panel writes; `providers list` derives
 * `configured` from `state.secretsStored`, mirroring the server's snapshot. */
const DEEPSEEK = {
  id: 'deepseek',
  name: 'DeepSeek',
  base_url: 'https://api.deepseek.com',
  adapter: 'openai-completions',
  api_key_env: 'DEEPSEEK_API_KEY',
  models: [
    {
      id: 'deepseek-v4-pro',
      adapter: 'openai-completions',
      base_url: 'https://api.deepseek.com',
      context_window: 1048576,
      max_tokens: 393216,
      reasoning: true,
      supports_vision: false,
    },
  ],
}

const handleProviders: BridgeHandler = (ctx, payload) => {
  const state = ctx.state
  const stored = () => state.secretsStored ?? []
  const keyed = () => stored().includes(DEEPSEEK.api_key_env)
  // The current provider is the one default model (`deepseek-flash`): the
  // server lists it as configured/customised even before a key is stored.
  const snapshot = () => {
    const configured = keyed()
    return {
      configured: [
        {
          ...DEEPSEEK,
          kind: 'builtin',
          default_base_url: DEEPSEEK.base_url,
          configured,
          source: configured ? 'stored' : 'none',
          current: true,
          customized: false,
          source_layer: 'builtin',
          project_overridden: false,
        },
      ],
      available_builtins: [],
    }
  }
  if (payload.op === 'list') {
    return { type: 'result', id: payload.id, ok: true, ...snapshot(), model_ref: '' }
  }
  if (payload.op === 'save') {
    if (payload.clear_api_key) {
      state.secretsStored = stored().filter((name) => name !== DEEPSEEK.api_key_env)
    } else if (typeof payload.api_key === 'string' && payload.api_key.trim()) {
      state.secretsStored = [...new Set([...stored(), DEEPSEEK.api_key_env])]
    }
    return { type: 'result', id: payload.id, ok: true, ...snapshot(), model_ref: '' }
  }
  if (payload.op === 'reset') {
    if (payload.clear_key) {
      state.secretsStored = stored().filter((name) => name !== DEEPSEEK.api_key_env)
    }
    return { type: 'result', id: payload.id, ok: true, ...snapshot(), model_ref: '' }
  }
  if (payload.op === 'delete') {
    return { type: 'result', id: payload.id, ok: true, ...snapshot(), model_ref: '' }
  }
  if (payload.op === 'fetch_models') {
    return {
      type: 'result',
      id: payload.id,
      ok: true,
      supported: true,
      models: ['deepseek-v4-pro', 'deepseek-flash'],
      message: '',
    }
  }
  return { type: 'error', id: payload.id, message: 'unknown providers op' }
}

const handleSecrets: BridgeHandler = (ctx, payload) => {
  const state = ctx.state
  const stored = () => state.secretsStored ?? []
  if (payload.op === 'list') {
    const modelProviders = state.secretsModel ?? [
      {
        id: 'deepseek',
        name: 'DeepSeek',
        env: 'DEEPSEEK_API_KEY',
        models: 2,
        configured: false,
        source: null,
        current: true,
      },
      {
        id: 'openai',
        name: 'OpenAI',
        env: 'OPENAI_API_KEY',
        models: 3,
        configured: false,
        source: null,
        current: false,
      },
    ]
    const searchProviders = state.secretsSearch ?? [
      {
        id: 'tavily',
        name: 'Tavily',
        env: 'TAVILY_API_KEY',
        configured: false,
        source: null,
      },
    ]
    const decorate = (row: Record<string, unknown>) => {
      const env = String(row.env)
      const isStored = stored().includes(env)
      return {
        ...row,
        configured: row.source === 'env' || isStored,
        source: row.source === 'env' ? 'env' : isStored ? 'stored' : null,
      }
    }
    return {
      type: 'result',
      id: payload.id,
      ok: true,
      model_providers: modelProviders.map(decorate),
      search_providers: searchProviders.map(decorate),
    }
  }
  if (payload.op === 'set') {
    const name = String(payload.name)
    state.secretsStored = [...new Set([...stored(), name])]
    return { type: 'result', id: payload.id, ok: true }
  }
  if (payload.op === 'clear') {
    state.secretsStored = stored().filter((name) => name !== String(payload.name))
    return { type: 'result', id: payload.id, ok: true }
  }
  if (payload.op === 'test') {
    return {
      type: 'result',
      id: payload.id,
      ok: true,
      ...(state.secretTests?.[String(payload.target)] ?? {
        connected: true,
        message: '',
      }),
    }
  }
  return { type: 'error', id: payload.id, message: 'unknown secrets op' }
}

const handleSkills: BridgeHandler = (ctx, payload) => {
  const state = ctx.state
  const rows =
    state.skills ?? [
      {
        name: 'review',
        description: '按 checklist 审查改动',
        path: '/work/p/.zenagent/skills/review/SKILL.md',
        source: 'project',
      },
      {
        name: 'tidy',
        description: '整理命名与文件结构',
        path: '/Users/e2e/.zenagent/skills/tidy/SKILL.md',
        source: 'global',
      },
    ]
  const disabled = () => state.skillsDisabled ?? []
  const decorate = () =>
    rows.map((row) => ({
      ...row,
      enabled: !disabled().includes(String(row.name)),
    }))
  if (payload.op === 'list' || payload.op === 'rescan') {
    return { type: 'result', id: payload.id, ok: true, skills: decorate(), warnings: [], notes: [] }
  }
  const name = String(payload.name ?? '')
  if (!rows.some((row) => row.name === name)) {
    return { type: 'error', id: payload.id, message: `unknown skill: ${name}` }
  }
  if (payload.op === 'read') {
    return {
      type: 'result',
      id: payload.id,
      ok: true,
      name,
      path: rows.find((row) => row.name === name)?.path,
      body: state.skillBodies?.[name] ?? `# ${name}\n\nbody of ${name}`,
      truncated: false,
    }
  }
  if (payload.op === 'toggle') {
    const enabled = payload.enabled === true
    state.skillsDisabled = enabled
      ? disabled().filter((entry) => entry !== name)
      : [...new Set([...disabled(), name])]
    return { type: 'result', id: payload.id, ok: true, name, enabled, notes: [] }
  }
  return { type: 'error', id: payload.id, message: 'unknown skills op' }
}

const handleLimits: BridgeHandler = (ctx, payload) => {
  const state = ctx.state
  // Ranges mirror the backend registry (zenagent/limits.py) so specs can
  // rely on client-side range rejection.
  const knobs = [
    ['limits.skills', 'max_index_bytes', 12288, 'int', 'immediate', 1024, 262144, []],
    ['limits.skills', 'description_chars', 90, 'int', 'immediate', 32, 400, []],
    ['limits.skills', 'max_body_bytes', 32768, 'int', 'immediate', 1024, 1048576, []],
    ['limits.context', 'max_context_bytes', 32768, 'int', 'session', 0, 1048576, []],
    ['limits.context', 'compact_threshold', 0.85, 'float', 'session', 0.3, 0.99, []],
    ['limits.agent', 'loop_guard_threshold', 5, 'int', 'immediate', 2, 100, []],
    ['limits.agent', 'max_result_bytes', 40000, 'int', 'session', 4096, 1048576, []],
    ['limits.tools', 'shell_max_output_bytes', 30000, 'int', 'immediate', 1024, 1048576, []],
    ['subagent', 'idle_timeout_s', 300, 'int', 'immediate', 0, 86400, []],
    ['subagent', 'timeout_s', 0, 'int', 'immediate', 0, 86400, []],
    ['subagent', 'wind_down_grace_s', 60, 'int', 'immediate', 0, 600, []],
    ['subagent', 'retries', 2, 'int', 'immediate', 0, 10, []],
    ['subagent', 'keep_transcripts', 64, 'int', 'session', 1, 10000, []],
    ['subagent', 'max_transcript_bytes', 33554432, 'int', 'session', 1048576, 2147483648, []],
    ['subagent', 'max_transcript_file_bytes', 8388608, 'int', 'session', 1048576, 2147483648, []],
  ] as const
  const sections: Record<string, string> = {
    'limits.skills': 'skills',
    'limits.context': 'context',
    'limits.agent': 'agent',
    'limits.tools': 'tools',
    subagent: 'subagents',
  }
  const valueOf = (table: string, name: string, fallback: number | string | null) => {
    const values = state.limitValues ?? {}
    const key = `${table}.${name}`
    return key in values ? values[key] : fallback
  }
  const explicitOf = (table: string, name: string) =>
    (state.limitExplicit ?? []).includes(`${table}.${name}`)
  const overrides: Record<string, string> = {}
  const rows = () =>
    knobs.map(([table, name, fallback, kind, apply, min, max, choices]) => ({
      key: `${table}.${name}`,
      section: sections[table] ?? table,
      table,
      name,
      kind,
      choices: [...choices],
      nullable: false,
      min,
      max,
      default: fallback,
      unit: 'bytes',
      apply,
      value: valueOf(table, name, fallback),
      explicit: explicitOf(table, name),
      override: overrides[`${table}.${name}`] ?? null,
    }))
  const result = (ok = true, error?: string) => ({
    type: 'result',
    id: payload.id,
    ok,
    path: '/Users/e2e/.zenagent/config.toml',
    project_path: '/work/p/.zenagent/config.toml',
    groups: ['skills', 'context', 'agent', 'subagents', 'tools'],
    knobs: rows(),
    ...(error ? { error } : {}),
  })
  if (payload.op === 'get') return result()
  const key = String(payload.key ?? '')
  if (state.limitSetError) return result(false, state.limitSetError)
  const values = { ...(state.limitValues ?? {}) }
  const explicit = new Set(state.limitExplicit ?? [])
  if (payload.op === 'set') {
    values[key] = payload.value as number | string | null
    explicit.add(key) // written to the file = explicit, whatever the value
  } else {
    delete values[key]
    explicit.delete(key)
  }
  state.limitValues = values
  state.limitExplicit = [...explicit]
  return result()
}

const handleMcp: BridgeHandler = (ctx, payload) => {
  const state = ctx.state
  const rows = () =>
    state.mcpServers ?? [
      {
        name: 'filesystem',
        transport: 'stdio',
        command: 'npx -y @modelcontextprotocol/server-filesystem',
        url: null,
        env_keys: ['HOME'],
        header_keys: [],
        source: 'global',
        overrides_global: false,
        enabled: true,
        state: 'off',
        tools: [],
        error: null,
      },
      {
        name: 'docs',
        transport: 'http',
        url: 'https://example.com/mcp',
        command: null,
        env_keys: [],
        header_keys: ['Authorization'],
        source: 'project',
        overrides_global: true,
        enabled: true,
        state: 'off',
        tools: [],
        error: null,
      },
    ]
  const list = () => ({
    type: 'result',
    id: payload.id,
    ok: true,
    servers: rows(),
    problem: state.mcpProblem ?? null,
  })
  if (payload.op === 'list') return list()
  const name = String(payload.name ?? '')
  if (payload.op === 'add') {
    const transport = payload.transport === 'http' ? 'http' : 'stdio'
    const keys = (value: unknown) =>
      value !== null && typeof value === 'object' ? Object.keys(value) : []
    state.mcpServers = [
      ...rows(),
      {
        name,
        transport,
        command: typeof payload.command === 'string' ? payload.command : null,
        url: typeof payload.url === 'string' ? payload.url : null,
        env_keys: keys(payload.env),
        header_keys: keys(payload.headers),
        source: payload.layer === 'project' ? 'project' : 'global',
        overrides_global: false,
        enabled: true,
        state: 'off',
        tools: [],
        error: null,
      },
    ]
    return list()
  }
  if (payload.op === 'remove') {
    state.mcpServers = rows().filter(
      (row) => !(row.name === name && row.source === payload.layer),
    )
    return list()
  }
  if (payload.op === 'toggle') {
    state.mcpServers = rows().map((row) =>
      row.name === name ? { ...row, enabled: payload.enabled === true } : row,
    )
    return list()
  }
  if (payload.op === 'scope') {
    const layer = payload.layer === 'project' ? 'project' : 'global'
    state.mcpServers = rows().map((row) =>
      row.name === name
        ? { ...row, source: layer, overrides_global: false }
        : row,
    )
    return list()
  }
  if (payload.op === 'test') {
    const outcome = state.mcpTests?.[name] ?? { connected: true, tools: ['read', 'write'] }
    return {
      type: 'result',
      id: payload.id,
      ok: true,
      connected: outcome.connected,
      tools: outcome.tools ?? [],
      message: outcome.message ?? '',
    }
  }
  return { type: 'error', id: payload.id, message: 'unknown mcp op' }
}

const handlePrefs: BridgeHandler = (ctx, payload) => ({
  type: 'result',
  id: payload.id,
  ok: true,
  prefs: { ...(ctx.state.prefs ?? {}) },
})

const handleSetPref: BridgeHandler = (ctx, payload) => {
  const next = { ...(ctx.state.prefs ?? {}) }
  if (typeof payload.name === 'string') {
    next[payload.name] = payload.value
    ctx.state.prefs = next
  }
  return { type: 'result', id: payload.id, ok: true, prefs: next }
}

const MOCK_MODELS = ['glm-5.3-flash', 'deepseek-v3.2', 'gpt-5.2']

const isoDay = (offset: number): string => {
  const d = new Date()
  d.setHours(12, 0, 0, 0)
  d.setDate(d.getDate() - offset)
  const month = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${d.getFullYear()}-${month}-${day}`
}

/** Deterministic usage_stats mock: a full 53-week activity grid plus the
 * requested day window across three models, so dev-browser and e2e can
 * render the Usage page without a live ledger. */
export function buildUsageStatsMock(days = 30): Record<string, unknown> {
  const dailyActivity: { date: string; tokens: number; calls: number }[] = []
  for (let i = 370; i >= 0; i--) {
    const seed = (i * 31 + 7) % 100
    const tokens = seed < 22 ? 0 : 400 + seed * 260
    dailyActivity.push({ date: isoDay(i), tokens, calls: tokens === 0 ? 0 : 2 + (seed % 14) })
  }
  const dailyByModel: {
    date: string
    model: string
    input: number
    output: number
    cache_read: number
    cache_write: number
    total: number
    calls: number
  }[] = []
  for (let i = days - 1; i >= 0; i--) {
    for (let m = 0; m < MOCK_MODELS.length; m++) {
      const base = 300 + ((i * 17 + m * 53) % 2200)
      const input = base
      const output = Math.round(base / 5)
      const cacheRead = Math.round(base * 1.6)
      const cacheWrite = Math.round(base / 10)
      dailyByModel.push({
        date: isoDay(i),
        model: MOCK_MODELS[m],
        input,
        output,
        cache_read: cacheRead,
        cache_write: cacheWrite,
        total: input + output + cacheRead + cacheWrite,
        calls: 1 + ((i + m) % 6),
      })
    }
  }
  const models = MOCK_MODELS.map((model) => {
    const summary = { model, calls: 0, input: 0, output: 0, cache_read: 0, cache_write: 0, total: 0 }
    for (const row of dailyByModel) {
      if (row.model !== model) continue
      summary.calls += row.calls
      summary.input += row.input
      summary.output += row.output
      summary.cache_read += row.cache_read
      summary.cache_write += row.cache_write
      summary.total += row.total
    }
    return summary
  }).sort((a, b) => b.total - a.total)
  const totalTokens = dailyActivity.reduce((sum, day) => sum + day.tokens, 0)
  let peak = dailyActivity[0]
  for (const day of dailyActivity) if (day.tokens > peak.tokens) peak = day
  let currentStreak = 0
  for (let i = dailyActivity.length - 1; i >= 0 && dailyActivity[i].tokens > 0; i--) currentStreak++
  let longestStreak = 0
  let run = 0
  for (const day of dailyActivity) {
    run = day.tokens > 0 ? run + 1 : 0
    longestStreak = Math.max(longestStreak, run)
  }
  return {
    type: 'result',
    ok: true,
    overview: {
      total_tokens: totalTokens,
      peak_day_tokens: peak.tokens,
      peak_day_date: peak.tokens > 0 ? peak.date : null,
      current_streak_days: currentStreak,
      longest_streak_days: longestStreak,
    },
    daily_activity: dailyActivity,
    daily_by_model: dailyByModel,
    models,
  }
}

export const handleUsageStats: BridgeHandler = (_ctx, payload) => {
  const days = typeof payload.days === 'number' && payload.days > 0 ? payload.days : 30
  return { id: payload.id, ...buildUsageStatsMock(days) }
}

export const settingsHandlers: Record<string, BridgeHandler> = {
  providers: handleProviders,
  secrets: handleSecrets,
  skills: handleSkills,
  limits: handleLimits,
  mcp: handleMcp,
  prefs: handlePrefs,
  set_pref: handleSetPref,
}
