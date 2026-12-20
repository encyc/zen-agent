/** Single-Bot detail view: header (workspace, model, enable toggle, edit,
 * run now), triggers list, channel bindings, and isolated run history. */

import { useT } from '../../i18n/locale.ts'
import type {
  BotChannelHealth,
  BotEngineStatus,
  BotSessionSummary,
  BotSummary,
  BotTriggerSummary,
} from '../../state/botStore.ts'
import { PencilIcon, PlayIcon } from '../icons.tsx'
import css from './BotPage.module.css'

export interface BotDetailViewProps {
  bot: BotSummary | undefined
  triggers: BotTriggerSummary[]
  sessions: BotSessionSummary[]
  engineStatus: BotEngineStatus | null
  busyAction: string | null
  isExternal: boolean
  onToggle(botId: string, enabled: boolean): void
  onEdit(botId: string): void
  onRunTrigger(triggerId: string, botId: string): void
  onOpenTranscript(sessionKey: string): void
}

function triggerIdOf(tr: BotTriggerSummary): string {
  return tr.trigger_id ?? tr.id ?? `${tr.bot_id ?? 'bot'}:${tr.schedule}`
}

function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const mo = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  const h = String(d.getHours()).padStart(2, '0')
  const m = String(d.getMinutes()).padStart(2, '0')
  return `${mo}-${day} ${h}:${m}`
}

function matchChannelHealth(
  channelId: string,
  channelType: string,
  engineStatus: BotEngineStatus | null,
): BotChannelHealth | undefined {
  const map = engineStatus?.channels ?? {}
  if (map[channelId]) return map[channelId]
  return Object.values(map).find(
    (item) => item.type.toLowerCase() === channelType.toLowerCase(),
  )
}

