/** Entries for the composer's `/` menu: the registered commands plus the
 * enabled skills, mirroring the TUI's line-start completion. */

import { COMMAND_POLICY } from './palette.ts'

export interface SlashCommand {
  name: string
  description: string
  args?: string[]
}

export interface SlashSkill {
  name: string
  description: string
  enabled: boolean
}

export interface SlashEntry {
  /** Name without the leading slash; skills carry the `skill:` prefix. */
  name: string
  description: string
  kind: 'command' | 'skill'
  args?: string[]
}

const SKILL_PREFIX = 'skill:'

/** The entry an Enter should *run* rather than merely complete.
 *
 * Completing an exact command (`/compact` → `/compact `) looks like nothing
 * happened: the text is unchanged on screen, so people press Enter again and
 * only then start the work. A command whose palette policy is `run` and whose
 * draft already names it exactly has nothing left to complete — Enter runs it.
 * Argument-taking commands (`insert`) and skills keep the completion step.
 */
export function enterAction(
  entries: SlashEntry[],
  draft: string,
): SlashEntry | null {
  const text = draft.trim().toLowerCase()
  if (!text.startsWith('/')) return null
  const hit = entries.find((entry) => `/${entry.name}`.toLowerCase() === text)
  if (hit === undefined || hit.kind !== 'command') return null
  return COMMAND_POLICY[hit.name] === 'run' ? hit : null
}

export function slashEntries(
  commands: SlashCommand[],
  skills: SlashSkill[],
  draft: string,
): SlashEntry[] {
  if (!draft.startsWith('/')) return []
  const spaceIdx = draft.search(/\s/)
  if (spaceIdx !== -1) {
    const cmdName = draft.slice(1, spaceIdx).toLowerCase()
    const argPrefix = draft.slice(spaceIdx + 1).trimStart().toLowerCase()
    if (/\s/.test(argPrefix)) return []
    const cmd = commands.find((c) => c.name.toLowerCase() === cmdName)
    if (cmd === undefined || !cmd.args || cmd.args.length === 0) return []
    return cmd.args
      .filter((arg) => arg.toLowerCase().startsWith(argPrefix))
      .map(
        (arg): SlashEntry => ({
          name: `${cmd.name} ${arg}`,
          description: cmd.description,
          kind: 'command',
        }),
      )
  }
  const token = draft.toLowerCase()
  const needle = token.slice(1)

  const commandHits = commands.filter((command) =>
    command.name.toLowerCase().startsWith(needle),
  )

  const enabled = skills.filter((skill) => skill.enabled)
  let skillHits: SlashSkill[]
  if (token.startsWith(`/${SKILL_PREFIX}`)) {
    const nameNeedle = needle.slice(SKILL_PREFIX.length)
    skillHits = enabled.filter((skill) =>
      skill.name.toLowerCase().startsWith(nameNeedle),
    )
  } else {
    skillHits = enabled.filter((skill) => skill.name.toLowerCase().startsWith(needle))
    if (skillHits.length === 0) {
      skillHits = enabled.filter((skill) =>
        `${SKILL_PREFIX}${skill.name}`.toLowerCase().startsWith(needle),
      )
    }
  }

  return [
    ...commandHits.map(
      (command): SlashEntry => ({
        name: command.name,
        description: command.description,
        kind: 'command',
        ...(command.args && command.args.length > 0 ? { args: command.args } : {}),
      }),
    ),
    ...skillHits.map(
      (skill): SlashEntry => ({
        name: `${SKILL_PREFIX}${skill.name}`,
        description: skill.description,
        kind: 'skill',
      }),
    ),
  ].sort((a, b) => a.name.localeCompare(b.name))
}
