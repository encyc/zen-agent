/** Top status bar for the Bot Command Center: engine pill, active bot count,
 * Feishu/DingTalk channel health dots with error tooltips, and primary actions. */

import { useT } from '../../i18n/locale.ts'
import type { BotChannelHealth, BotEngineStatus, BotSummary } from '../../state/botStore.ts'
import { showConversation } from '../../state/viewNav.ts'
import { ArrowLeftIcon, FolderIcon, PlayIcon, PlusIcon, StopIcon } from '../icons.tsx'
import css from './BotPage.module.css'

export interface BotTopBarProps {
  engineStatus: BotEngineStatus | null
  bots: BotSummary[]
  busyAction: string | null
  onStart(): void
  onStop(): void
  onImport(): void
  onCreate(): void
}

type ChannelDotTone = 'ok' | 'warn' | 'err' | 'off'

function channelTone(health: BotChannelHealth | undefined): ChannelDotTone {
  if (!health) return 'off'
  const status = health.status.toLowerCase()
  if (status === 'connected' || status === 'running' || status === 'ok' || status === 'ready') {
    return 'ok'
  }
  if (status === 'reconnecting' || status === 'rate_limited' || status === 'starting' || status === 'degraded') {
    return 'warn'
  }
  if (status === 'error' || status === 'failed' || status === 'missing_dependency') {
    return 'err'
  }
  return 'off'
}

function channelStatusLabel(status: string, t: ReturnType<typeof useT>): string {
  const s = status.toLowerCase()
  if (s === 'connected' || s === 'running' || s === 'ok' || s === 'ready') {
    return t('bot.channel.connected')
  }
  if (s === 'reconnecting' || s === 'rate_limited' || s === 'starting' || s === 'degraded') {
    return t('bot.channel.reconnecting')
  }
  if (s === 'missing_dependency') return t('bot.channel.missing_dependency')
  if (s === 'error' || s === 'failed') return t('bot.channel.error')
  return t('bot.channel.disconnected')
}

function summarizeChannels(
  engineStatus: BotEngineStatus | null,
  bots: BotSummary[],
): Array<{ key: 'feishu' | 'dingtalk'; health?: BotChannelHealth }> {
  const configured = new Set<string>()
  for (const bot of bots) {
    for (const ch of bot.channels ?? []) {
      const type = ch.type.toLowerCase()
      if (type === 'feishu' || type === 'lark') configured.add('feishu')
      if (type === 'dingtalk') configured.add('dingtalk')
    }
  }
  const map = engineStatus?.channels ?? {}
  const entries = Object.values(map)
  for (const item of entries) {
    const type = item.type.toLowerCase()
    if (type === 'feishu' || type === 'lark') configured.add('feishu')
    if (type === 'dingtalk') configured.add('dingtalk')
  }

  const out: Array<{ key: 'feishu' | 'dingtalk'; health?: BotChannelHealth }> = []
  for (const key of ['feishu', 'dingtalk'] as const) {
    if (!configured.has(key)) continue
    const matching = entries.filter((item) => {
      const type = item.type.toLowerCase()
      return key === 'feishu' ? type === 'feishu' || type === 'lark' : type === 'dingtalk'
    })
    const worst =
      matching.find((m) => channelTone(m) === 'err') ??
      matching.find((m) => channelTone(m) === 'warn') ??
      matching.find((m) => channelTone(m) === 'ok') ??
      matching[0]
    out.push({ key, health: worst })
  }
  return out
}

export function BotTopBar({
  engineStatus,
  bots,
  busyAction,
  onStart,
  onStop,
  onImport,
  onCreate,
}: BotTopBarProps): JSX.Element {
  const t = useT()
  const running = engineStatus?.running === true
  const mode = engineStatus?.mode ?? ''
  const isExternal = mode === 'external_readonly' || engineStatus?.source === 'external'
  const enabledCount = bots.filter((b) => b.enabled !== false).length
  const engineBusy = busyAction === 'engine.start' || busyAction === 'engine.stop'

  let engineLabel = t('bot.topbar.engine.paused')
  let engineTone: 'ok' | 'warn' | 'off' = 'off'
  if (isExternal) {
    engineLabel = t('bot.topbar.engine.external')
    engineTone = 'warn'
  } else if (running) {
    engineLabel = t('bot.topbar.engine.running')
    engineTone = 'ok'
  } else if (enabledCount === 0) {
    engineLabel = t('bot.topbar.engine.empty')
    engineTone = 'off'
  }

  const channelSummaries = summarizeChannels(engineStatus, bots)

  return (
    <header className={css.topBar}>
      <div className={css.topBarLeft}>
        <button
          type="button"
          className={css.iconBtn}
          onClick={() => showConversation()}
          title={t('bot.back')}
          aria-label={t('bot.back')}
        >
          <ArrowLeftIcon size={14} />
        </button>
        <h1 className={css.topBarTitle}>{t('bot.topbar.title')}</h1>

        <span className={css.statusPill} data-tone={engineTone}>
          <span className={css.statusDot} data-tone={engineTone} aria-hidden />
          <span>{engineLabel}</span>
          <span className={css.pillSep} aria-hidden>·</span>
          <span>{t('bot.topbar.activeCount', { n: enabledCount })}</span>
        </span>

        {channelSummaries.length > 0 && (
          <div className={css.channelDots}>
            {channelSummaries.map(({ key, health }) => {
              const tone = channelTone(health)
              const label = t(key === 'feishu' ? 'bot.channel.feishu' : 'bot.channel.dingtalk')
              const statusText = health ? channelStatusLabel(health.status, t) : t('bot.channel.disconnected')
              const detail = health?.error || health?.detail || ''
              const tooltip = detail ? `${label}: ${statusText} — ${detail}` : `${label}: ${statusText}`
              return (
                <span key={key} className={css.channelBadge} title={tooltip} aria-label={tooltip}>
                  <span className={css.statusDot} data-tone={tone} aria-hidden />
                  <span>{label}</span>
                </span>
              )
            })}
          </div>
        )}
      </div>

      <div className={css.topBarActions}>
        {!isExternal && (
          <button
            type="button"
            className={css.actionBtn}
            disabled={engineBusy}
            onClick={running ? onStop : onStart}
          >
            {running ? <StopIcon size={12} /> : <PlayIcon size={12} />}
            <span>{t(running ? 'bot.topbar.action.pause' : 'bot.topbar.action.start')}</span>
          </button>
        )}
        <button type="button" className={css.actionBtn} onClick={onImport}>
          <FolderIcon size={13} />
          <span>{t('bot.topbar.action.import')}</span>
        </button>
        <button type="button" className={css.actionBtnPrimary} onClick={onCreate}>
          <PlusIcon size={13} />
          <span>{t('bot.topbar.action.create')}</span>
        </button>
      </div>
    </header>
  )
}
