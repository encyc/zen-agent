import { useState } from 'react'
import { useAppStore } from '../../state/appStore'
import { useT } from '../../i18n/locale'
import {
  ADAPTER_OPTIONS,
  makeDefaultModel,
  mergeFetchedModels,
  type ModelDraft,
} from './providerForm'
import css from './ModelSettings.module.css'

interface Props {
  models: ModelDraft[]
  baseUrl: string
  adapter: string
  providerId?: string
  apiKey?: string
  readOnly: boolean
  onChange(models: ModelDraft[]): void
}

function formatK(tokens: number): string {
  return tokens >= 1024 ? `${Math.round(tokens / 1024)}K` : `${tokens}`
}

export function ModelListEditor({
  models,
  baseUrl,
  adapter,
  providerId,
  apiKey,
  readOnly,
  onChange,
}: Props) {
  const t = useT()
  const fetchProviderModels = useAppStore((s) => s.fetchProviderModels)
  const [newModelId, setNewModelId] = useState('')
  const [expandedIdx, setExpandedIdx] = useState<number | null>(null)
  const [fetching, setFetching] = useState(false)
  const [fetched, setFetched] = useState<string[] | null>(null)
  const [fetchFilter, setFetchFilter] = useState('')
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [fetchNotice, setFetchNotice] = useState('')

  function addManual() {
    const id = newModelId.trim()
    if (!id || readOnly) return
    if (models.some((m) => m.id.trim() === id)) {
      setNewModelId('')
      return
    }
    const defaultAdapter = adapter ? '' : 'openai-completions'
    onChange([...models, makeDefaultModel(id, defaultAdapter)])
    setNewModelId('')
  }

  function updateModel(index: number, patch: Partial<ModelDraft>) {
    onChange(models.map((m, i) => (i === index ? { ...m, ...patch } : m)))
  }

  function removeModel(index: number) {
    onChange(models.filter((_, i) => i !== index))
    if (expandedIdx === index) {
      setExpandedIdx(null)
    } else if (expandedIdx !== null && expandedIdx > index) {
      setExpandedIdx(expandedIdx - 1)
    }
  }

  async function handleFetch() {
    if (fetching || !baseUrl.trim()) return
    setFetching(true)
    setFetchNotice('')
    setFetched(null)
    setSelected(new Set())
    try {
      const res = await fetchProviderModels({
        base_url: baseUrl.trim(),
        adapter,
        ...(providerId ? { provider_id: providerId } : {}),
        ...(apiKey?.trim() ? { api_key: apiKey.trim() } : {}),
      })
      if (res && res.ok === true && res.supported === true) {
        const list = (res.models as string[]) ?? []
        if (list.length === 0) {
          setFetchNotice(t('settings.providerFetchEmpty'))
        } else {
          setFetched(list)
        }
      } else {
        const msg =
          typeof res?.message === 'string' && res.message
            ? res.message
            : 'unsupported'
        setFetchNotice(t('settings.providerFetchUnsupported', { message: msg }))
      }
    } catch (err) {
      setFetchNotice(
        t('settings.providerFetchUnsupported', {
          message: err instanceof Error ? err.message : String(err),
        }),
      )
    } finally {
      setFetching(false)
    }
  }

  function togglePick(id: string) {
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  function applyPicked() {
    if (selected.size === 0) return
    const defaultAdapter = adapter ? '' : 'openai-completions'
    onChange(mergeFetchedModels(models, [...selected], defaultAdapter))
    setFetched(null)
    setSelected(new Set())
    setFetchFilter('')
  }

  const existingIds = new Set(models.map((m) => m.id.trim()))
  const visibleFetched = (fetched ?? []).filter((id) =>
    id.toLowerCase().includes(fetchFilter.trim().toLowerCase()),
  )

  return (
    <div className={css.fieldBlock}>
      <div className={css.modelsHeader}>
        <span className={css.fieldLabel}>
          {t('settings.providerModelsLabel')} ({models.length})
        </span>
        {!readOnly ? (
          <button
            type="button"
            className={css.action}
            disabled={fetching || !baseUrl.trim()}
            onClick={() => void handleFetch()}
          >
            {fetching
              ? t('settings.providerFetchingModels')
              : t('settings.providerFetchModels')}
          </button>
        ) : null}
      </div>

      {fetchNotice ? <div className={css.hint}>{fetchNotice}</div> : null}

      {fetched ? (
        <div className={css.fetchBox}>
          <input
            className={css.input}
            type="text"
            value={fetchFilter}
            placeholder={t('settings.providerModelsLabel')}
            onChange={(e) => setFetchFilter(e.target.value)}
          />
          <div className={css.fetchList}>
            {visibleFetched.map((id) => {
              const already = existingIds.has(id)
              const checked = already || selected.has(id)
              return (
                <label key={id} className={css.fetchOption}>
                  <input
                    type="checkbox"
                    checked={checked}
                    disabled={already}
                    onChange={() => togglePick(id)}
                  />
                  <span>{id}</span>
                </label>
              )
            })}
          </div>
          <div className={css.fetchActions}>
            <button
              type="button"
              className={css.primary}
              disabled={selected.size === 0}
              onClick={applyPicked}
            >
              {t('settings.providerFetchAddSelected', { count: selected.size })}
            </button>
            <button
              type="button"
              className={css.action}
              onClick={() => {
                setFetched(null)
                setSelected(new Set())
              }}
            >
              {t('settings.providerFetchClose')}
            </button>
          </div>
        </div>
      ) : null}

      <div className={css.modelList}>
        {models.map((model, idx) => {
          const isAdv = expandedIdx === idx
          return (
            <div key={idx} className={css.modelRowWrap}>
              <div className={css.modelRow}>
                <input
                  className={css.modelIdInput}
                  type="text"
                  value={model.id}
                  disabled={readOnly}
                  spellCheck={false}
                  onChange={(e) => updateModel(idx, { id: e.target.value })}
                />
                <span className={css.modelBadges}>
                  <span className={css.source}>{formatK(model.context_window)}</span>
                  {model.reasoning ? (
                    <span className={css.source}>
                      {t('settings.providerModelReasoning')}
                    </span>
                  ) : null}
                  {model.supports_vision ? (
                    <span className={css.source}>
                      {t('settings.providerModelVision')}
                    </span>
                  ) : null}
                </span>
                {!readOnly ? (
                  <div className={css.modelRowActions}>
                    <button
                      type="button"
                      className={css.action}
                      onClick={() => setExpandedIdx(isAdv ? null : idx)}
                    >
                      {t('settings.providerModelAdvanced')}
                    </button>
                    <button
                      type="button"
                      className={css.action}
                      onClick={() => removeModel(idx)}
                    >
                      {t('settings.providerModelDelete')}
                    </button>
                  </div>
                ) : null}
              </div>
              {isAdv && !readOnly ? (
                <div className={css.modelAdvanced}>
                  <label className={css.advField}>
                    <span>{t('settings.providerModelContextWindow')}</span>
                    <input
                      className={css.input}
                      type="number"
                      min={1}
                      value={model.context_window}
                      onChange={(e) =>
                        updateModel(idx, {
                          context_window: Math.max(1, Number(e.target.value) || 128000),
                        })
                      }
                    />
                  </label>
                  <label className={css.advField}>
                    <span>{t('settings.providerModelMaxTokens')}</span>
                    <input
                      className={css.input}
                      type="number"
                      min={1}
                      value={model.max_tokens}
                      onChange={(e) =>
                        updateModel(idx, {
                          max_tokens: Math.max(1, Number(e.target.value) || 16384),
                        })
                      }
                    />
                  </label>
                  <label className={css.advField}>
                    <span>{t('settings.providerModelAdapter')}</span>
                    <select
                      className={css.input}
                      value={model.adapter}
                      onChange={(e) => updateModel(idx, { adapter: e.target.value })}
                    >
                      <option value="">{adapter || '—'}</option>
                      {ADAPTER_OPTIONS.map((opt) => (
                        <option key={opt.value} value={opt.value}>
                          {opt.label}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className={css.advField}>
                    <span>{t('settings.providerModelBaseUrl')}</span>
                    <input
                      className={css.input}
                      type="text"
                      value={model.base_url}
                      placeholder={baseUrl}
                      onChange={(e) => updateModel(idx, { base_url: e.target.value })}
                    />
                  </label>
                  <div className={css.advChecks}>
                    <label className={css.checkLabel}>
                      <input
                        type="checkbox"
                        checked={model.reasoning}
                        onChange={(e) => updateModel(idx, { reasoning: e.target.checked })}
                      />
                      <span>{t('settings.providerModelReasoning')}</span>
                    </label>
                    <label className={css.checkLabel}>
                      <input
                        type="checkbox"
                        checked={model.supports_vision}
                        onChange={(e) =>
                          updateModel(idx, { supports_vision: e.target.checked })
                        }
                      />
                      <span>{t('settings.providerModelVision')}</span>
                    </label>
                  </div>
                </div>
              ) : null}
            </div>
          )
        })}
      </div>

      {!readOnly ? (
        <div className={css.quickAdd}>
          <input
            className={css.input}
            type="text"
            value={newModelId}
            placeholder={t('settings.providerModelIdPlaceholder')}
            spellCheck={false}
            onChange={(e) => setNewModelId(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault()
                addManual()
              }
            }}
          />
          <button
            type="button"
            className={css.action}
            disabled={!newModelId.trim()}
            onClick={addManual}
          >
            {t('settings.providerModelAdd')}
          </button>
        </div>
      ) : null}
    </div>
  )
}
