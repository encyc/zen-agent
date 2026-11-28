/** The task detail page: create and edit share one form. This task owns the
 * shell and the three identity fields (title, prompt, project) plus a
 * read-only schedule line; Task 5 brings the full schedule control, the
 * pickers and the advanced section. */

import { useEffect, useState } from 'react'
import { useAutomationsStore } from '../../state/automationsStore.ts'
import { scheduleText } from '../../state/automationsView.ts'
import { useSettingsStore } from '../../state/stores'
import { useAppStore } from '../../state/appStore.ts'
import { useT } from '../../i18n/locale'
import { AUTOMATION_TEMPLATES, fromTemplate } from './templates'
import css from './TaskDetailPage.module.css'

export function TaskDetailPage(props: {
  taskId: string | null
  templateId?: string
  onBack(): void
}) {
  const t = useT()
  const locale = useSettingsStore((state) => state.locale)
  const project = useAppStore((state) => state.project) ?? ''
  const tasks = useAutomationsStore((state) => state.tasks)
  const create = useAutomationsStore((state) => state.create)
  const update = useAutomationsStore((state) => state.update)
  const error = useAutomationsStore((state) => state.error)
  const existing = props.taskId === null ? null : (tasks.find((task) => task.id === props.taskId) ?? null)
  const template = props.templateId === undefined
    ? null
    : (AUTOMATION_TEMPLATE_BY_ID.get(props.templateId) ?? null)

  const [title, setTitle] = useState('')
  const [prompt, setPrompt] = useState('')
  const [projectField, setProjectField] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (existing !== null) {
      setTitle(existing.title)
      setPrompt(existing.prompt)
      setProjectField(existing.project)
    } else if (template !== null) {
      const input = fromTemplate(template, locale, project)
      setTitle(input.title)
      setPrompt(input.prompt)
      setProjectField(input.project)
    } else {
      setProjectField((current) => current || project)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- one prefill pass
  }, [props.taskId, props.templateId])

  const save = async () => {
    setSaving(true) // the button answers at once
    const input = {
      title: title.trim(),
      prompt: prompt.trim(),
      project: projectField.trim() || project,
      schedule: existing?.schedule ?? template?.schedule ?? { kind: 'daily', at: '09:00' },
      permission:
        existing?.permission === 'read-only' || template?.permission === 'read-only'
          ? ('read-only' as const)
          : ('auto' as const),
      model: existing?.model ?? null,
      thinking: existing?.thinking ?? null,
      timeout_minutes: existing?.timeout_minutes ?? 30,
      max_runs: existing?.max_runs ?? null,
      keep_runs: existing?.keep_runs ?? 20,
    }
    if (existing !== null) {
      await update(existing.id, input)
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

  return (
    <div className={css.page} data-automations-detail-page>
      <header className={css.header}>
        <button type="button" className={css.back} data-detail-back onClick={props.onBack}>
          ←
        </button>
        <h1 className={css.title}>
          {existing === null ? t('automations.create') : t('automations.detailEdit')}
        </h1>
        <div className={css.spacer} />
        <button
          type="button"
          className={css.primary}
          data-detail-save
          disabled={saving || title.trim() === '' || prompt.trim() === ''}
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

      <label className={css.field}>
        <span className={css.label}>{t('automations.fieldTitle')}</span>
        <input
          className={css.input}
          data-field="title"
          value={title}
          onChange={(event) => setTitle(event.target.value)}
        />
      </label>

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

      <div className={css.field}>
        <span className={css.label}>{t('automations.fieldSchedule')}</span>
        <div className={css.scheduleReadonly} data-schedule-text>
          {(existing ?? template) !== null
            ? scheduleText(
                (existing ?? template)?.schedule ?? {},
                locale,
              )
            : t('automations.scheduleDefault')}
        </div>
      </div>
    </div>
  )
}

const AUTOMATION_TEMPLATE_BY_ID = new Map(
  AUTOMATION_TEMPLATES.map((template) => [template.id, template]),
)
