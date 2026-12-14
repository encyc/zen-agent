/** Limits & budgets: every tunable the backend exposes through `[limits]` and
 * `[task]`, in one registry-driven page. The server owns the values, the
 * ranges and the write-through; this component only renders what it gets.
 *
 * One edit surface: the page is read-only until 「修改」, which dims the copy
 * and lights the editors; the same button becomes 「保存」 and submits every
 * changed knob in one batch. One bad value rejects the whole batch (the file
 * is never partially written), and the row stays marked for fixing. */

import { useEffect, useMemo, useState } from 'react'
import { useAppStore } from '../../state/appStore'
import { useLocale, useT } from '../../i18n/locale'
import { dataLabel } from '../../i18n/messages'
import type { ErrorFrame, LimitKnob, LimitsResult } from '../../rpc/types'
import { frameErrorNotice } from '../../rpc/frames'
import { copyText } from '../clipboard'
import { CopyIcon } from '../icons'
import { KnobRow, parseDraft } from './knobRow'
import css from './LimitSettings.module.css'

function messageOf(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

function pathLabel(path: string): string {
  const home = path.match(/^\/(?:Users|home)\/[^/]+(\/.*)$/)
  return home ? `~${home[1]}` : path
}

export function LimitSettings() {
  const t = useT()
  const locale = useLocale()
  const fetchLimits = useAppStore((state) => state.fetchLimits)
  const [knobs, setKnobs] = useState<LimitKnob[]>([])
  const [path, setPath] = useState('')
  const [projectPath, setProjectPath] = useState('')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [copied, setCopied] = useState(false)
  const [editing, setEditing] = useState(false)
  const [drafts, setDrafts] = useState<Record<string, string>>({})
  const [saving, setSaving] = useState(false)

  const apply = (frame: LimitsResult | ErrorFrame) => {
    if (frame.type === 'error') {
      // A sanitized refusal: the code chooses the copy, the message is the
      // fallback for codes this build does not know yet.
      setError(frameErrorNotice(frame, locale) ?? t('settings.limitLoadFailed'))
      return
    }
    if (!frame.ok) {
      // A legacy refusal still carries the snapshot plus a short reason.
      setError(messageOf(frame.error) || t('settings.limitLoadFailed'))
      return
    }
    // This page edits the kernel budgets; an unknown table stays out.
    setKnobs(
      frame.knobs.filter(
        (knob) => knob.table.startsWith('limits') || knob.table === 'subagent',
      ),
    )
    setPath(frame.path)
    setProjectPath(frame.project_path)
    setError('')
  }

  useEffect(() => {
    let alive = true
    setLoading(true)
    fetchLimits()
      .then((frame) => {
        if (alive) apply(frame)
      })
      .catch((cause) => {
        if (alive) setError(cause instanceof Error ? cause.message : String(cause))
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
    // `locale` stands in for `t`, which is recreated per render.
    // eslint-disable-next-line react-hooks/exhaustive-deps -- apply only calls the setters below; listing it would refetch on every render
  }, [fetchLimits, locale])

  const knobByKey = useMemo(() => new Map(knobs.map((knob) => [knob.key, knob])), [knobs])

  /** Which drafts would actually change something, and which of those are invalid. */
  const pending = useMemo(() => {
    const changes: { knob: LimitKnob; value: number | string | null }[] = []
    const bad: Set<string> = new Set()
    for (const [key, raw] of Object.entries(drafts)) {
      const knob = knobByKey.get(key)
      if (!knob) continue
      const parsed = parseDraft(knob, raw)
      if (parsed === undefined) {
        bad.add(key)
      } else if (parsed !== null) {
        changes.push({ knob, value: parsed })
      }
    }
    return { changes, bad }
  }, [drafts, knobByKey])

  function setDraft(key: string, raw: string) {
    setDrafts((current) => ({ ...current, [key]: raw }))
  }

  function toggleEdit() {
    if (editing) {
      void saveAll()
      return
    }
    setDrafts({})
    setEditing(true)
  }

  async function saveAll() {
    // Batch discipline: one bad value rejects the whole batch — the file is
    // never partially written. The rows stay in edit mode for fixing.
    if (pending.bad.size > 0 || pending.changes.length === 0 || saving) return
    setSaving(true)
    try {
      let frame: LimitsResult | ErrorFrame | null = null
      for (const { knob, value } of pending.changes) {
        frame = await useAppStore.getState().setLimit(knob.key, value)
      }
      if (frame !== null) apply(frame)
      setDrafts({})
      setEditing(false)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setSaving(false)
    }
  }

  function cancelEdit() {
    setDrafts({})
    setEditing(false)
    setError('')
  }

  const groups = useMemo(() => {
    const bySection = new Map<string, LimitKnob[]>()
    for (const knob of knobs) {
      const rows = bySection.get(knob.section) ?? []
      rows.push(knob)
      bySection.set(knob.section, rows)
    }
    return [...bySection.entries()]
  }, [knobs])

  const sectionTitle = (section: string) => dataLabel(t, `settings.limitGroup.${section}`, section)
  const sectionCaption = (section: string) =>
    dataLabel(t, `settings.limitGroupCaption.${section}`, '')

  const copyPath = async () => {
    if (await copyText(path)) {
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    }
  }

  // The button names the batch the user *attempted* (changed drafts), so a
  // blocked save still says what it is refusing to send.
  const changedCount = useMemo(() => {
    let attempted = 0
    for (const [key, raw] of Object.entries(drafts)) {
      const knob = knobByKey.get(key)
      if (!knob) continue
      if (parseDraft(knob, raw) !== null) attempted += 1
    }
    return attempted
  }, [drafts, knobByKey])
  const blocked = editing && pending.bad.size > 0

  return (
    <div className={css.stack} data-editing={editing || undefined}>
      <section className={css.cardBlock}>
        <div className={css.cardHeadline}>
          <div className={css.headCopy}>
            <h2 className={css.cardHeading}>{t('settings.limitFile')}</h2>
            <p className={css.cardCaption}>{t('settings.limitFileCaption')}</p>
          </div>
          <div className={css.headActions}>
            <button
              type="button"
              className={css.editButton}
              disabled={loading || saving || (editing && blocked)}
              onClick={() => void toggleEdit()}
            >
              {saving
                ? t('settings.limitSaving')
                : editing
                  ? changedCount > 0
                    ? t('settings.limitSaveCount', { count: changedCount })
                    : t('settings.limitSave')
                  : t('settings.limitEdit')}
            </button>
            {editing ? (
              <button type="button" className={css.cancelButton} disabled={saving} onClick={cancelEdit}>
                {t('settings.limitCancel')}
              </button>
            ) : null}
            {editing && blocked ? <span className={css.blockedNote}>{t('settings.limitBlocked')}</span> : null}
          </div>
        </div>
        <div className={css.fileRow}>
          <code className={css.filePath}>{pathLabel(path)}</code>
          <button
            type="button"
            className={css.copyButton}
            onClick={() => void copyPath()}
            aria-label={t('settings.limitCopyPath')}
          >
            <CopyIcon size={12} />
            <span>{copied ? t('settings.limitCopied') : t('settings.limitCopyPath')}</span>
          </button>
        </div>
        {projectPath ? (
          <div className={css.fileNote}>{t('settings.limitProjectNote', { path: pathLabel(projectPath) })}</div>
        ) : null}
      </section>

      {loading ? <div className={css.hint}>{t('settings.limitLoading')}</div> : null}
      {error ? <div className={css.error}>{error}</div> : null}

      {groups.map(([section, rows]) => (
        <section className={css.cardBlock} key={section} data-group={section}>
          <div className={css.cardHeadline}>
            <div className={css.headCopy}>
              <h2 className={css.cardHeading}>{sectionTitle(section)}</h2>
              <p className={css.cardCaption}>{sectionCaption(section)}</p>
            </div>
          </div>
          <div className={css.panel}>
            {rows.map((knob) => (
              <KnobRow
                key={knob.key}
                knob={knob}
                editing={editing}
                invalid={editing && pending.bad.has(knob.key)}
                onDraft={setDraft}
                onSave={() => void saveAll()}
              />
            ))}
          </div>
        </section>
      ))}
    </div>
  )
}
