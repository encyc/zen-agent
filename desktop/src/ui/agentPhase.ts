/** What the agent is doing, in the few kinds a person tracks while they wait.
 *
 * A run is not one state. Between the tools listed in the process row, the
 * person wants to know one thing — is it still thinking, looking things up,
 * changing something, or is something executing — and "Working" answered none
 * of them. The phase is read from the tool that is active now, so it costs the
 * protocol nothing: no new event, nothing inferred from timing.
 *
 * The vocabulary is deliberately four words. More and the label stops being
 * legible at a glance; fewer and "editing a file" and "running the tests" read
 * the same, which is the one distinction that matters to someone about to
 * touch the workspace. */

export type AgentPhase = 'thinking' | 'gathering' | 'editing' | 'executing'

/** The narrow shape a phase is read from: a tool call's name. */
export interface PhaseSource {
  name: string
}

/** The tools that change the workspace. A person wants to know these are
 * running before their files move, not after. */
const EDITING = new Set([
  'write_file',
  'edit_file',
  'apply_patch',
  'write_notebook',
  'edit_notebook',
])

/** The tools that run something: a shell, a script, a process, a helper. A
 * subagent is listed here on purpose — from the outside a helper at work is
 * something executing, whatever it is doing in there. */
const EXECUTING = new Set([
  'bash',
  'shell',
  'powershell',
  'run_command',
  'wait',
  'subagent',
  'subagent_control',
])

/** The tools that only look: files, the tree, the web. */
const GATHERING = new Set([
  'read_file',
  'read_image',
  'list_dir',
  'glob',
  'grep',
  'web_search',
  'fetch',
  'render_chart',
])

/** The phase for the tool that is active now, or `thinking` between tools.
 *
 * A name this does not know — a server's own MCP tool — is something
 * executing: that is true of every tool, and claiming more would be a guess.
 * The task list is the exception: rewriting it is planning, which is thinking
 * out loud. */
export function agentPhase(active: PhaseSource | null | undefined): AgentPhase {
  if (active === null || active === undefined) return 'thinking'
  if (EDITING.has(active.name)) return 'editing'
  if (EXECUTING.has(active.name)) return 'executing'
  if (GATHERING.has(active.name)) return 'gathering'
  return active.name === 'todo' ? 'thinking' : 'executing'
}

/** The tool a turn is on right now: the first call still running. Parallel
 * calls are answered in request order, so that is the one the turn is waiting
 * on. A turn with none is between tools. */
export function activeTool<T extends { state: string }>(tools: readonly T[]): T | undefined {
  return tools.find((tool) => tool.state === 'running')
}
