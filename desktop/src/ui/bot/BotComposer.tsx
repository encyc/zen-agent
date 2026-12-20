/** Full-parity Bot Collaboration Room composer built on the exact same shared
 * ComposerPlate, menus (ModelMenu, ModeMenu), attachments, keyboard contract,
 * and slash/@mention pickers as the Coding mode InputBar. */

import { useMemo, useRef, useState } from 'react'
import clsx from 'clsx'
import { useT } from '../../i18n/locale.ts'
import { useBotStore, type BotSummary } from '../../state/botStore.ts'
import { useCatalogStore, useSettingsStore, useStatusStore } from '../../state/stores.ts'
import { loadPrefs } from '../../state/prefs.ts'
import type { Mode } from '../../rpc/types.ts'
import {
  ComposerAttachments,
  ComposerMenu,
  ComposerPlate,
  ComposerRoot,
  isSubmitKey,
  type ComposerOption,
  type ComposerPrimary,
} from '../composer/ComposerPlate.tsx'
import { ModelMenu, ModeMenu } from '../composer/Menus.tsx'
import { pickImagePaths } from '../composer/pickImages.ts'
import { extractClipboardImages, readClipboardImages } from '../composer/pasteImages.ts'
import { useImageDrop } from '../composer/useImageDrop.ts'
import { ChevronDownIcon, PlusIcon } from '../icons.tsx'
import { Tooltip } from '../primitives.tsx'
import { isBotRunning } from './botViewHelpers.ts'
import inputCss from '../composer/InputBar.module.css'
import css from './BotPage.module.css'

const BOT_SLASH_COMMANDS: ReadonlyArray<{ name: string; descZh: string; descEn: string }> = [
  { name: 'stop', descZh: '中止当前正在运行的 Bot 回合', descEn: 'Abort the running bot turn' },
  { name: 'new', descZh: '开启新的隔离会话上下文', descEn: 'Start a fresh session context' },
  { name: 'status', descZh: '查看当前 Bot 与会话状态', descEn: 'Show current bot and session status' },
  { name: 'model', descZh: '查看或切换当前 Bot 模型', descEn: 'Show or switch the bot model' },
  { name: 'help', descZh: '查看支持的 Bot 控制指令', descEn: 'List available bot control commands' },
]

