/** The task profile: identity and the round's vitals at the top, then the
 * instruction (the task's actual content) and its history in the main column,
 * with the schedule and execution settings beside them. Creating and editing
 * share the page; a new task opens on the same form without the vitals it does
 * not have yet. */

import { useEffect, useRef, useState } from 'react'
import {
  taskStatus,
  useAutomationsStore,
  type AutomationInput,
} from '../../state/automationsStore.ts'
import { useCatalogStore, useSettingsStore } from '../../state/stores'
import { useAppStore } from '../../state/appStore.ts'
import {
  dueLabel,
  durationText,
  elapsedClock,
  lastRunNote,
  relativeFuture,
  relativePast,
  scheduleText,
  statusKey,
  statusTone,
  tzLabel,
} from '../../state/automationsView.ts'
import {
  controlFromSchedule,
  emptyControl,
  scheduleFromControl,
  type ScheduleControl,
} from '../../state/scheduleControl.ts'
import { runStatusKey } from '../../state/automationHistory.ts'
import { useT } from '../../i18n/locale'
import {
  ArrowLeftIcon,
  ChevronDownIcon,
  ChevronRightIcon,
  CopyIcon,
  PlayIcon,
  StopIcon,
  TrashIcon,
  WarningIcon,
} from '../icons'
import { AUTOMATION_TEMPLATES, fromTemplate } from './templates'
import { ActionMenu } from './ActionMenu'
import { ScheduleField } from './ScheduleField'
import { NoticeBar } from './NoticeBar'
import { RunHistory } from './RunHistory'
import { useStuckHead } from './useStuckHead'
import css from './TaskDetailPage.module.css'

const THINKING_LEVELS = ['off', 'low', 'medium', 'high', 'max'] as const

const DEFAULT_SCHEDULE: Record<string, unknown> = { kind: 'daily', at: '09:00' }

