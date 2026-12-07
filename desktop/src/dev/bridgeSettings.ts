/** The scripted bridge's settings domain: secrets, skills, limits, and MCP
 * server rows — the panels under Settings that read and write config. */

import type { BridgeHandler } from './bridgeTypes.ts'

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
    ['limits.skills', 'max_index_bytes', 16384, 'int', 'immediate', 1024, 262144, []],
    ['limits.skills', 'description_chars', 90, 'int', 'immediate', 32, 400, []],
    ['limits.skills', 'max_body_bytes', 32768, 'int', 'immediate', 1024, 1048576, []],
    ['limits.context', 'max_context_bytes', 32768, 'int', 'session', 0, 1048576, []],
    ['limits.context', 'compact_threshold', 0.85, 'float', 'session', 0.3, 0.99, []],
    ['limits.agent', 'loop_guard_threshold', 5, 'int', 'immediate', 2, 100, []],
    ['limits.agent', 'max_result_bytes', 40000, 'int', 'session', 4096, 1048576, []],
    ['limits.tools', 'shell_max_output_bytes', 30000, 'int', 'immediate', 1024, 1048576, []],
    ['task', 'timeout_s', 0, 'int', 'session', 0, 86400, []],
    ['task', 'keep_transcripts', 64, 'int', 'session', 1, 10000, []],
    ['task', 'max_transcript_bytes', 33554432, 'int', 'session', 1048576, 2147483648, []],
    ['task', 'max_transcript_file_bytes', 8388608, 'int', 'session', 1048576, 2147483648, []],
  ] as const
  const sections: Record<string, string> = {
    'limits.skills': 'skills',
    'limits.context': 'context',
    'limits.agent': 'agent',
    'limits.tools': 'tools',
    task: 'subagents',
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

export const settingsHandlers: Record<string, BridgeHandler> = {
  secrets: handleSecrets,
  skills: handleSkills,
  limits: handleLimits,
  mcp: handleMcp,
  prefs: handlePrefs,
  set_pref: handleSetPref,
}