function detectBotMention(text: string, caret: number): { start: number; end: number; query: string } | null {
  const before = text.slice(0, caret)
  const match = /(?:^|[\s(])@([A-Za-z0-9._-]*)$/.exec(before)
  if (match === null) return null
  const query = match[1] ?? ''
  return { start: caret - query.length - 1, end: caret, query }
}

function detectBotSlash(text: string): string | null {
  const match = /^\/([A-Za-z0-9_-]*)$/.exec(text)
  return match ? (match[1] ?? '') : null
}

function botModeFromSpec(spec: Record<string, unknown> | undefined): Mode {
  const caps = (spec?.capabilities ?? {}) as Record<string, unknown>
  if (caps.read_only === true) return 'plan'
  const interaction = (spec?.interaction ?? {}) as Record<string, unknown>
  const approval = (interaction.approval ?? {}) as Record<string, unknown>
  const raw = approval.mode
  if (raw === 'auto' || raw === 'plan' || raw === 'ask') return raw
  return 'ask'
}

function botModelFromSpec(spec: Record<string, unknown> | undefined): string | null {
  const runtime = (spec?.runtime ?? {}) as Record<string, unknown>
  if (typeof runtime.model === 'string' && runtime.model.trim()) return runtime.model.trim()
  return null
}

function botThinkingFromSpec(spec: Record<string, unknown> | undefined): string | null {
  const runtime = (spec?.runtime ?? {}) as Record<string, unknown>
  if (typeof runtime.thinking === 'string' && runtime.thinking.trim()) return runtime.thinking.trim()
  return null
}

function withBotRuntimePatch(
  spec: Record<string, unknown>,
  patch: { model?: string; thinking?: string; mode?: Mode },
): Record<string, unknown> {
  const next: Record<string, unknown> = { ...spec }
  const runtime = { ...((next.runtime ?? {}) as Record<string, unknown>) }
  if (patch.model !== undefined) runtime.model = patch.model
  if (patch.thinking !== undefined) runtime.thinking = patch.thinking
  next.runtime = runtime

  if (patch.mode !== undefined) {
    const caps = { ...((next.capabilities ?? {}) as Record<string, unknown>) }
    const interaction = { ...((next.interaction ?? {}) as Record<string, unknown>) }
    const approval = { ...((interaction.approval ?? {}) as Record<string, unknown>) }
    caps.read_only = patch.mode === 'plan'
    approval.mode = patch.mode === 'auto' ? 'auto' : patch.mode === 'plan' ? 'plan' : 'ask'
    interaction.approval = approval
    next.capabilities = caps
    next.interaction = interaction
  }
  return next
}

export function BotComposer({
  bots,
  enabledBots,
  defaultBotId,
  onDefaultBotChange,
  draft,
  onDraftChange,
  onSend,
  isExternal,
  sending,
}: {
  bots: BotSummary[]
  enabledBots: BotSummary[]
  defaultBotId: string
  onDefaultBotChange(botId: string): void
  draft: string
  onDraftChange(value: string): void
  onSend(text: string, mentions: string[], defaultBotId?: string, images?: string[]): Promise<boolean>
  isExternal: boolean
  sending: boolean
}): JSX.Element {
  const t = useT()
  const locale = useSettingsStore((s) => s.locale)
  const enterToSend = useSettingsStore((s) => s.enterToSend)
  const globalStatus = useStatusStore((s) => s.status)
  const catalogModels = useCatalogStore((s) => s.models)
  const saveBot = useBotStore((s) => s.saveBot)

  const [images, setImages] = useState<Array<{ id: string; name: string; path?: string; previewUrl?: string }>>([])
  const [cursor, setCursor] = useState(0)
  const [menu, setMenu] = useState<'model' | 'mode' | null>(null)
  const [activeIdx, setActiveIdx] = useState(0)
  const [dismissed, setDismissed] = useState(false)
  const textRef = useRef<HTMLTextAreaElement | null>(null)

  const addImages = (paths: string[]) => {
    setImages((prev) => {
      const seen = new Set(prev.map((item) => item.path ?? item.previewUrl ?? item.id))
      const added = paths
        .filter((p) => !seen.has(p))
        .map((p, idx) => {
          const isData = p.startsWith('data:')
          const name = isData ? `image-${prev.length + idx + 1}.png` : (p.split(/[\\/]/).pop() ?? p)
          return {
            id: `${Date.now()}-${prev.length + idx}-${name}`,
            name,
            path: isData ? undefined : p,
            previewUrl: isData ? p : undefined,
          }
        })
      return [...prev, ...added]
    })
  }
  const removeImage = (id: string) => {
    setImages((prev) => prev.filter((item) => item.id !== id))
  }
  useImageDrop(addImages)

  // Target bot whose model/mode chips are shown & edited: first @mentioned enabled bot, else default triage bot.
  const targetBot = useMemo(() => {
    const mentioned = draft.match(/@([A-Za-z0-9._-]+)/g) ?? []
    for (const token of mentioned) {
      const slug = token.slice(1).toLowerCase()
      const hit = enabledBots.find((b) => b.id.toLowerCase() === slug)
      if (hit) return hit
    }
    return enabledBots.find((b) => b.id === defaultBotId) ?? enabledBots[0] ?? bots[0] ?? null
  }, [draft, enabledBots, defaultBotId, bots])

  const targetSpec = targetBot?.spec
  const savedPrefs = globalStatus === null ? loadPrefs() : null
  const explicitModel = botModelFromSpec(targetSpec)
  const modelLabel = useMemo(() => {
    if (!explicitModel) return null
    const hit = catalogModels.find((m) => `${m.provider}/${m.id}` === explicitModel || m.id === explicitModel)
    return hit ? `${hit.id}` : explicitModel.split('/').pop() ?? explicitModel
  }, [explicitModel, catalogModels])

  const thinking = botThinkingFromSpec(targetSpec) ?? globalStatus?.thinking ?? savedPrefs?.thinking ?? null
  const mode: Mode = botModeFromSpec(targetSpec)
  const anyRunning = isBotRunning(targetBot) || enabledBots.some(isBotRunning)

  const mention = useMemo(() => detectBotMention(draft, cursor), [draft, cursor])
  const slashQuery = useMemo(() => (mention === null ? detectBotSlash(draft) : null), [draft, mention])

  const mentionOptions = useMemo<ComposerOption[]>(() => {
    if (mention === null) return []
    const q = mention.query.toLowerCase()
    return enabledBots
      .filter((b) => b.id.toLowerCase().includes(q) || (b.name ?? '').toLowerCase().includes(q))
      .map((b) => ({
        key: b.id,
        kind: 'skill',
        name: `@${b.id}`,
        desc: b.description || b.name || '',
      }))
  }, [mention, enabledBots])

  const slashOptions = useMemo<ComposerOption[]>(() => {
    if (slashQuery === null) return []
    const q = slashQuery.toLowerCase()
    return BOT_SLASH_COMMANDS.filter((c) => c.name.includes(q)).map((c) => ({
      key: c.name,
      kind: 'command',
      name: `/${c.name}`,
      desc: locale === 'zh' ? c.descZh : c.descEn,
    }))
  }, [slashQuery, locale])

  const mentionOpen = mention !== null && !dismissed && menu === null && mentionOptions.length > 0
  const slashOpen = slashQuery !== null && !dismissed && menu === null && slashOptions.length > 0
  const menuOpen = mentionOpen || slashOpen
  const options = mentionOpen ? mentionOptions : slashOptions
  const safeIdx = options.length === 0 ? -1 : Math.min(activeIdx, options.length - 1)

  const acceptOption = (index: number) => {
    const opt = options[index]
    if (!opt) return
    if (mentionOpen && mention !== null) {
      const insert = `@${opt.key} `
      const caret = mention.start + insert.length
      onDraftChange(draft.slice(0, mention.start) + insert + draft.slice(mention.end))
      setActiveIdx(0)
      requestAnimationFrame(() => {
        textRef.current?.focus()
        textRef.current?.setSelectionRange(caret, caret)
        setCursor(caret)
      })
      return
    }
    if (slashOpen) {
      onDraftChange(`/${opt.key} `)
      setActiveIdx(0)
      textRef.current?.focus()
    }
  }

  const patchTargetBot = (patch: { model?: string; thinking?: string; mode?: Mode }) => {
    if (!targetBot?.spec) return
    void saveBot(withBotRuntimePatch(targetBot.spec, patch))
  }

  const extractMentions = (text: string): string[] => {
    const out: string[] = []
    const seen = new Set<string>()
    const re = /@([A-Za-z0-9._-]+)/g
    for (const m of text.matchAll(re)) {
      const slug = m[1]
      if (!slug) continue
      const hit = enabledBots.find((b) => b.id.toLowerCase() === slug.toLowerCase())
      if (hit && !seen.has(hit.id)) {
        seen.add(hit.id)
        out.push(hit.id)
      }
    }
    return out
  }

  const doSubmit = async () => {
    if (isExternal || sending) return
    const text = draft.trim()
    if (!text && images.length === 0) return
    setMenu(null)
    const imagePaths = images
      .map((item) => item.path ?? item.previewUrl)
      .filter((p): p is string => typeof p === 'string' && p.length > 0)
    const mentions = extractMentions(text)
    const ok = await onSend(
      text,
      mentions,
      mentions.length === 0 ? defaultBotId || undefined : undefined,
      imagePaths.length > 0 ? imagePaths : undefined,
    )
    if (ok) {
      onDraftChange('')
      setImages([])
      setCursor(0)
      requestAnimationFrame(() => textRef.current?.focus())
    }
  }

  const doStop = () => {
    if (isExternal) return
    const target = targetBot?.id
    const cmd = target ? `@${target} /stop` : '/stop'
    void onSend(cmd, target ? [target] : [], target || defaultBotId || undefined)
  }

  const onKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (menuOpen) {
      if (event.key === 'ArrowDown') {
        event.preventDefault()
        setActiveIdx((i) => (i + 1) % options.length)
        return
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault()
        setActiveIdx((i) => (i - 1 + options.length) % options.length)
        return
      }
      if (event.key === 'Tab' || (event.key === 'Enter' && !event.shiftKey)) {
        event.preventDefault()
        acceptOption(safeIdx)
        return
      }
      if (event.key === 'Escape') {
        event.preventDefault()
        setDismissed(true)
        return
      }
    }
    if (isSubmitKey(event, enterToSend)) {
      event.preventDefault()
      void doSubmit()
      return
    }
    if (event.key === 'Escape' && anyRunning) {
      event.preventDefault()
      doStop()
    }
  }

  const empty = draft.trim() === '' && images.length === 0
  const primary: ComposerPrimary = anyRunning && empty
    ? { kind: 'stop', disabled: isExternal, onPress: doStop }
    : { kind: 'send', disabled: isExternal || sending || empty, onPress: () => void doSubmit() }

  return (
    <ComposerRoot>
      <div className={css.composerMeta}>
        <label className={css.triageLabel}>
          <span>{t('bot.room.defaultTriage')}</span>
          <select
            className={css.triageSelect}
            value={defaultBotId}
            onChange={(e) => onDefaultBotChange(e.target.value)}
            disabled={enabledBots.length === 0 || isExternal}
          >
            {enabledBots.length === 0 && <option value="">—</option>}
            {enabledBots.map((bot) => (
              <option key={bot.id} value={bot.id}>
                {bot.name || bot.id}
              </option>
            ))}
          </select>
        </label>
        <span className={css.mentionHint}>{t('bot.room.mentionHint')}</span>
      </div>

      <ComposerPlate
        value={draft}
        placeholder={t('bot.room.composer.placeholder')}
        inputRef={textRef}
        onChange={(value, caret) => {
          onDraftChange(value)
          setCursor(caret)
          setActiveIdx(0)
          setDismissed(false)
        }}
        onCaret={setCursor}
        onKeyDown={onKeyDown}
        onPaste={(event) => {
          const files = extractClipboardImages(event.clipboardData)
          if (files.length === 0) return
          const hasText = event.clipboardData.getData('text/plain').trim() !== ''
          if (!hasText) event.preventDefault()
          void readClipboardImages(files).then(({ dataUrls }) => {
            if (dataUrls.length > 0) addImages(dataUrls)
          })
        }}
        primary={primary}
        plateData={{ 'data-bot-composer-plate': '' }}
        menu={
          menuOpen ? (
            <ComposerMenu
              options={options}
              activeIndex={safeIdx}
              onHover={setActiveIdx}
              onPick={acceptOption}
            />
          ) : undefined
        }
        attachments={
          images.length > 0 ? (
            <ComposerAttachments items={images} onRemove={removeImage} />
          ) : undefined
        }
        leading={
          <>
            <Tooltip label={t('composer.attach')}>
              <button
                type="button"
                className={inputCss.add}
                aria-label={t('composer.attach')}
                disabled={isExternal}
                onClick={() => {
                  void pickImagePaths()
                    .then((paths) => {
                      if (paths.length > 0) addImages(paths)
                    })
                    .catch(() => {})
                }}
              >
                <PlusIcon size={14} />
              </button>
            </Tooltip>
            <span className={inputCss.anchor}>
              <button
                type="button"
                className={inputCss.chip}
                data-menu-trigger="model"
                disabled={isExternal || targetBot === null}
                onClick={() => setMenu((m) => (m === 'model' ? null : 'model'))}
              >
                <span className={inputCss.chipLabel}>{modelLabel ?? t('menu.model')}</span>
                {thinking && thinking !== 'off' && (
                  <span className={inputCss.thinkingBadge}>{thinking}</span>
                )}
                <ChevronDownIcon size={11} />
              </button>
              {menu === 'model' && (
                <div className={inputCss.menuLayer}>
                  <ModelMenu
                    thinking={thinking}
                    onThinkingPick={(level) => patchTargetBot({ thinking: level })}
                    onModelPick={(fullId) => patchTargetBot({ model: fullId })}
                    onClose={() => setMenu(null)}
                  />
                </div>
              )}
            </span>
          </>
        }
        trailing={
          <div className={inputCss.modes}>
            <span className={inputCss.anchor} data-align="right">
              <button
                type="button"
                className={clsx(inputCss.chip, inputCss.modeChip)}
                data-menu-trigger="mode"
                disabled={isExternal || targetBot === null}
                onClick={() => setMenu((m) => (m === 'mode' ? null : 'mode'))}
              >
                <span className={inputCss.chipLabel} data-mode={mode}>
                  {t(`status.mode.${mode}`)}
                </span>
                <ChevronDownIcon size={11} />
              </button>
              {menu === 'mode' && (
                <div className={inputCss.menuLayer}>
                  <ModeMenu
                    mode={mode}
                    onPick={(picked) => {
                      patchTargetBot({ mode: picked })
                      setMenu(null)
                    }}
                    onClose={() => setMenu(null)}
                  />
                </div>
              )}
            </span>
          </div>
        }
      />
    </ComposerRoot>
  )
}
