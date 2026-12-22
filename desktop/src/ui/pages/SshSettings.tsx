/** SSH host management: scan/import from ~/.ssh/config, add/edit/remove
 * managed hosts, toggle exposure to the agent, and probe connectivity. */

import { useCallback, useEffect, useState, type FormEvent } from 'react'
import clsx from 'clsx'
import { useAppStore } from '../../state/appStore'
import { useT } from '../../i18n/locale'
import type { SshHostRow, SshScanCandidate } from '../../rpc/wire.gen'
import { PlusIcon, RefreshIcon } from '../icons'
import css from './SshSettings.module.css'

type ProbeState =
  | { kind: 'testing' }
  | { kind: 'ok'; latencyMs: number }
  | { kind: 'failed'; message: string }

interface HostDraft {
  id: string
  label: string
  source: 'ssh_config' | 'manual'
  ssh_alias: string
  hostname: string
  user: string
  port: string
  identity_file: string
  proxy_jump: string
  default_cwd: string
  description: string
  enabled: boolean
  permission: 'ask' | 'auto'
  strict_host_key: 'accept-new' | 'yes'
  connect_timeout_s: string
}

function emptyDraft(): HostDraft {
  return {
    id: '',
    label: '',
    source: 'manual',
    ssh_alias: '',
    hostname: '',
    user: '',
    port: '',
    identity_file: '',
    proxy_jump: '',
    default_cwd: '',
    description: '',
    enabled: false,
    permission: 'ask',
    strict_host_key: 'accept-new',
    connect_timeout_s: '10',
  }
}

function draftFromRow(row: SshHostRow): HostDraft {
  return {
    id: row.id,
    label: row.label,
    source: row.source,
    ssh_alias: row.ssh_alias ?? '',
    hostname: row.hostname ?? '',
    user: row.user ?? '',
    port: row.port !== null ? String(row.port) : '',
    identity_file: row.identity_file ?? '',
    proxy_jump: row.proxy_jump ?? '',
    default_cwd: row.default_cwd ?? '',
    description: row.description,
    enabled: row.enabled,
    permission: row.permission,
    strict_host_key: row.strict_host_key,
    connect_timeout_s: String(row.connect_timeout_s),
  }
}

function hostSummary(row: SshHostRow): string {
  const host = row.resolved_hostname || row.hostname || ''
  const user = row.resolved_user || row.user || ''
  const port = row.resolved_port ?? row.port ?? null
  if (host) {
    const withUser = user ? `${user}@${host}` : host
    return port !== null ? `${withUser}:${port}` : withUser
  }
  if (row.source === 'ssh_config' && row.ssh_alias) return row.ssh_alias
  return row.id
}

