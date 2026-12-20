/** Right-hand inspector drawer for one-click project Skills directory import:
 * directory path input, LLM/fallback mode toggle, preview checklist with
 * editable names/descriptions/shared skills, and batch create button. */

import { useId, useState } from 'react'
import { useT } from '../../i18n/locale.ts'
import { useBotStore, type BotImportScanResult } from '../../state/botStore.ts'
import { FolderIcon } from '../icons.tsx'
import { pickProjectFolder } from '../sessions/fileDialog.ts'
import {
  buildApplyImportPayload,
  initImportDraftSelections,
  toggleImportDraftSelected,
  toggleImportDraftSharedSkill,
  updateImportDraftField,
  type ImportDraftSelection,
} from './botDrawerHelpers.ts'
import css from './BotPage.module.css'

export interface BotImportDrawerProps {
  onApplied(count: number): void
}

export function BotImportDrawer({ onApplied }: BotImportDrawerProps): JSX.Element {
  const t = useT()
  const dirInputId = useId()
  const [directory, setDirectory] = useState('')
  const [useLlm, setUseLlm] = useState(true)
  const [scanning, setScanning] = useState(false)
  const [applying, setApplying] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [scanResult, setScanResult] = useState<BotImportScanResult | null>(null)
  const [items, setItems] = useState<ImportDraftSelection[]>([])

  const handleScan = async (): Promise<void> => {
    const dir = directory.trim()
    if (!dir) {
      setError(t('bot.import.dirRequired'))
      return
    }
    setScanning(true)
    setError(null)
    const res = await useBotStore.getState().scanDirectory(dir, useLlm)
    setScanning(false)
    if (!res) {
      setError(useBotStore.getState().notice ?? 'Scan failed')
      return
    }
    setScanResult(res)
    setItems(initImportDraftSelections(res))
  }

  const handleApply = async (): Promise<void> => {
    const drafts = buildApplyImportPayload(items)
    if (drafts.length === 0) return
    setApplying(true)
    setError(null)
    const count = await useBotStore.getState().applyImport(drafts)
    setApplying(false)
    if (count === null) {
      setError(useBotStore.getState().notice ?? 'Import failed')
      return
    }
    onApplied(count)
  }

  const selectedCount = items.filter((item) => item.selected).length
  const sharedPool = scanResult?.shared_skills ?? []
  const isLlmMode = scanResult?.mode === 'llm'

  return (
    <div className={css.drawerStack}>
      <div className={css.fieldGroup}>
        <label className={css.fieldLabel} htmlFor={dirInputId}>
          {t('bot.import.directory')}
        </label>
        <div className={css.inputWithBtn}>
          <input
            id={dirInputId}
            className={css.fieldInput}
            value={directory}
            placeholder={t('bot.import.directoryPlaceholder')}
            onChange={(e) => setDirectory(e.target.value)}
          />
          <button
            type="button"
            className={css.actionBtn}
            title={t('bot.editor.browse')}
            aria-label={t('bot.editor.browse')}
            onClick={() => {
              void pickProjectFolder().then((picked) => {
                if (picked) setDirectory(picked)
              })
            }}
          >
            <FolderIcon size={13} />
            <span>{t('bot.editor.browse')}</span>
          </button>
        </div>
      </div>

      <div className={css.modeToggleRow} role="group" aria-label="Import mode">
        <button
          type="button"
          className={useLlm ? css.actionBtnPrimary : css.actionBtn}
          aria-pressed={useLlm}
          onClick={() => setUseLlm(true)}
        >
          {t('bot.import.mode.llm')}
        </button>
        <button
          type="button"
          className={!useLlm ? css.actionBtnPrimary : css.actionBtn}
          aria-pressed={!useLlm}
          onClick={() => setUseLlm(false)}
        >
          {t('bot.import.mode.fallback')}
        </button>
      </div>

      <button
        type="button"
        className={css.primary}
        disabled={scanning || applying}
        onClick={() => void handleScan()}
      >
        {t(scanning ? 'bot.import.scanning' : 'bot.import.scan')}
      </button>

      {error !== null && <p className={css.error}>{error}</p>}

      {scanResult !== null && (
        <div className={css.drawerStack}>
          <div className={css.drawerRowLine}>
            <span className={css.sourceBadge} data-tone={isLlmMode ? 'feishu' : 'default'}>
              {t(isLlmMode ? 'bot.import.modeBadge.llm' : 'bot.import.modeBadge.fallback')}
            </span>
            <span className={css.meta}>
              {t('bot.import.skillsCount', { n: scanResult.skills.length })}
            </span>
          </div>

          {scanResult.warning && (
            <p className={css.hint}>
              {t('bot.import.warning', { message: scanResult.warning })}
            </p>
          )}

          {items.length === 0 ? (
            <p className={css.empty}>{t('bot.import.empty')}</p>
          ) : (
            <>
              <div className={css.drawerStack}>
                {items.map((item, idx) => (
                  <div
                    key={item.draft.id || idx}
                    className={css.drawerSubCard}
                    data-selected={item.selected || undefined}
                  >
                    <label className={css.checkRow}>
                      <input
                        type="checkbox"
                        checked={item.selected}
                        onChange={() => setItems((prev) => toggleImportDraftSelected(prev, idx))}
                      />
                      <code className={css.meta}>{item.draft.id}</code>
                    </label>
                    <input
                      className={css.fieldInput}
                      value={item.draft.name}
                      aria-label={t('bot.import.draftName')}
                      placeholder={t('bot.import.draftName')}
                      onChange={(e) =>
                        setItems((prev) =>
                          updateImportDraftField(prev, idx, { name: e.target.value }),
                        )
                      }
                    />
                    <input
                      className={css.fieldInput}
                      value={item.draft.description}
                      aria-label={t('bot.import.draftDesc')}
                      placeholder={t('bot.import.draftDesc')}
                      onChange={(e) =>
                        setItems((prev) =>
                          updateImportDraftField(prev, idx, { description: e.target.value }),
                        )
                      }
                    />
                    {item.draft.skills_allow.length > 0 && (
                      <div className={css.chipRow}>
                        {item.draft.skills_allow.map((sk) => (
                          <span key={sk} className={css.skillChip}>
                            {sk}
                          </span>
                        ))}
                      </div>
                    )}
                    {sharedPool.length > 0 && (
                      <div className={css.fieldGroup}>
                        <span className={css.meta}>{t('bot.import.sharedSkills')}</span>
                        <div className={css.chipRow}>
                          {sharedPool.map((sk) => {
                            const active = item.sharedSkills.includes(sk)
                            return (
                              <button
                                key={sk}
                                type="button"
                                className={active ? css.skillChipActive : css.skillChip}
                                aria-pressed={active}
                                onClick={() =>
                                  setItems((prev) =>
                                    toggleImportDraftSharedSkill(prev, idx, sk),
                                  )
                                }
                              >
                                {sk}
                              </button>
                            )
                          })}
                        </div>
                      </div>
                    )}
                  </div>
                ))}
              </div>

              <button
                type="button"
                className={css.primary}
                disabled={applying || selectedCount === 0}
                onClick={() => void handleApply()}
              >
                {t(applying ? 'bot.import.applying' : 'bot.import.apply', {
                  n: selectedCount,
                })}
              </button>
            </>
          )}
        </div>
      )}
    </div>
  )
}
