import { useMemo, useState } from 'react'
import clsx from 'clsx'
import { useT } from '../../i18n/locale'
import type { ProviderPreset } from '../../rpc/types'
import { ProviderEditor } from './ProviderEditor'
import {
  draftFromPreset,
  emptyCustomDraft,
  filterBuiltinPresets,
} from './providerForm'
import css from './ModelSettings.module.css'

interface Props {
  availableBuiltins: ProviderPreset[]
  onClose(): void
}

type AddTab = 'builtin' | 'custom'

export function AddProviderPanel({ availableBuiltins, onClose }: Props) {
  const t = useT()
  const [tab, setTab] = useState<AddTab>(
    availableBuiltins.length > 0 ? 'builtin' : 'custom',
  )
  const [query, setQuery] = useState('')
  const [selectedPreset, setSelectedPreset] = useState<ProviderPreset | null>(null)

  const filtered = useMemo(
    () => filterBuiltinPresets(availableBuiltins, query),
    [availableBuiltins, query],
  )

  return (
    <div className={css.addPanel} data-testid="add-provider-panel">
      <div className={css.tabBar} role="tablist">
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'builtin'}
          className={clsx(css.tabBtn, tab === 'builtin' && css.tabBtnActive)}
          onClick={() => setTab('builtin')}
        >
          {t('settings.providerTabBuiltin')}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'custom'}
          className={clsx(css.tabBtn, tab === 'custom' && css.tabBtnActive)}
          onClick={() => setTab('custom')}
        >
          {t('settings.providerTabCustom')}
        </button>
      </div>

      {tab === 'builtin' ? (
        selectedPreset ? (
          <div className={css.presetEditorWrap}>
            <button
              type="button"
              className={css.backLink}
              onClick={() => setSelectedPreset(null)}
            >
              {t('settings.providerBackToBuiltins')}
            </button>
            <ProviderEditor
              key={selectedPreset.id}
              initial={draftFromPreset(selectedPreset)}
              isNew
              onDone={onClose}
              onCancel={onClose}
            />
          </div>
        ) : (
          <div className={css.presetPicker}>
            <input
              className={css.input}
              type="text"
              value={query}
              placeholder={t('settings.providerSearchBuiltin')}
              onChange={(e) => setQuery(e.target.value)}
            />
            {filtered.length === 0 ? (
              <div className={css.empty}>{t('settings.providerNoBuiltinMatch')}</div>
            ) : (
              <div className={css.presetList}>
                {filtered.map((preset) => (
                  <button
                    key={preset.id}
                    type="button"
                    className={css.presetRow}
                    onClick={() => setSelectedPreset(preset)}
                  >
                    <span className={css.monogram} aria-hidden>
                      {preset.name.trim().slice(0, 1).toUpperCase()}
                    </span>
                    <span className={css.presetCopy}>
                      <span className={css.name}>{preset.name}</span>
                      <span className={css.meta}>
                        <span className={css.urlText}>{preset.base_url}</span>
                        <span>·</span>
                        <span>
                          {t('settings.modelCount', { count: preset.models.length })}
                        </span>
                      </span>
                    </span>
                  </button>
                ))}
              </div>
            )}
            <div className={css.editorFooter}>
              <div />
              <button type="button" className={css.action} onClick={onClose}>
                {t('settings.cancelKey')}
              </button>
            </div>
          </div>
        )
      ) : (
        <ProviderEditor
          key="new-custom"
          initial={emptyCustomDraft()}
          isNew
          onDone={onClose}
          onCancel={onClose}
        />
      )}
    </div>
  )
}