export function TaskDetailPage(props: {
  taskId: string | null
  templateId?: string
  onBack(): void
}) {
  const t = useT()
  const locale = useSettingsStore((state) => state.locale)
  const project = useAppStore((state) => state.project) ?? ''
  const models = useCatalogStore((state) => state.models)
  const tasks = useAutomationsStore((state) => state.tasks)
  const requested = useAutomationsStore((state) => state.requested)
  const schedulerActive = useAutomationsStore((state) => state.schedulerActive)
  const create = useAutomationsStore((state) => state.create)
  const update = useAutomationsStore((state) => state.update)
  const runNow = useAutomationsStore((state) => state.runNow)
  const setEnabled = useAutomationsStore((state) => state.setEnabled)
  const loadRuns = useAutomationsStore((state) => state.loadRuns)
  // The selector must return a stable reference (useSyncExternalStore
  // otherwise loops on the fresh `[]`); pick the key outside.
  const allRuns = useAutomationsStore((state) => state.runs)
  const runs = allRuns[props.taskId ?? ''] ?? []
  const stop = useAutomationsStore((state) => state.stop)
  const remove = useAutomationsStore((state) => state.remove)
  const error = useAutomationsStore((state) => state.error)
  const existing =
    props.taskId === null
      ? null
      : (tasks.find((task) => task.id === props.taskId) ?? null)
  const template =
    props.templateId === undefined
      ? null
      : (AUTOMATION_TEMPLATE_BY_ID.get(props.templateId) ?? null)
  /** A new task is a ROUTE state, not "the list has not answered yet": the
   * two read the same in `existing`, and telling them apart is what keeps a
   * deleted task from turning its profile into a create form. */
  const isNew = props.taskId === null

  const [title, setTitle] = useState('')
  const [prompt, setPrompt] = useState('')
  const [projectField, setProjectField] = useState('')
  const [control, setControl] = useState<ScheduleControl>(emptyControl())
  const [permission, setPermission] = useState<'auto' | 'read-only'>('auto')
  const [model, setModel] = useState<string | null>(null)
  const [thinking, setThinking] = useState<string | null>(null)
  const [timeoutMinutes, setTimeoutMinutes] = useState('30')
  const [maxRuns, setMaxRuns] = useState('')
  const [keepRuns, setKeepRuns] = useState('20')
  const [enabled, setEnabledField] = useState(true)
  const [advanced, setAdvanced] = useState(false)
  const [saving, setSaving] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const { stuck, onScroll } = useStuckHead()
  // A task can arrive a tick after the page opens (the list is refreshed on
  // mount). Hydrate once per task id — not once per effect pass — so a later
  // push refresh cannot overwrite what is being typed.
  const hydrated = useRef<string | null>(null)
  const hydratedTemplate = useRef<string | null>(null)

  useEffect(() => {
    if (existing !== null) {
      if (hydrated.current === existing.id) return
      hydrated.current = existing.id
      setTitle(existing.title)
      setPrompt(existing.prompt)
      setProjectField(existing.project)
      setControl(controlFromSchedule(existing.schedule))
      setPermission(existing.permission === 'read-only' ? 'read-only' : 'auto')
      setModel(existing.model)
      setThinking(existing.thinking)
      setTimeoutMinutes(String(existing.timeout_minutes))
      setMaxRuns(existing.max_runs === null ? '' : String(existing.max_runs))
      setKeepRuns(String(existing.keep_runs))
      setEnabledField(existing.status !== 'paused')
      return
    }
    if (props.taskId !== null) return
    if (template !== null) {
      if (hydratedTemplate.current === template.id) return
      hydratedTemplate.current = template.id
      const input = fromTemplate(template, locale, project)
      setTitle(input.title)
      setPrompt(input.prompt)
      setProjectField(input.project)
      setControl(controlFromSchedule(input.schedule))
      setPermission(input.permission)
      setModel(null)
      setThinking(null)
      return
    }
    setProjectField((current) => current || project)
  }, [existing, template, props.taskId, locale, project])

  // The history loads once per opened task; pushes re-run it (applyEvents).
  useEffect(() => {
    if (props.taskId !== null) void loadRuns(props.taskId)
  }, [props.taskId, loadRuns])

  if (!isNew && existing === null) {
    return (
      <div className={css.page} data-automations-detail-page data-mode="missing">
        <div className={css.frame}>
          <button type="button" className={css.backLink} data-detail-back onClick={props.onBack}>
            <ArrowLeftIcon size={13} />
            {t('automations.title')}
          </button>
          <p className={css.missing} data-detail-missing role="status">
            {t('automations.taskMissing')}
          </p>
        </div>
      </div>
    )
  }

  const liveRun =
    existing?.current?.run ?? runs.find((row) => row.status === 'running') ?? null
  const status = existing === null ? null : taskStatus(existing, requested[existing.id])
  const schedule = scheduleFromControl(control)
  const scheduleTextValue = scheduleText(
    existing?.schedule ?? schedule ?? template?.schedule ?? DEFAULT_SCHEDULE,
    locale,
  )
  const lastRun = existing?.lastRun ?? null
  const note = existing === null ? { kind: 'none' as const, text: '' } : lastRunNote(existing)
  const now = Date.now() / 1000
  const tz = tzLabel(-new Date().getTimezoneOffset())
  const scheduleComplete = schedule !== null
  const canSave =
    !saving && title.trim() !== '' && prompt.trim() !== '' && scheduleComplete

  const next = (() => {
    if (liveRun !== null) {
      return {
        value: t('automations.running'),
        meta: t('automations.elapsed', { time: elapsedClock(liveRun.startedAt, now) }),
        tone: 'live' as const,
      }
    }
    if (existing === null) return null
    if (existing.status === 'paused') {
      return { value: t('automations.paused'), meta: t('automations.pausedHint'), tone: 'idle' as const }
    }
    if (existing.status === 'completed' || existing.status === 'expired') {
      return { value: t('automations.completed'), meta: '', tone: 'idle' as const }
    }
    if (existing.nextDue === null) {
      return { value: t('automations.completed'), meta: '', tone: 'idle' as const }
    }
    return {
      value: dueLabel(existing.nextDue, now, locale),
      meta: relativeFuture(existing.nextDue, now, locale),
      tone: 'ok' as const,
    }
  })()

  const lastVital = (() => {
    if (lastRun === null) {
      return { value: '—', tone: 'idle' as const, meta: [t('automations.noRunsYet')] }
    }
    const tone =
      lastRun.status === 'failed' || lastRun.status === 'timeout'
        ? ('failed' as const)
        : lastRun.status === 'running'
          ? ('live' as const)
          : ('idle' as const)
    const meta = [relativePast(lastRun.startedAt, now, locale)]
    if (lastRun.durationMs !== null) meta.push(durationText(lastRun.durationMs, locale))
    return { value: t(runStatusKey(lastRun.status)), tone, meta }
  })()

  const buildInput = (): AutomationInput => ({
    title: title.trim(),
    prompt: prompt.trim(),
    project: projectField.trim() || project,
    schedule: schedule ?? existing?.schedule ?? template?.schedule ?? DEFAULT_SCHEDULE,
    permission,
    model,
    thinking,
    timeout_minutes: Number(timeoutMinutes) > 0 ? Number(timeoutMinutes) : 30,
    max_runs: maxRuns.trim() === '' ? null : Number(maxRuns),
    keep_runs: Number(keepRuns) > 0 ? Number(keepRuns) : 20,
  })

  const save = async () => {
    if (!canSave) return
    setSaving(true) // the button answers at once
    const input = buildInput()
    if (existing !== null) {
      await update(existing.id, input)
      if (enabled !== (existing.status !== 'paused')) {
        await setEnabled(existing.id, enabled)
      }
      // Success = no inline error: back to the board, onto the saved row.
      if (useAutomationsStore.getState().error === null) {
        setSaving(false)
        props.onBack()
        return
      }
    } else {
      const created = await create(input)
      if (created !== null) {
        setSaving(false)
        props.onBack()
        return
      }
    }
    setSaving(false)
  }

  const duplicate = () => {
    if (existing === null) return
    const input = buildInput()
    void create({
      ...input,
      title: `${input.title} ${t('automations.copySuffix')}`,
    }).then((created) => {
      if (created !== null) props.onBack()
    })
  }

  const toggleEnabled = (nextEnabled: boolean) => {
    if (existing === null) return
    setEnabledField(nextEnabled)
    void setEnabled(existing.id, nextEnabled)
  }

  const viewRun = (projectPath: string, session: string) => {
    void import('../../state/automationNav.ts').then((module) =>
      module.openAutomationRun(projectPath, session),
    )
  }

  const titleField = (
    <input
      className={css.titleInput}
      data-field="title"
      aria-label={t('automations.fieldTitle')}
      placeholder={t('automations.titlePlaceholder')}
      value={title}
      onChange={(event) => setTitle(event.target.value)}
    />
  )

  return (
    <div
      className={css.page}
      data-automations-detail-page
      data-mode={isNew ? 'create' : 'edit'}
      onScroll={onScroll}
    >
      <div className={css.frame}>
        <div className={css.stickyHead} data-stuck={stuck || undefined}>
          <button type="button" className={css.backLink} data-detail-back onClick={props.onBack}>
            <ArrowLeftIcon size={13} />
            {t('automations.title')}
          </button>

          <header className={css.header}>
            <div className={css.identity}>
              <div className={css.titleRow}>
                {isNew ? <h1 className={css.title}>{t('automations.newTask')}</h1> : titleField}
              </div>
            </div>

            <div className={css.headerActions}>
              {existing !== null &&
                (liveRun !== null ? (
                  <button
                    type="button"
                    className={css.ghost}
                    data-detail-stop
                    onClick={() => void stop(existing.id)}
                  >
                    <StopIcon size={13} />
                    {t('automations.stop')}
                  </button>
                ) : (
                  <button
                    type="button"
                    className={css.ghost}
                    data-detail-run
                    disabled={!schedulerActive}
                    title={schedulerActive ? undefined : t('automations.schedulerInactive')}
                    onClick={() => void runNow(existing.id)}
                  >
                    <PlayIcon size={13} />
                    {t('automations.run')}
                  </button>
                ))}
              {existing !== null && (
                <ActionMenu
                  label={t('automations.more')}
                  triggerData={{ 'data-detail-menu': existing.id }}
                  items={[
                    {
                      key: 'pause',
                      label: existing.status === 'paused'
                        ? t('automations.resume')
                        : t('automations.pause'),
                      disabled: !schedulerActive,
                      onSelect: () => toggleEnabled(existing.status === 'paused'),
                    },
                    {
                      key: 'copy',
                      label: t('automations.menu.copy'),
                      icon: <CopyIcon size={13} />,
                      onSelect: duplicate,
                    },
                    {
                      key: 'delete',
                      label: t('automations.delete'),
                      icon: <TrashIcon size={13} />,
                      danger: true,
                      separated: true,
                      onSelect: () => setConfirmDelete(true),
                    },
                  ]}
                />
              )}
              <button
                type="button"
                className={css.primary}
                data-detail-save
                disabled={!canSave}
                onClick={() => void save()}
              >
                {saving
                  ? t('automations.saving')
                  : isNew
                    ? t('automations.createTask')
                    : t('automations.save')}
              </button>
            </div>
          </header>
        </div>

        {isNew ? (
          <p className={css.lede}>
            {template !== null
              ? t('automations.fromTemplate', { name: template.title[locale] })
              : t('automations.newTaskHint')}
          </p>
        ) : existing !== null ? (
          <div className={css.subline}>
            {status !== null && (
              <span
                className={css.statusChip}
                data-detail-status
                data-tone={statusTone(status)}
              >
                {t(statusKey(status))}
              </span>
            )}
            <span>{scheduleTextValue}</span>
            <span className={css.sublineSep} aria-hidden />
            <span>
              {existing.permission === 'read-only'
                ? t('automations.readOnly')
                : t('automations.auto')}
            </span>
            <span className={css.sublineSep} aria-hidden />
            <span>{t('automations.runCount', { n: existing.run_count })}</span>
          </div>
        ) : null}

        {error !== null && (
          <div className={css.errorBar} data-detail-error role="alert">
            <WarningIcon size={13} />
            <span className={css.errorText}>{error}</span>
          </div>
        )}

        <NoticeBar
          onOpenSession={(taskId, session) => {
            const task = tasks.find((candidate) => candidate.id === taskId)
            if (task !== undefined && session !== '') {
              viewRun(task.project, session)
            } else {
              props.onBack()
            }
          }}
        />

        {confirmDelete && existing !== null && (
          <div className={css.confirmBar} role="alert" data-detail-delete-confirm>
            <span className={css.confirmText}>
              {t('automations.deleteTaskConfirm', { name: existing.title })}
            </span>
            <button
              type="button"
              className={css.danger}
              data-detail-delete
              onClick={() => {
                void remove(existing.id).then(() => props.onBack())
              }}
            >
              {t('automations.delete')}
            </button>
            <button
              type="button"
              className={css.ghost}
              data-detail-delete-cancel
              onClick={() => setConfirmDelete(false)}
            >
              {t('automations.cancel')}
            </button>
          </div>
        )}

        {existing !== null && next !== null && (
          <section className={css.vitals} data-detail-vitals>
            <div className={css.vital}>
              <span className={css.vitalLabel}>{t('automations.nextRun')}</span>
              <span className={css.vitalValue} data-tone={next.tone}>
                {next.value}
              </span>
              {next.meta !== '' && <span className={css.vitalMeta}>{next.meta}</span>}
            </div>
            <div className={css.vital}>
              <span className={css.vitalLabel}>{t('automations.lastRun')}</span>
              <span className={css.vitalValue} data-tone={lastVital.tone}>
                {lastVital.value}
              </span>
              {lastVital.meta.length > 0 && (
                <span className={css.vitalMeta}>
                  {lastVital.meta.map((item) => (
                    <span key={item}>{item}</span>
                  ))}
                </span>
              )}
            </div>
            <div className={css.vital}>
              <span className={css.vitalLabel}>{t('automations.permissionVital')}</span>
              <span className={css.vitalValue}>
                {permission === 'read-only'
                  ? t('automations.permissionReadOnlyShort')
                  : t('automations.permissionAutoShort')}
              </span>
              <span className={css.vitalMeta}>
                {permission === 'read-only'
                  ? t('automations.permissionReadOnlyHint')
                  : t('automations.permissionAutoHint')}
              </span>
            </div>
          </section>
        )}

        <div className={css.columns}>
          <main className={css.main}>
            {isNew && (
              <section className={css.section}>
                <div className={css.sectionHead}>
                  <h2 className={css.sectionTitle}>{t('automations.fieldTitle')}</h2>
                </div>
                {titleField}
              </section>
            )}

            <section className={css.section} data-detail-instruction>
              <div className={css.sectionHead}>
                <h2 className={css.sectionTitle}>{t('automations.instruction')}</h2>
                <span className={css.sectionHint}>{t('automations.instructionHint')}</span>
              </div>
              <textarea
                className={css.promptInput}
                data-field="prompt"
                aria-label={t('automations.fieldPrompt')}
                rows={8}
                value={prompt}
                placeholder={t('automations.promptPlaceholder')}
                onChange={(event) => setPrompt(event.target.value)}
              />
              {isNew && <p className={css.note}>{t('automations.createNote')}</p>}
            </section>

            {existing !== null && (
              <section className={css.section} data-detail-last-result>
                <div className={css.sectionHead}>
                  <h2 className={css.sectionTitle}>{t('automations.lastResult')}</h2>
                  {lastRun !== null && (
                    <span className={css.sectionHint}>
                      {relativePast(lastRun.startedAt, now, locale)}
                    </span>
                  )}
                </div>
                {lastRun === null ? (
                  <p className={css.muted}>{t('automations.noRunsYet')}</p>
                ) : (
                  <div className={css.lastResult} data-tone={lastVital.tone}>
                    <div className={css.lastHead}>
                      <span className={css.lastStatus}>
                        {t(runStatusKey(lastRun.status))}
                      </span>
                      {lastRun.durationMs !== null && (
                        <span className={css.lastMeta}>
                          {durationText(lastRun.durationMs, locale)}
                        </span>
                      )}
                      <span className={css.lastMeta}>${lastRun.cost.toFixed(4)}</span>
                      <button
                        type="button"
                        className={css.textButton}
                        data-detail-last-view
                        onClick={() => viewRun(existing.project, lastRun.session)}
                      >
                        {t('automations.view')}
                      </button>
                    </div>
                    {note.kind === 'none' ? (
                      <p className={css.muted}>{t('automations.noSummary')}</p>
                    ) : (
                      <p className={css.lastNote} data-tone={note.kind}>
                        {note.text}
                      </p>
                    )}
                  </div>
                )}
              </section>
            )}

            {existing !== null && (
              <section className={css.section} data-detail-history>
                <div className={css.sectionHead}>
                  <h2 className={css.sectionTitle}>{t('automations.history')}</h2>
                  <span className={css.sectionHint}>
                    {t('automations.totalRuns', { n: existing.run_count })}
                  </span>
                </div>
                <RunHistory
                  runs={runs}
                  live={liveRun}
                  taskId={existing.id}
                  project={existing.project}
                  now={now}
                  onStop={(taskId) => void stop(taskId)}
                  onView={(projectPath, session) => viewRun(projectPath, session)}
                />
              </section>
            )}
          </main>

          <aside className={css.side}>
            <section className={css.section}>
              <div className={css.sectionHead}>
                <h2 className={css.sectionTitle}>{t('automations.fieldSchedule')}</h2>
                <span className={css.sectionHint}>{tz}</span>
              </div>
              <ScheduleField control={control} onChange={setControl} />
              {!scheduleComplete && (
                <span className={css.fieldHint}>{t('automations.scheduleIncomplete')}</span>
              )}
              {existing !== null && (
                <label className={css.checkRow}>
                  <input
                    type="checkbox"
                    checked={enabled}
                    data-detail-enabled
                    onChange={(event) => setEnabledField(event.target.checked)}
                  />
                  <span>{t('automations.bySchedule')}</span>
                </label>
              )}
            </section>

            <section className={css.section}>
              <div className={css.sectionHead}>
                <h2 className={css.sectionTitle}>{t('automations.execution')}</h2>
              </div>
              <div
                className={css.segment}
                role="radiogroup"
                aria-label={t('automations.fieldPermission')}
              >
                <button
                  type="button"
                  role="radio"
                  aria-checked={permission === 'auto'}
                  className={permission === 'auto' ? css.segmentActive : css.segmentOption}
                  data-permission="auto"
                  onClick={() => setPermission('auto')}
                >
                  <span className={css.segmentLabel}>{t('automations.permissionAutoShort')}</span>
                  <span className={css.segmentHint}>{t('automations.permissionAutoHint')}</span>
                </button>
                <button
                  type="button"
                  role="radio"
                  aria-checked={permission === 'read-only'}
                  className={permission === 'read-only' ? css.segmentActive : css.segmentOption}
                  data-permission="read-only"
                  onClick={() => setPermission('read-only')}
                >
                  <span className={css.segmentLabel}>{t('automations.permissionReadOnlyShort')}</span>
                  <span className={css.segmentHint}>{t('automations.permissionReadOnlyHint')}</span>
                </button>
              </div>

              <label className={css.field}>
                <span className={css.fieldLabel}>{t('automations.fieldModel')}</span>
                <select
                  className={css.select}
                  value={model ?? ''}
                  onChange={(event) => setModel(event.target.value === '' ? null : event.target.value)}
                >
                  <option value="">{t('automations.modelDefault')}</option>
                  {(models ?? []).map((entry) => (
                    <option key={`${entry.provider}/${entry.id}`} value={`${entry.provider}/${entry.id}`}>
                      {entry.provider}/{entry.id}
                    </option>
                  ))}
                </select>
              </label>

              <label className={css.field}>
                <span className={css.fieldLabel}>{t('automations.fieldThinking')}</span>
                <select
                  className={css.select}
                  value={thinking ?? ''}
                  onChange={(event) => setThinking(event.target.value === '' ? null : event.target.value)}
                >
                  <option value="">{t('automations.thinkingDefault')}</option>
                  {THINKING_LEVELS.map((level) => (
                    <option key={level} value={level}>
                      {level}
                    </option>
                  ))}
                </select>
              </label>

              <button
                type="button"
                className={css.advancedToggle}
                data-advanced-toggle
                aria-expanded={advanced}
                onClick={() => setAdvanced(!advanced)}
              >
                {advanced ? <ChevronDownIcon size={12} /> : <ChevronRightIcon size={12} />}
                {t('automations.advanced')}
              </button>
              {advanced && (
                <div className={css.advancedGrid}>
                  <label className={css.field}>
                    <span className={css.fieldLabel}>{t('automations.fieldTimeout')}</span>
                    <input
                      className={css.input}
                      value={timeoutMinutes}
                      inputMode="numeric"
                      onChange={(event) => setTimeoutMinutes(event.target.value)}
                    />
                  </label>
                  <label className={css.field}>
                    <span className={css.fieldLabel}>{t('automations.fieldMaxRuns')}</span>
                    <input
                      className={css.input}
                      value={maxRuns}
                      inputMode="numeric"
                      placeholder="—"
                      onChange={(event) => setMaxRuns(event.target.value)}
                    />
                  </label>
                  <label className={css.field}>
                    <span className={css.fieldLabel}>{t('automations.fieldKeepRuns')}</span>
                    <input
                      className={css.input}
                      value={keepRuns}
                      inputMode="numeric"
                      onChange={(event) => setKeepRuns(event.target.value)}
                    />
                  </label>
                </div>
              )}
            </section>

            <section className={css.section}>
              <div className={css.sectionHead}>
                <h2 className={css.sectionTitle}>{t('automations.fieldProject')}</h2>
              </div>
              <input
                className={css.input}
                data-field="project"
                aria-label={t('automations.fieldProject')}
                value={projectField}
                placeholder={project}
                onChange={(event) => setProjectField(event.target.value)}
              />
              <p className={css.fieldHint}>{t('automations.projectHint')}</p>
            </section>
          </aside>
        </div>
      </div>
    </div>
  )
}

const AUTOMATION_TEMPLATE_BY_ID = new Map(
  AUTOMATION_TEMPLATES.map((template) => [template.id, template]),
)