function messageOf(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

export function SshSettings() {
  const t = useT()
  const [hosts, setHosts] = useState<SshHostRow[]>([])
  const [sshAvailable, setSshAvailable] = useState(true)
  const [problem, setProblem] = useState<string | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [probes, setProbes] = useState<Record<string, ProbeState>>({})
  const [armedDelete, setArmedDelete] = useState<string | null>(null)
  const [busyId, setBusyId] = useState<string | null>(null)

  const [scanning, setScanning] = useState(false)
  const [candidates, setCandidates] = useState<SshScanCandidate[] | null>(null)
  const [selectedAliases, setSelectedAliases] = useState<Set<string>>(new Set())

  const [editing, setEditing] = useState<'new' | 'edit' | null>(null)
  const [editingRow, setEditingRow] = useState<SshHostRow | null>(null)
  const [draft, setDraft] = useState<HostDraft>(emptyDraft)
  const [saving, setSaving] = useState(false)

  const applyListFrame = useCallback((frame: Record<string, unknown>) => {
    setHosts((frame.hosts ?? []) as SshHostRow[])
    setSshAvailable(frame.ssh_available !== false)
    setProblem(typeof frame.problem === 'string' ? frame.problem : null)
  }, [])

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const frame = await useAppStore.getState().client().send({ type: 'ssh', op: 'list' })
      if (frame.type === 'result' && frame.ok) {
        applyListFrame(frame)
      } else {
        setError(messageOf(frame.message) || t('settings.sshLoadFailed'))
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setLoading(false)
    }
  }, [applyListFrame, t])

  useEffect(() => {
    void load()
  }, [load])

  async function openScan() {
    setScanning(true)
    setError('')
    try {
      const frame = await useAppStore.getState().client().send({ type: 'ssh', op: 'scan' })
      if (frame.type === 'result' && frame.ok) {
        const list = (frame.candidates ?? []) as SshScanCandidate[]
        setCandidates(list)
        setSelectedAliases(
          new Set(list.filter((item) => !item.already_imported).map((item) => item.alias)),
        )
      } else {
        setError(messageOf(frame.message) || t('settings.sshImportFailed'))
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setScanning(false)
    }
  }

  async function confirmImport() {
    if (selectedAliases.size === 0) return
    setScanning(true)
    setError('')
    try {
      const frame = await useAppStore
        .getState()
        .client()
        .send({ type: 'ssh', op: 'import', aliases: [...selectedAliases] })
      if (frame.type === 'result' && frame.ok) {
        applyListFrame(frame)
        setCandidates(null)
      } else {
        setError(messageOf(frame.message) || t('settings.sshImportFailed'))
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setScanning(false)
    }
  }

  async function toggleHost(row: SshHostRow) {
    setBusyId(row.id)
    setError('')
    try {
      const frame = await useAppStore
        .getState()
        .client()
        .send({ type: 'ssh', op: 'toggle', host_id: row.id, enabled: !row.enabled })
      if (frame.type === 'result' && frame.ok) {
        applyListFrame(frame)
      } else {
        setError(messageOf(frame.message) || t('settings.sshToggleFailed'))
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setBusyId(null)
    }
  }

  async function testHost(row: SshHostRow) {
    setProbes((prev) => ({ ...prev, [row.id]: { kind: 'testing' } }))
    try {
      const frame = await useAppStore
        .getState()
        .client()
        .send({ type: 'ssh', op: 'test', host_id: row.id })
      if (frame.type === 'result' && frame.ok && frame.connected === true) {
        setProbes((prev) => ({
          ...prev,
          [row.id]: { kind: 'ok', latencyMs: Number(frame.latency_ms ?? 0) },
        }))
      } else {
        setProbes((prev) => ({
          ...prev,
          [row.id]: {
            kind: 'failed',
            message: messageOf(frame.message) || 'connection failed',
          },
        }))
      }
    } catch (cause) {
      setProbes((prev) => ({
        ...prev,
        [row.id]: {
          kind: 'failed',
          message: cause instanceof Error ? cause.message : String(cause),
        },
      }))
    }
  }

  async function removeHost(row: SshHostRow) {
    if (armedDelete !== row.id) {
      setArmedDelete(row.id)
      return
    }
    setBusyId(row.id)
    setError('')
    try {
      const frame = await useAppStore
        .getState()
        .client()
        .send({ type: 'ssh', op: 'remove', host_id: row.id })
      if (frame.type === 'result' && frame.ok) {
        applyListFrame(frame)
        setArmedDelete(null)
      } else {
        setError(messageOf(frame.message) || t('settings.sshRemoveFailed'))
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setBusyId(null)
    }
  }

  async function submitForm(event: FormEvent) {
    event.preventDefault()
    setSaving(true)
    setError('')
    try {
      const frame = await useAppStore
        .getState()
        .client()
        .send({
          type: 'ssh',
          op: 'save',
          host: {
            id: draft.id.trim(),
            label: draft.label.trim(),
            source: draft.source,
            ssh_alias: draft.source === 'ssh_config' ? draft.ssh_alias.trim() || null : null,
            hostname: draft.hostname.trim() || null,
            user: draft.user.trim() || null,
            port: draft.port.trim() ? Number(draft.port.trim()) : null,
            identity_file: draft.identity_file.trim() || null,
            proxy_jump: draft.proxy_jump.trim() || null,
            default_cwd: draft.default_cwd.trim() || null,
            description: draft.description.trim(),
            enabled: draft.enabled,
            permission: draft.permission,
            strict_host_key: draft.strict_host_key,
            connect_timeout_s: Number(draft.connect_timeout_s || '10'),
          },
        })
      if (frame.type === 'result' && frame.ok) {
        applyListFrame(frame)
        setEditing(null)
      } else {
        setError(messageOf(frame.message) || t('settings.sshSaveFailed'))
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className={css.stack}>
      <div className={css.headline}>
        <div className={css.headCopy}>
          <h3 className={css.heading}>{t('settings.sshHosts')}</h3>
          <p className={css.caption}>{t('settings.sshHint')}</p>
        </div>
        <div className={css.headActions}>
          <button
            type="button"
            className={css.button}
            disabled={scanning}
            onClick={() => void openScan()}
          >
            <RefreshIcon size={12} />
            {t('settings.sshImport')}
          </button>
          <button
            type="button"
            className={clsx(css.button, css.primary)}
            onClick={() => {
              setEditingRow(null)
              setDraft(emptyDraft())
              setEditing('new')
            }}
          >
            <PlusIcon size={12} />
            {t('settings.sshAdd')}
          </button>
        </div>
      </div>

      {!sshAvailable ? (
        <div className={css.banner} role="alert">
          {t('settings.sshMissingBinary')}
        </div>
      ) : null}
      {problem ? (
        <div className={css.banner} role="alert">
          {problem}
        </div>
      ) : null}
      {error ? (
        <div className={css.banner} role="alert">
          {error}
        </div>
      ) : null}

      {candidates !== null ? (
        <div className={css.panel} data-ssh-scan>
          <div className={css.heading}>{t('settings.sshScanTitle')}</div>
          {candidates.length === 0 ? (
            <div className={css.caption}>{t('settings.sshScanEmpty')}</div>
          ) : (
            candidates.map((item) => {
              const checked = selectedAliases.has(item.alias)
              return (
                <label key={item.alias} className={css.candidate}>
                  <input
                    type="checkbox"
                    checked={checked}
                    disabled={item.already_imported}
                    onChange={() => {
                      setSelectedAliases((prev) => {
                        const next = new Set(prev)
                        if (next.has(item.alias)) next.delete(item.alias)
                        else next.add(item.alias)
                        return next
                      })
                    }}
                  />
                  <span>{item.alias}</span>
                  {item.hostname ? <span className={css.meta}>{item.hostname}</span> : null}
                  {item.already_imported ? (
                    <span className={css.badge}>{t('settings.sshAlreadyImported')}</span>
                  ) : null}
                </label>
              )
            })
          )}
          <div className={css.formActions}>
            <button type="button" className={css.button} onClick={() => setCandidates(null)}>
              {t('settings.sshCancel')}
            </button>
            <button
              type="button"
              className={clsx(css.button, css.primary)}
              disabled={scanning || selectedAliases.size === 0}
              onClick={() => void confirmImport()}
            >
              {t('settings.sshImportConfirm', { count: selectedAliases.size })}
            </button>
          </div>
        </div>
      ) : null}

      {editing !== null ? (
        <form className={css.panel} onSubmit={(e) => void submitForm(e)} data-ssh-form>
          <div className={css.heading}>
            {editing === 'new' ? t('settings.sshFormNew') : t('settings.sshFormEdit')}
          </div>
          <div className={css.grid}>
            <label className={css.field}>
              <span className={css.label}>{t('settings.sshFieldId')}</span>
              <input
                className={css.input}
                required
                disabled={editing === 'edit'}
                value={draft.id}
                onChange={(e) => setDraft({ ...draft, id: e.target.value })}
              />
            </label>
            <label className={css.field}>
              <span className={css.label}>{t('settings.sshFieldLabel')}</span>
              <input
                className={css.input}
                value={draft.label}
                onChange={(e) => setDraft({ ...draft, label: e.target.value })}
              />
            </label>
            <label className={css.field}>
              <span className={css.label}>{t('settings.sshFieldSource')}</span>
              <select
                className={css.input}
                value={draft.source}
                onChange={(e) =>
                  setDraft({ ...draft, source: e.target.value as 'ssh_config' | 'manual' })
                }
              >
                <option value="ssh_config">{t('settings.sshSourceConfig')}</option>
                <option value="manual">{t('settings.sshSourceManual')}</option>
              </select>
            </label>
            {draft.source === 'ssh_config' ? (
              <label className={css.field}>
                <span className={css.label}>{t('settings.sshFieldAlias')}</span>
                <input
                  className={css.input}
                  required
                  value={draft.ssh_alias}
                  onChange={(e) => setDraft({ ...draft, ssh_alias: e.target.value })}
                />
              </label>
            ) : (
              <label className={css.field}>
                <span className={css.label}>{t('settings.sshFieldHostname')}</span>
                <input
                  className={css.input}
                  required
                  value={draft.hostname}
                  onChange={(e) => setDraft({ ...draft, hostname: e.target.value })}
                />
              </label>
            )}
            <label className={css.field}>
              <span className={css.label}>{t('settings.sshFieldUser')}</span>
              <input
                className={css.input}
                placeholder={editingRow?.resolved_user ?? ''}
                value={draft.user}
                onChange={(e) => setDraft({ ...draft, user: e.target.value })}
              />
            </label>
            <label className={css.field}>
              <span className={css.label}>{t('settings.sshFieldPort')}</span>
              <input
                className={css.input}
                type="number"
                min={1}
                max={65535}
                placeholder={
                  editingRow?.resolved_port !== null && editingRow?.resolved_port !== undefined
                    ? String(editingRow.resolved_port)
                    : ''
                }
                value={draft.port}
                onChange={(e) => setDraft({ ...draft, port: e.target.value })}
              />
            </label>
            <label className={css.field}>
              <span className={css.label}>{t('settings.sshFieldIdentity')}</span>
              <input
                className={css.input}
                placeholder={editingRow?.resolved_identity_file ?? ''}
                value={draft.identity_file}
                onChange={(e) => setDraft({ ...draft, identity_file: e.target.value })}
              />
            </label>
            <label className={css.field}>
              <span className={css.label}>{t('settings.sshFieldProxyJump')}</span>
              <input
                className={css.input}
                placeholder={editingRow?.resolved_proxy_jump ?? ''}
                value={draft.proxy_jump}
                onChange={(e) => setDraft({ ...draft, proxy_jump: e.target.value })}
              />
            </label>
            <label className={css.field}>
              <span className={css.label}>{t('settings.sshFieldCwd')}</span>
              <input
                className={css.input}
                value={draft.default_cwd}
                onChange={(e) => setDraft({ ...draft, default_cwd: e.target.value })}
              />
            </label>
            <label className={css.field}>
              <span className={css.label}>{t('settings.sshFieldDesc')}</span>
              <input
                className={css.input}
                maxLength={160}
                value={draft.description}
                onChange={(e) => setDraft({ ...draft, description: e.target.value })}
              />
            </label>
            <label className={css.field}>
              <span className={css.label}>{t('settings.sshFieldPermission')}</span>
              <select
                className={css.input}
                value={draft.permission}
                onChange={(e) =>
                  setDraft({ ...draft, permission: e.target.value as 'ask' | 'auto' })
                }
              >
                <option value="ask">{t('settings.sshPermAsk')}</option>
                <option value="auto">{t('settings.sshPermAuto')}</option>
              </select>
            </label>
            <label className={css.field}>
              <span className={css.label}>{t('settings.sshFieldHostKey')}</span>
              <select
                className={css.input}
                value={draft.strict_host_key}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    strict_host_key: e.target.value as 'accept-new' | 'yes',
                  })
                }
              >
                <option value="accept-new">accept-new</option>
                <option value="yes">yes</option>
              </select>
            </label>
            <label className={css.field}>
              <span className={css.label}>{t('settings.sshFieldTimeout')}</span>
              <input
                className={css.input}
                type="number"
                min={3}
                max={60}
                value={draft.connect_timeout_s}
                onChange={(e) => setDraft({ ...draft, connect_timeout_s: e.target.value })}
              />
            </label>
          </div>
          <div className={css.formActions}>
            <button type="button" className={css.button} onClick={() => setEditing(null)}>
              {t('settings.sshCancel')}
            </button>
            <button
              type="submit"
              className={clsx(css.button, css.primary)}
              disabled={saving}
            >
              {t('settings.sshSave')}
            </button>
          </div>
        </form>
      ) : null}

      {!loading && hosts.length === 0 ? (
        <div className={css.empty}>
          <div className={css.heading}>{t('settings.sshEmpty')}</div>
          <div className={css.caption}>{t('settings.sshEmptyHint')}</div>
          <div className={css.headActions}>
            <button
              type="button"
              className={clsx(css.button, css.primary)}
              onClick={() => void openScan()}
            >
              {t('settings.sshImport')}
            </button>
            <button
              type="button"
              className={css.button}
              onClick={() => {
                setDraft(emptyDraft())
                setEditing('new')
              }}
            >
              {t('settings.sshAdd')}
            </button>
          </div>
        </div>
      ) : (
        <div className={css.list}>
          {hosts.map((row) => {
            const probe = probes[row.id]
            return (
              <div key={row.id} className={css.row} data-ssh-host={row.id}>
                <div className={css.rowMain}>
                  <div className={css.copy}>
                    <div className={css.titleLine}>
                      <span>{row.label || row.id}</span>
                      <span className={css.badge}>{row.id}</span>
                      <span className={css.badge}>
                        {t(
                          row.source === 'ssh_config'
                            ? 'settings.sshSourceConfig'
                            : 'settings.sshSourceManual',
                        )}
                      </span>
                      <span className={css.badge}>
                        {t(
                          row.permission === 'auto'
                            ? 'settings.sshPermAuto'
                            : 'settings.sshPermAsk',
                        )}
                      </span>
                      {row.config_missing ? (
                        <span className={clsx(css.badge, css.warnBadge)}>
                          {t('settings.sshConfigMissing')}
                        </span>
                      ) : null}
                    </div>
                    <div className={css.meta}>
                      {hostSummary(row)}
                      {row.default_cwd ? ` · ${row.default_cwd}` : ''}
                      {row.description ? ` · ${row.description}` : ''}
                    </div>
                  </div>
                  <div className={css.actions}>
                    <button
                      type="button"
                      className={css.button}
                      disabled={probe?.kind === 'testing'}
                      onClick={() => void testHost(row)}
                    >
                      {probe?.kind === 'testing'
                        ? t('settings.sshTesting')
                        : t('settings.sshTest')}
                    </button>
                    <button
                      type="button"
                      className={css.button}
                      onClick={() => {
                        setEditingRow(row)
                        setDraft(draftFromRow(row))
                        setEditing('edit')
                      }}
                    >
                      {t('settings.sshEdit')}
                    </button>
                    <button
                      type="button"
                      className={clsx(css.button, armedDelete === row.id && css.danger)}
                      disabled={busyId === row.id}
                      onClick={() => void removeHost(row)}
                    >
                      {armedDelete === row.id
                        ? t('settings.sshDeleteArmed')
                        : t('settings.sshDelete')}
                    </button>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={row.enabled}
                      aria-label={t('settings.sshEnable', { id: row.id })}
                      className={css.switch}
                      disabled={busyId === row.id}
                      onClick={() => void toggleHost(row)}
                    >
                      <span className={css.switchThumb} />
                    </button>
                  </div>
                </div>
                {probe?.kind === 'ok' ? (
                  <div className={css.feedbackOk}>
                    {t('settings.sshTestOk', { ms: probe.latencyMs })}
                  </div>
                ) : null}
                {probe?.kind === 'failed' ? (
                  <div className={css.feedbackError}>
                    {t('settings.sshTestFailed', { msg: probe.message })}
                  </div>
                ) : null}
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
