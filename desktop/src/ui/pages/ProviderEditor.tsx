import { useState, type FormEvent } from 'react'
import { useAppStore } from '../../state/appStore'
import { useT } from '../../i18n/locale'
import { ModelListEditor } from './ModelListEditor'
import {
  ADAPTER_OPTIONS,
  buildSavePayload,
  validateProviderDraft,
  type ProviderDraft,
} from './providerForm'
import css from './ModelSettings.module.css'

interface Props {
  initial: ProviderDraft
  isNew?: boolean
  onDone(): void
  onCancel(): void
}

export function ProviderEditor({ initial, isNew = false, onDone, onCancel }: Props) {
  const t = useT()
  const saveProvider = useAppStore((s) => s.saveProvider)
  const deleteProvider = useAppStore((s) => s.deleteProvider)
  const resetProvider = useAppStore((s) => s.resetProvider)

  const [draft, setDraft] = useState<ProviderDraft>(initial)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [armedDelete, setArmedDelete] = useState(false)

  const readOnly = draft.readOnly

  async function handleSave(event: FormEvent) {
    event.preventDefault()
    if (busy || readOnly) return
    const invalidKey = validateProviderDraft(draft)
    if (invalidKey) {
      if (invalidKey === 'settings.providerValidationDuplicateModel') {
        const seen = new Set<string>()
        const dup = draft.models.find((m) => {
          const id = m.id.trim()
          if (seen.has(id)) return true
          seen.add(id)
          return false
        })
        setError(t(invalidKey as never, { id: dup?.id.trim() ?? '' }))
      } else {
        setError(t(invalidKey as never))
      }
      return
    }
    setBusy(true)
    setError('')
    try {
      const frame = await saveProvider(buildSavePayload(draft))
      if (frame.type === 'result' && frame.ok) {
        onDone()
      } else {
        setError(
          typeof frame.message === 'string' && frame.message
            ? frame.message
            : t('settings.providerSaveFailed'),
        )
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  async function handleReset(clearKey: boolean) {
    if (busy || !draft.providerId) return
    setBusy(true)
    setError('')
    try {
      const frame = await resetProvider(draft.providerId, clearKey)
      if (frame.type === 'result' && frame.ok) {
        onDone()
      } else if (typeof frame.message === 'string') {
        setError(frame.message)
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  async function handleDelete() {
    if (busy || !draft.providerId) return
    if (!armedDelete) {
      setArmedDelete(true)
      return
    }
    setBusy(true)
    setError('')
    try {
      const frame = await deleteProvider(draft.providerId)
      if (frame.type === 'result' && frame.ok) {
        onDone()
      } else if (typeof frame.message === 'string') {
        setError(frame.message)
        setArmedDelete(false)
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      setArmedDelete(false)
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className={css.formStack} onSubmit={(e) => void handleSave(e)}>
      {readOnly ? (
        <div className={css.hint}>{t('settings.providerProjectReadOnly')}</div>
      ) : null}
      {!readOnly && draft.projectOverridden ? (
        <div className={css.hint}>{t('settings.providerProjectOverridden')}</div>
      ) : null}

      {draft.kind === 'custom' ? (
        <div className={css.fieldRow}>
          <label className={css.fieldLabel}>
            {t('settings.providerNameLabel')}
            <input
              className={css.input}
              type="text"
              value={draft.name}
              disabled={readOnly}
              placeholder={t('settings.providerNamePlaceholder')}
              onChange={(e) => setDraft({ ...draft, name: e.target.value })}
            />
          </label>
          <label className={css.fieldLabel}>
            {t('settings.providerAdapterLabel')}
            <select
              className={css.input}
              value={draft.adapter}
              disabled={readOnly}
              onChange={(e) => setDraft({ ...draft, adapter: e.target.value })}
            >
              {ADAPTER_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </label>
        </div>
      ) : null}

      <label className={css.fieldLabel}>
        {t('settings.providerBaseUrlLabel')}
        <input
          className={css.input}
          type="text"
          value={draft.baseUrl}
          disabled={readOnly}
          spellCheck={false}
          placeholder={t('settings.providerBaseUrlPlaceholder')}
          onChange={(e) => setDraft({ ...draft, baseUrl: e.target.value })}
        />
      </label>

      {!readOnly ? (
        <div className={css.fieldBlock}>
          <span className={css.fieldLabel}>{t('settings.providerApiKeyLabel')}</span>
          <div className={css.keyRow}>
            <input
              className={css.input}
              type="password"
              value={draft.apiKey}
              autoComplete="off"
              spellCheck={false}
              placeholder={
                draft.hasStoredKey && !draft.clearApiKey
                  ? t('settings.providerKeyKeepHint')
                  : draft.kind === 'custom'
                    ? t('settings.providerKeyOptionalHint')
                    : t('settings.keyPlaceholder')
              }
              onChange={(e) =>
                setDraft({ ...draft, apiKey: e.target.value, clearApiKey: false })
              }
            />
            {draft.hasStoredKey && !draft.clearApiKey ? (
              <button
                type="button"
                className={css.action}
                onClick={() => setDraft({ ...draft, apiKey: '', clearApiKey: true })}
              >
                {t('settings.clearKey')}
              </button>
            ) : null}
          </div>
        </div>
      ) : null}

      <ModelListEditor
        models={draft.models}
        baseUrl={draft.baseUrl}
        adapter={draft.adapter}
        providerId={draft.providerId}
        apiKey={draft.apiKey}
        readOnly={readOnly}
        onChange={(models) => setDraft({ ...draft, models })}
      />

      {error ? <div className={css.error}>{error}</div> : null}

      <div className={css.editorFooter}>
        <div className={css.footerLeft}>
          {!isNew && !readOnly && draft.kind === 'builtin' && draft.customized ? (
            <button
              type="button"
              className={css.action}
              disabled={busy}
              onClick={() => void handleReset(false)}
            >
              {t('settings.providerResetDefault')}
            </button>
          ) : null}
          {!isNew && !readOnly && draft.kind === 'builtin' ? (
            <button
              type="button"
              className={css.action}
              disabled={busy || draft.hasEnvKey}
              title={draft.hasEnvKey ? t('settings.envSource') : undefined}
              onClick={() => void handleReset(true)}
            >
              {t('settings.providerRemove')}
            </button>
          ) : null}
          {!isNew && !readOnly && draft.kind === 'custom' ? (
            <button
              type="button"
              className={css.dangerAction}
              disabled={busy}
              onClick={() => void handleDelete()}
            >
              {armedDelete
                ? t('settings.providerDeleteConfirm')
                : t('settings.providerDelete')}
            </button>
          ) : null}
        </div>
        <div className={css.footerRight}>
          <button type="button" className={css.action} onClick={onCancel}>
            {t('settings.cancelKey')}
          </button>
          {!readOnly ? (
            <button type="submit" className={css.primary} disabled={busy}>
              {t('settings.saveKey')}
            </button>
          ) : null}
        </div>
      </div>
    </form>
  )
}
