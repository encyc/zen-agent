/** The task detail page: create and edit share one form. The settings tab:
 * the schedule control (validated and previewed by the backend's `preview`
 * op — one implementation), the permission tier with its boundary sentence,
 * model/thinking pickers, and the advanced numbers. */

import { useEffect, useState } from 'react'
import {
  useAutomationsStore,
  type AutomationInput,
} from '../../state/automationsStore.ts'
import { useSettingsStore, useCatalogStore } from '../../state/stores'
import { useAppStore } from '../../state/appStore.ts'
import { taskStatus } from '../../state/automationsStore.ts'
import { tzLabel } from '../../state/automationsView.ts'
import {
  controlFromSchedule,
  emptyControl,
  scheduleFromControl,
  type ScheduleControl,
} from '../../state/scheduleControl.ts'
import { useT } from '../../i18n/locale'
import { AUTOMATION_TEMPLATES, fromTemplate } from './templates'
import { ScheduleField } from './ScheduleField'
import { NoticeBar } from './NoticeBar'
import { RunHistory } from './RunHistory'
import css from './TaskDetailPage.module.css'

const THINKING_LEVELS = ['off', 'low', 'medium', 'high', 'max'] as const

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
  const error = useAutomationsStore((state) => state.error)
  const existing =
    props.taskId === null
      ? null
      : (tasks.find((task) => task.id === props.taskId) ?? null)
  const template =
    props.templateId === undefined
      ? null
      : (AUTOMATION_TEMPLATE_BY_ID.get(props.templateId) ?? null)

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

  useEffect(() => {
    if (existing !== null) {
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
    } else if (template !== null) {
      const input = fromTemplate(template, locale, project)
      setTitle(input.title)
      setPrompt(input.prompt)
      setProjectField(input.project)
      setControl(controlFromSchedule(input.schedule))
      setPermission(input.permission)
    } else {
      setProjectField((current) => current || project)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- one prefill pass
  }, [props.taskId, props.templateId])

  // The history loads once per opened task; pushes re-run it (applyEvents).
  useEffect(() => {
    if (props.taskId !== null) void loadRuns(props.taskId)
  }, [props.taskId, loadRuns])

  const liveRun =
    existing?.current?.run ?? runs.find((row) => row.status === 'running') ?? null

  const schedule = scheduleFromControl(control)

  const buildInput = (): AutomationInput => ({
    title: title.trim(),
    prompt: prompt.trim(),
    project: projectField.trim() || project,
    schedule:
      schedule ?? (existing?.schedule ?? template?.schedule ?? { kind: 'daily', at: '09:00' }),
    permission,
    model,
    thinking,
    timeout_minutes: Number(timeoutMinutes) > 0 ? Number(timeoutMinutes) : 30,
    max_runs: maxRuns.trim() === '' ? null : Number(maxRuns),
    keep_runs: Number(keepRuns) > 0 ? Number(keepRuns) : 20,
  })

  const save = async () => {
    setSaving(true) // the button answers at once
    const input = buildInput()
    if (existing !== null) {
      await update(existing.id, input)
      if (enabled !== (existing.status !== 'paused')) {
        await setEnabled(existing.id, enabled)
      }
      // Success = no inline error: back to the list, onto the saved card.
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

  const status = existing === null ? null : taskStatus(existing, requested[existing.id])
  const scheduleComplete = schedule !== null

  return (
    <div className={css.page} data-automations-detail-page>
      <header className={css.header}>
        <button type="button" className={css.back} data-detail-back onClick={props.onBack}>
          ←
        </button>
        <h1 className={css.title}>
          {existing === null ? t('automations.create') : t('automations.detailEdit')}
        </h1>
        {status !== null && (
          <span className={css.statusChip} data-detail-status>
            {t(
              status === 'ok'
                ? 'automations.ok'
                : `automations.${status}`,
            )}
          </span>
        )}
        <div className={css.spacer} />
        {existing !== null && (
          <button
            type="button"
            className={css.primary}
            data-detail-run
            disabled={!schedulerActive}
            onClick={() => void runNow(existing.id)}
          >
            {t('automations.run')}
          </button>
        )}
        {existing !== null && (
          <select
            className={css.input}
            data-detail-menu
            value=""
            onChange={(event) => {
              const action = event.target.value
              if (action === 'pause') void setEnabled(existing.id, !enabled)
              if (action === 'copy') {
                void create({
                  title: `${title.trim()} · 2`,
                  prompt: prompt.trim(),
                  project: projectField.trim() || project,
                  schedule: schedule ?? existing.schedule,
                  permission,
                  model,
                  thinking,
                  timeout_minutes: Number(timeoutMinutes) || 30,
                  max_runs: maxRuns.trim() === '' ? null : Number(maxRuns),
                  keep_runs: Number(keepRuns) || 20,
                }).then((created) => {
                  if (created !== null) props.onBack()
                })
              }
              if (action === 'delete') {
                void useAutomationsStore.getState().remove(existing.id).then(() => props.onBack())
              }
            }}
          >
            <option value="">⋯</option>
            <option value="pause">{enabled ? t('automations.pause') : t('automations.resume')}</option>
            <option value="copy">{t('automations.menu.copy')}</option>
            <option value="delete">{t('automations.delete')}</option>
          </select>
        )}
        <button
          type="button"
          className={css.primary}
          data-detail-save
          disabled={
            saving ||
            title.trim() === '' ||
            prompt.trim() === '' ||
            !scheduleComplete
          }
          onClick={() => void save()}
        >
          {saving ? t('automations.saving') : t('automations.save')}
        </button>
      </header>

      {error !== null && (
        <div className={css.errorBar} data-detail-error role="alert">
          {error}
        </div>
      )}

      <NoticeBar
        onOpenSession={(taskId, session) => {
          const task = tasks.find((candidate) => candidate.id === taskId)
          if (task !== undefined && session !== '') {
            void import('../../state/automationNav.ts').then((module) =>
              module.openAutomationRun(task.project, session),
            )
          } else {
            props.onBack()
          }
        }}
      />

      {existing !== null && (
        <label className={css.inlineField}>
          <input
            type="checkbox"
            checked={enabled}
            onChange={(event) => setEnabledField(event.target.checked)}
          />
          <span>{t('automations.bySchedule')}</span>
        </label>
      )}

      <label className={css.field}>
        <span className={css.label}>{t('automations.fieldTitle')}</span>
        <input
          className={css.input}
          data-field="title"
          value={title}
          onChange={(event) => setTitle(event.target.value)}
        />
      </label>

      <div className={css.field}>
        <span className={css.label}>{t('automations.fieldSchedule')}</span>
        <ScheduleField control={control} onChange={setControl} />
        {!scheduleComplete && (
          <span className={css.hint}>{t('automations.scheduleIncomplete')}</span>
        )}
      </div>

      <label className={css.field}>
        <span className={css.label}>{t('automations.fieldPrompt')}</span>
        <textarea
          className={css.input}
          data-field="prompt"
          rows={6}
          value={prompt}
          onChange={(event) => setPrompt(event.target.value)}
        />
      </label>

      <label className={css.field}>
        <span className={css.label}>{t('automations.fieldProject')}</span>
        <input
          className={css.input}
          data-field="project"
          value={projectField}
          onChange={(event) => setProjectField(event.target.value)}
        />
      </label>

      <div className={css.field} data-field="permission">
        <span className={css.label}>{t('automations.fieldPermission')}</span>
        <div className={css.row}>
          <label className={css.inlineField}>
            <input
              type="radio"
              name="permission"
              checked={permission === 'auto'}
              onChange={() => setPermission('auto')}
            />
            <span>{t('automations.permissionAuto')}</span>
          </label>
          <label className={css.inlineField}>
            <input
              type="radio"
              name="permission"
              checked={permission === 'read-only'}
              onChange={() => setPermission('read-only')}
            />
            <span>{t('automations.permissionReadOnly')}</span>
          </label>
        </div>
      </div>

      <div className={css.row}>
        <label className={css.field}>
          <span className={css.label}>{t('automations.fieldModel')}</span>
          <select
            className={css.input}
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
          <span className={css.label}>{t('automations.fieldThinking')}</span>
          <select
            className={css.input}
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
      </div>

      <button
        type="button"
        className={css.advancedToggle}
        data-advanced-toggle
        onClick={() => setAdvanced(!advanced)}
      >
        {advanced ? '▾' : '▸'} {t('automations.advanced')}
      </button>
      {advanced && (
        <div className={css.row}>
          <label className={css.field}>
            <span className={css.label}>{t('automations.fieldTimeout')}</span>
            <input
              className={css.input}
              value={timeoutMinutes}
              inputMode="numeric"
              onChange={(event) => setTimeoutMinutes(event.target.value)}
            />
          </label>
          <label className={css.field}>
            <span className={css.label}>{t('automations.fieldMaxRuns')}</span>
            <input
              className={css.input}
              value={maxRuns}
              inputMode="numeric"
              placeholder="—"
              onChange={(event) => setMaxRuns(event.target.value)}
            />
          </label>
          <label className={css.field}>
            <span className={css.label}>{t('automations.fieldKeepRuns')}</span>
            <input
              className={css.input}
              value={keepRuns}
              inputMode="numeric"
              onChange={(event) => setKeepRuns(event.target.value)}
            />
          </label>
        </div>
      )}

      {existing !== null && (
        <section className={css.historySection} data-detail-history>
          <h2 className={css.historyTitle}>{t('automations.history')}</h2>
          <RunHistory
            runs={runs}
            live={liveRun}
            taskId={existing.id}
            project={existing.project}
            now={Date.now() / 1000}
            onStop={(taskId) => void stop(taskId)}
            onView={(project, session) => {
              void import('../../state/automationNav.ts').then((module) =>
                module.openAutomationRun(project, session),
              )
            }}
          />
        </section>
      )}

      <span className={css.tz}>{tzLabel(-new Date().getTimezoneOffset())}</span>
    </div>
  )
}

const AUTOMATION_TEMPLATE_BY_ID = new Map(
  AUTOMATION_TEMPLATES.map((template) => [template.id, template]),
)
