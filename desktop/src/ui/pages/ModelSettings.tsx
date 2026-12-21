/** Model & Search Provider management.
 * Model providers show only configured/customized items with inline accordion
 * editing and a 2-tab "+ Add Provider" panel (Built-in / Custom). */

import { useEffect, useState, type FormEvent } from 'react'
import clsx from 'clsx'
import { useAppStore } from '../../state/appStore'
import { useProvidersStore } from '../../state/providersStore'
import { useSecretsStore } from '../../state/stores'
import { useT } from '../../i18n/locale'
import type { ProviderItem, ProviderPreset, SecretProviderRow } from '../../rpc/types'
import { AddProviderPanel } from './AddProviderPanel'
import { ProviderEditor } from './ProviderEditor'
import { draftFromProvider } from './providerForm'
import {
  ROUTER_TIERS,
  buildRouterSavePayload,
  filterGlobalTierModels,
  routerTierWarnings,
  type RouterConfig,
  type RouterTier,
} from './routerForm'
import css from './ModelSettings.module.css'

type Feedback =
  | { kind: 'testing' }
  | { kind: 'ok' }
  | { kind: 'failed'; message: string }

function messageOf(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

function ModelProviderCard({
  row,
  expanded,
  onToggle,
}: {
  row: ProviderItem
  expanded: boolean
  onToggle(): void
}) {
  const t = useT()
  const testSecret = useAppStore((state) => state.testSecret)
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState<Feedback | null>(null)

  useEffect(() => {
    setFeedback(null)
  }, [row.configured, row.base_url, row.source])

  async function test() {
    if (busy) return
    setBusy(true)
    setFeedback({ kind: 'testing' })
    try {
      const frame = await testSecret('model', row.id)
      if (frame.type === 'result' && frame.ok && frame.connected === true) {
        setFeedback({ kind: 'ok' })
      } else {
        setFeedback({ kind: 'failed', message: messageOf(frame.message) })
      }
    } catch (cause) {
      setFeedback({
        kind: 'failed',
        message: cause instanceof Error ? cause.message : String(cause),
      })
    } finally {
      setBusy(false)
    }
  }

  const keyLabel =
    row.api_key_env === ''
      ? t('settings.providerKeyless')
      : row.configured
        ? t('settings.configured')
        : t('settings.notConfigured')

  return (
    <div
      className={css.provider}
      data-provider={row.id}
      data-scope="model"
      data-configured={row.configured || undefined}
    >
      <span className={css.monogram} aria-hidden>
        {row.name.trim().slice(0, 1).toUpperCase()}
      </span>
      <div className={css.copy}>
        <div className={css.name}>
          <span>{row.name}</span>
          {row.current ? (
            <span className={css.current}>{t('settings.currentProvider')}</span>
          ) : null}
          {row.kind === 'custom' ? (
            <span className={css.source}>{t('settings.providerCustomBadge')}</span>
          ) : null}
          {row.customized ? (
            <span className={css.source}>{t('settings.providerModifiedBadge')}</span>
          ) : null}
          {row.source_layer === 'project' ? (
            <span className={css.source}>{t('settings.providerProjectBadge')}</span>
          ) : null}
        </div>
        <div className={css.meta}>
          <span className={css.urlText} title={row.base_url}>
            {row.base_url}
          </span>
          <span>·</span>
          <span>{t('settings.modelCount', { count: row.models.length })}</span>
          <span>·</span>
          <span className={clsx(css.status, row.configured && css.statusOn)}>
            {keyLabel}
          </span>
          {row.configured && row.source === 'env' ? (
            <span className={css.source}>{t('settings.envSource')}</span>
          ) : null}
        </div>
      </div>
      <div className={css.actions}>
        <button type="button" className={css.action} onClick={onToggle}>
          {expanded
            ? t('settings.providerCollapse')
            : t('settings.providerConfigure')}
        </button>
        <button
          type="button"
          className={css.action}
          disabled={!row.configured || busy}
          onClick={() => void test()}
        >
          {feedback?.kind === 'testing'
            ? t('settings.testing')
            : t('settings.testConnection')}
        </button>
      </div>
      {expanded ? (
        <div className={css.accordionBody}>
          <ProviderEditor
            key={`${row.id}-${row.base_url}-${row.models.map((m) => m.id).join(',')}-${row.source}`}
            initial={draftFromProvider(row)}
            onDone={onToggle}
            onCancel={onToggle}
          />
        </div>
      ) : null}
      {feedback?.kind === 'ok' ? (
        <div className={css.ok}>{t('settings.connected')}</div>
      ) : null}
      {feedback?.kind === 'failed' ? (
        <div className={css.error}>
          {t('settings.connectionFailed', { message: feedback.message })}
        </div>
      ) : null}
    </div>
  )
}

function SearchProviderRow({ row }: { row: SecretProviderRow }) {
  const t = useT()
  const saveSecret = useAppStore((state) => state.saveSecret)
  const clearSecret = useAppStore((state) => state.clearSecret)
  const testSecret = useAppStore((state) => state.testSecret)
  const [editing, setEditing] = useState(false)
  const [value, setValue] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [feedback, setFeedback] = useState<Feedback | null>(null)

  function beginEdit() {
    setValue('')
    setError('')
    setEditing(true)
  }

  async function save(event: FormEvent) {
    event.preventDefault()
    const key = value.trim()
    if (!key || busy) return
    setBusy(true)
    setError('')
    try {
      const frame = await saveSecret(row.env, key)
      if (frame.type === 'result' && frame.ok) {
        setEditing(false)
        setValue('')
        setFeedback(null)
      } else {
        setError(
          messageOf(frame.message) || t('settings.connectionFailed', { message: '' }),
        )
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setBusy(false)
    }
  }

  async function clear() {
    if (busy) return
    setBusy(true)
    setError('')
    setFeedback(null)
    try {
      await clearSecret(row.env)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setBusy(false)
    }
  }

  async function test() {
    if (busy) return
    setBusy(true)
    setError('')
    setFeedback({ kind: 'testing' })
    try {
      const frame = await testSecret('search', row.id)
      if (frame.type === 'result' && frame.ok && frame.connected === true) {
        setFeedback({ kind: 'ok' })
      } else {
        setFeedback({ kind: 'failed', message: messageOf(frame.message) })
      }
    } catch (cause) {
      setFeedback({
        kind: 'failed',
        message: cause instanceof Error ? cause.message : String(cause),
      })
    } finally {
      setBusy(false)
    }
  }

  return (
    <div
      className={css.provider}
      data-provider={row.id}
      data-scope="search"
      data-configured={row.configured || undefined}
    >
      <span className={css.monogram} aria-hidden>
        {row.name.trim().slice(0, 1).toUpperCase()}
      </span>
      <div className={css.copy}>
        <div className={css.name}>{row.name}</div>
        <div className={css.meta}>
          <span>{row.env}</span>
          <span className={clsx(css.status, row.configured && css.statusOn)}>
            {row.configured ? t('settings.configured') : t('settings.notConfigured')}
          </span>
          {row.configured && row.source === 'env' ? (
            <span className={css.source}>{t('settings.envSource')}</span>
          ) : null}
        </div>
      </div>
      <div className={css.actions}>
        <button type="button" className={css.action} onClick={beginEdit}>
          {row.configured ? t('settings.changeKey') : t('settings.setKey')}
        </button>
        {row.configured ? (
          <button type="button" className={css.action} onClick={() => void clear()}>
            {t('settings.clearKey')}
          </button>
        ) : null}
        <button
          type="button"
          className={css.action}
          disabled={!row.configured || busy}
          onClick={() => void test()}
        >
          {feedback?.kind === 'testing'
            ? t('settings.testing')
            : t('settings.testConnection')}
        </button>
      </div>
      {editing ? (
        <form className={css.editor} onSubmit={(event) => void save(event)}>
          <input
            className={css.input}
            type="password"
            value={value}
            placeholder={t('settings.keyPlaceholder')}
            aria-label={t('settings.setKey')}
            autoFocus
            spellCheck={false}
            autoComplete="off"
            onChange={(event) => setValue(event.target.value)}
          />
          <button type="submit" className={css.primary} disabled={busy || !value.trim()}>
            {t('settings.saveKey')}
          </button>
          <button
            type="button"
            className={css.action}
            onClick={() => {
              setEditing(false)
              setValue('')
              setError('')
            }}
          >
            {t('settings.cancelKey')}
          </button>
          <div className={css.hint}>{t('settings.keyHint')}</div>
        </form>
      ) : null}
      {feedback?.kind === 'ok' ? (
        <div className={css.ok}>{t('settings.connected')}</div>
      ) : null}
      {feedback?.kind === 'failed' ? (
        <div className={css.error}>
          {t('settings.connectionFailed', { message: feedback.message })}
        </div>
      ) : null}
      {error ? <div className={css.error}>{error}</div> : null}
    </div>
  )
}

function ModelRouterCard({
  providers,
  presets,
  router,
  onSaved,
  onRollback,
}: {
  providers: ProviderItem[]
  presets: ProviderPreset[]
  router: RouterConfig
  onSaved(router: RouterConfig, applyPending: boolean): void
  onRollback(router: RouterConfig): void
}) {
  const t = useT()
  const saveRouter = useAppStore((state) => state.saveRouter)
  const [draft, setDraft] = useState<RouterConfig>(router)
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState('')
  const [error, setError] = useState('')

  useEffect(() => {
    setDraft(router)
  }, [router])

  const options = filterGlobalTierModels(providers, presets)
  const warnings = routerTierWarnings(draft, providers, presets)
  const tierLabel: Record<RouterTier, string> = {
    fast: t('settings.routerFast'),
    balanced: t('settings.routerBalanced'),
    strong: t('settings.routerStrong'),
  }

  async function persist(next: RouterConfig) {
    if (busy) return
    setBusy(true)
    setFeedback('')
    setError('')
    try {
      const payload = buildRouterSavePayload(next)
      const frame = await saveRouter({
        enabled: payload.enabled,
        fast: payload.fast,
        balanced: payload.balanced,
        strong: payload.strong,
      })
      if (frame.type === 'result' && frame.ok) {
        setFeedback(
          frame.apply_pending === true
            ? t('settings.routerApplyPending')
            : t('settings.routerSaved'),
        )
        onSaved(next, frame.apply_pending === true)
      } else {
        // The save was refused: the control must not keep showing the
        // rejected value as if it were persisted.
        setDraft(router)
        onRollback(router)
        setError(
          messageOf(frame.message) ||
            t('settings.routerSaveFailed', { message: '' }),
        )
      }
    } catch (cause) {
      setDraft(router)
      onRollback(router)
      setError(
        t('settings.routerSaveFailed', {
          message: cause instanceof Error ? cause.message : String(cause),
        }),
      )
    } finally {
      setBusy(false)
    }
  }

  function updateTier(tier: RouterTier, value: string) {
    const next = { ...draft, [tier]: value }
    setDraft(next)
    void persist(next)
  }

  function toggleEnabled(enabled: boolean) {
    const next = { ...draft, enabled }
    setDraft(next)
    void persist(next)
  }

  return (
    <section className={css.cardBlock} data-section="model-router">
      <div className={css.cardHeadline}>
        <h2 className={css.cardHeading}>{t('settings.routerTitle')}</h2>
        <p className={css.cardCaption}>{t('settings.routerHint')}</p>
      </div>
      <div className={css.panel}>
        <label className={css.routerToggle}>
          <input
            type="checkbox"
            checked={draft.enabled}
            disabled={busy}
            onChange={(event) => toggleEnabled(event.target.checked)}
          />
          <span>{t('settings.routerEnabled')}</span>
        </label>
        {ROUTER_TIERS.map((tier) => {
          const warning = warnings[tier]
          return (
            <div className={css.routerRow} key={tier}>
              <label className={css.routerLabel} htmlFor={`router-tier-${tier}`}>
                {tierLabel[tier]}
              </label>
              <select
                id={`router-tier-${tier}`}
                className={css.routerSelect}
                value={draft[tier]}
                disabled={busy}
                onChange={(event) => updateTier(tier, event.target.value)}
              >
                <option value="">{t('settings.routerUnconfigured')}</option>
                {draft[tier] !== '' &&
                !options.some((option) => option.ref === draft[tier]) ? (
                  <option value={draft[tier]}>{draft[tier]}</option>
                ) : null}
                {options.map((option) => (
                  <option key={option.ref} value={option.ref}>
                    {option.providerName} · {option.modelId}
                  </option>
                ))}
              </select>
              {warning === 'missing-key' ? (
                <span className={css.routerWarn}>
                  {t('settings.routerMissingKey')}
                </span>
              ) : null}
              {warning === 'stale' ? (
                <span className={css.routerWarn}>{t('settings.routerStale')}</span>
              ) : null}
            </div>
          )
        })}
        {feedback !== '' ? <div className={css.ok}>{feedback}</div> : null}
        {error !== '' ? <div className={css.error}>{error}</div> : null}
      </div>
    </section>
  )
}

export function ModelSettings() {
  const t = useT()
  const configured = useProvidersStore((state) => state.configured)
  const availableBuiltins = useProvidersStore((state) => state.availableBuiltins)
  const searchProviders = useSecretsStore((state) => state.searchProviders)
  const router = useProvidersStore((state) => state.router)
  const setRouter = useProvidersStore((state) => state.setRouter)
  const refreshProviders = useAppStore((state) => state.refreshProviders)
  const refreshRouter = useAppStore((state) => state.refreshRouter)
  const refreshSecrets = useAppStore((state) => state.refreshSecrets)

  const [expandedId, setExpandedId] = useState<string | null>(null)
  const [adding, setAdding] = useState(false)

  useEffect(() => {
    void refreshProviders()
    void refreshRouter()
    void refreshSecrets()
  }, [refreshProviders, refreshRouter, refreshSecrets])

  return (
    <div className={css.stack}>
      <ModelRouterCard
        providers={configured}
        presets={availableBuiltins}
        router={router}
        onSaved={(next) => setRouter(next)}
        onRollback={(prev) => setRouter(prev)}
      />
      <section className={css.cardBlock}>
        <div className={css.cardHeadline}>
          <h2 className={css.cardHeading}>{t('settings.modelProviders')}</h2>
          <p className={css.cardCaption}>{t('settings.modelProvidersCaption')}</p>
        </div>
        <div className={css.panel}>
          {configured.length === 0 ? (
            <div className={css.empty}>{t('settings.providerEmpty')}</div>
          ) : (
            configured.map((row) => (
              <ModelProviderCard
                key={row.id}
                row={row}
                expanded={expandedId === row.id}
                onToggle={() => {
                  setAdding(false)
                  setExpandedId((cur) => (cur === row.id ? null : row.id))
                }}
              />
            ))
          )}
        </div>

        {adding ? (
          <AddProviderPanel
            availableBuiltins={availableBuiltins}
            onClose={() => setAdding(false)}
          />
        ) : (
          <button
            type="button"
            className={css.addButton}
            onClick={() => {
              setExpandedId(null)
              setAdding(true)
            }}
          >
            + {t('settings.providerAdd')}
          </button>
        )}
      </section>

      <section className={css.cardBlock}>
        <div className={css.cardHeadline}>
          <h2 className={css.cardHeading}>{t('settings.searchProviders')}</h2>
          <p className={css.cardCaption}>{t('settings.searchProvidersCaption')}</p>
        </div>
        <div className={css.panel}>
          {searchProviders.map((row) => (
            <SearchProviderRow key={row.id} row={row} />
          ))}
        </div>
      </section>
    </div>
  )
}