export function BotDetailView({
  bot,
  triggers,
  sessions,
  engineStatus,
  busyAction,
  isExternal,
  onToggle,
  onEdit,
  onRunTrigger,
  onOpenTranscript,
}: BotDetailViewProps): JSX.Element {
  const t = useT()

  if (!bot) {
    return (
      <div className={css.detailView}>
        <p className={css.empty}>{t('bot.detail.notFound')}</p>
      </div>
    )
  }

  const botTriggers = triggers.filter((tr) => tr.bot_id === bot.id)
  const fallbackTriggers =
    botTriggers.length > 0 ? botTriggers : (bot.triggers ?? []).map((tr) => ({ ...tr, bot_id: bot.id }))
  const botSessions = sessions.filter((s) => s.bot_id === bot.id)
  const firstTrigger = fallbackTriggers[0]
  const spec = bot.spec as Record<string, unknown> | undefined
  const workspace =
    (spec && typeof spec.workspace_root === 'string' && spec.workspace_root) ||
    (typeof bot.path === 'string' ? bot.path : '') ||
    '—'
  const modelObj = spec && typeof spec.model === 'object' && spec.model ? (spec.model as Record<string, unknown>) : undefined
  const model =
    (modelObj && typeof modelObj.name === 'string' && modelObj.name) ||
    (spec && typeof spec.model === 'string' && spec.model) ||
    t('bot.detail.defaultModel')
  const toggleBusy = busyAction === `bots.toggle:${bot.id}`
  const isEnabled = bot.enabled !== false

  return (
    <div className={css.detailView}>
      <header className={css.detailHeader}>
        <div className={css.detailTitleBlock}>
          <div className={css.detailTitleRow}>
            <h2 className={css.detailName}>{bot.name || bot.id}</h2>
            <span className={css.meta}>{bot.id}</span>
          </div>
          {bot.description && <p className={css.detailDesc}>{bot.description}</p>}
          <div className={css.detailMetaRow}>
            <span>
              <strong>{t('bot.detail.workspace')}:</strong> <code>{workspace}</code>
            </span>
            <span>
              <strong>{t('bot.detail.model')}:</strong> <code>{model}</code>
            </span>
          </div>
        </div>

        <div className={css.detailActions}>
          <button
            type="button"
            className={css.actionBtn}
            disabled={isExternal || toggleBusy}
            onClick={() => onToggle(bot.id, !isEnabled)}
          >
            <span className={css.statusDot} data-tone={isEnabled ? 'ok' : 'off'} aria-hidden />
            <span>{t(isEnabled ? 'bot.detail.enabled' : 'bot.detail.disabled')}</span>
          </button>
          <button
            type="button"
            className={css.actionBtn}
            disabled={isExternal}
            onClick={() => onEdit(bot.id)}
          >
            <PencilIcon size={13} />
            <span>{t('bot.detail.edit')}</span>
          </button>
          {firstTrigger && (
            <button
              type="button"
              className={css.actionBtnPrimary}
              disabled={isExternal || busyAction === `trigger:${triggerIdOf(firstTrigger)}`}
              onClick={() => onRunTrigger(triggerIdOf(firstTrigger), bot.id)}
            >
              <PlayIcon size={12} />
              <span>{t('bot.detail.runNow')}</span>
            </button>
          )}
        </div>
      </header>

      {bot.skills && bot.skills.length > 0 && (
        <section className={css.detailSection}>
          <h3 className={css.detailSectionTitle}>{t('bot.detail.skills')}</h3>
          <div className={css.chipRow}>
            {bot.skills.map((skill) => (
              <span key={skill} className={css.skillChip}>
                {skill}
              </span>
            ))}
          </div>
        </section>
      )}

      <section className={css.detailSection}>
        <h3 className={css.detailSectionTitle}>{t('bot.detail.triggers')}</h3>
        {fallbackTriggers.length === 0 ? (
          <p className={css.empty}>{t('bot.detail.triggers.empty')}</p>
        ) : (
          <ul className={css.list}>
            {fallbackTriggers.map((tr) => {
              const id = triggerIdOf(tr)
              const busy = busyAction === `trigger:${id}`
              return (
                <li key={id} className={css.rowCard}>
                  <div className={css.rowMain}>
                    <div className={css.rowTitleLine}>
                      <span className={css.rowTitle}>{tr.prompt || tr.schedule}</span>
                      <span className={css.meta}>{tr.schedule}</span>
                    </div>
                    <div className={css.rowSub}>
                      {tr.next_run_at && (
                        <span>{t('bot.detail.triggers.next', { time: formatDateTime(tr.next_run_at) })}</span>
                      )}
                      {tr.last_run_at && (
                        <span>{t('bot.detail.triggers.last', { time: formatDateTime(tr.last_run_at) })}</span>
                      )}
                      {tr.unattended_policy && (
                        <span>{t('bot.detail.triggers.policy', { policy: tr.unattended_policy })}</span>
                      )}
                    </div>
                  </div>
                  <button
                    type="button"
                    className={css.actionBtn}
                    disabled={isExternal || busy}
                    onClick={() => onRunTrigger(id, bot.id)}
                  >
                    <PlayIcon size={11} />
                    <span>{t('bot.detail.runNow')}</span>
                  </button>
                </li>
              )
            })}
          </ul>
        )}
      </section>

      <section className={css.detailSection}>
        <h3 className={css.detailSectionTitle}>{t('bot.detail.channels')}</h3>
        {!bot.channels || bot.channels.length === 0 ? (
          <p className={css.empty}>{t('bot.detail.channels.empty')}</p>
        ) : (
          <ul className={css.list}>
            {bot.channels.map((ch) => {
              const health = matchChannelHealth(ch.id, ch.type, engineStatus)
              const rawStatus = (health?.status ?? 'disconnected').toLowerCase()
              const tone =
                rawStatus === 'connected' || rawStatus === 'running' || rawStatus === 'ok'
                  ? 'ok'
                  : rawStatus === 'reconnecting' || rawStatus === 'rate_limited'
                    ? 'warn'
                    : rawStatus === 'error' || rawStatus === 'missing_dependency'
                      ? 'err'
                      : 'off'
              return (
                <li key={ch.id} className={css.rowCard}>
                  <div className={css.rowMain}>
                    <div className={css.rowTitleLine}>
                      <span className={css.statusDot} data-tone={tone} aria-hidden />
                      <span className={css.rowTitle}>{ch.type}</span>
                      <span className={css.meta}>{ch.id}</span>
                    </div>
                    {(health?.error || health?.detail) && (
                      <div className={css.rowSub}>{health.error || health.detail}</div>
                    )}
                  </div>
                </li>
              )
            })}
          </ul>
        )}
      </section>

      <section className={css.detailSection}>
        <h3 className={css.detailSectionTitle}>{t('bot.detail.runs')}</h3>
        {botSessions.length === 0 ? (
          <p className={css.empty}>{t('bot.detail.runs.empty')}</p>
        ) : (
          <ul className={css.list}>
            {botSessions.map((session) => (
              <li key={session.session_key} className={css.session}>
                <button
                  type="button"
                  className={css.sessionButton}
                  onClick={() => onOpenTranscript(session.session_key)}
                >
                  <span className={css.sessionId}>
                    {session.chat_id !== '' ? session.chat_id : session.session_key}
                  </span>
                  <span className={css.meta}>
                    {session.channel_id} · {formatDateTime(session.updated_at)}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  )
}
