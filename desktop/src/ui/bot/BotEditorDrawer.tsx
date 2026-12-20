/** Right-hand inspector drawer to create or edit a Bot spec.
 * Any plaintext Feishu/DingTalk secret input is saved via `secrets.set` FIRST,
 * and only the resulting `secret://<key>` reference is written into `saveBot`. */

import { useEffect, useId, useMemo, useState } from 'react'
import { useT } from '../../i18n/locale.ts'
import { useBotStore, type BotSummary } from '../../state/botStore.ts'
import { useCatalogStore, useSkillsStore } from '../../state/stores.ts'
import { emptyControl } from '../../state/scheduleControl.ts'
import { ScheduleField } from '../automations/ScheduleField.tsx'
import { FolderIcon } from '../icons.tsx'
import { pickProjectFolder } from '../sessions/fileDialog.ts'
import {
  createBotEditorForm,
  parseSkillsAllowText,
  saveBotEditorFlow,
  toggleSkillInAllowText,
  triggerScheduleString,
  type BotChannelDraft,
  type BotEditorForm,
  type BotPermissionMode,
  type BotTriggerDraft,
} from './botDrawerHelpers.ts'
import css from './BotPage.module.css'

export interface BotEditorDrawerProps {
  botId: string | null
  bots: BotSummary[]
  onSaved(bot: BotSummary): void
  onDeleted(botId: string): void
}

export function BotEditorDrawer({
  botId,
  bots,
  onSaved,
  onDeleted,
}: BotEditorDrawerProps): JSX.Element {
  const t = useT()
  const modelListId = useId()
  const catalogModels = useCatalogStore((s) => s.models)
  const discoveredSkills = useSkillsStore((s) => s.skills)
  const existing = botId ? bots.find((b) => b.id === botId) : undefined
  const [form, setForm] = useState<BotEditorForm>(() => createBotEditorForm(existing))
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const selectedSkills = useMemo(
    () => new Set(parseSkillsAllowText(form.skills_allow_text)),
    [form.skills_allow_text],
  )

  useEffect(() => {
    setForm(createBotEditorForm(existing))
    setError(null)
    // eslint-disable-next-line react-hooks/exhaustive-deps -- resets only when another bot is opened, so the id is the key rather than the object: the store re-creates a bot entry on every refresh, and listing `existing` would wipe the form mid-edit
  }, [botId, existing?.id])

  const patch = (next: Partial<BotEditorForm>): void => {
    setForm((prev) => ({ ...prev, ...next }))
  }

  const addTrigger = (): void => {
    const control = emptyControl()
    const next: BotTriggerDraft = {
      id: `trigger-${form.triggers.length + 1}`,
      schedule: triggerScheduleString(control),
      prompt: '',
      enabled: true,
      unattended_policy: 'read_only',
      deliver_channel_id: '',
      deliver_target_id: '',
      control,
    }
    patch({ triggers: [...form.triggers, next] })
  }

  const updateTrigger = (idx: number, next: Partial<BotTriggerDraft>): void => {
    patch({
      triggers: form.triggers.map((tr, i) => (i === idx ? { ...tr, ...next } : tr)),
    })
  }

  const removeTrigger = (idx: number): void => {
    patch({ triggers: form.triggers.filter((_, i) => i !== idx) })
  }

  const addChannel = (type: 'feishu' | 'dingtalk'): void => {
    const id = `${type}-${form.channels.length + 1}`
    const next: BotChannelDraft = {
      id,
      type,
      transport: type === 'feishu' ? 'websocket' : 'stream',
      credentials_ref: '',
      secret_key: `${form.id.trim() || 'bot'}_${type}_${form.channels.length + 1}`,
      secret_value: '',
    }
    patch({ channels: [...form.channels, next] })
  }

  const updateChannel = (idx: number, next: Partial<BotChannelDraft>): void => {
    patch({
      channels: form.channels.map((ch, i) => (i === idx ? { ...ch, ...next } : ch)),
    })
  }

  const removeChannel = (idx: number): void => {
    patch({ channels: form.channels.filter((_, i) => i !== idx) })
  }

  const handleSubmit = async (e: React.FormEvent): Promise<void> => {
    e.preventDefault()
    if (!form.id.trim()) {
      setError(t('bot.editor.idRequired'))
      return
    }
    setSaving(true)
    setError(null)
    const store = useBotStore.getState()
    const result = await saveBotEditorFlow(
      form,
      {
        setSecret: (key, value) => store.setSecret(key, value),
        saveBot: (spec) => store.saveBot(spec),
        getNotice: () => useBotStore.getState().notice,
      },
      existing?.spec,
    )
    setSaving(false)
    if (!result.ok || !result.bot) {
      setError(result.error ?? 'Save failed')
      return
    }
    onSaved(result.bot)
  }

  const handleDelete = async (): Promise<void> => {
    if (!existing) return
    setSaving(true)
    const ok = await useBotStore.getState().deleteBot(existing.id)
    setSaving(false)
    if (ok) onDeleted(existing.id)
  }

  return (
    <form className={css.drawerStack} onSubmit={(e) => void handleSubmit(e)}>
      {error !== null && <p className={css.error}>{error}</p>}

      <label className={css.fieldGroup}>
        <span className={css.fieldLabel}>{t('bot.editor.id')}</span>
        <input
          className={css.fieldInput}
          value={form.id}
          disabled={Boolean(existing)}
          placeholder={t('bot.editor.idPlaceholder')}
          onChange={(e) => patch({ id: e.target.value })}
        />
      </label>

      <label className={css.fieldGroup}>
        <span className={css.fieldLabel}>{t('bot.editor.name')}</span>
        <input
          className={css.fieldInput}
          value={form.name}
          placeholder={t('bot.editor.namePlaceholder')}
          onChange={(e) => patch({ name: e.target.value })}
        />
      </label>

      <label className={css.fieldGroup}>
        <span className={css.fieldLabel}>{t('bot.editor.description')}</span>
        <input
          className={css.fieldInput}
          value={form.description}
          onChange={(e) => patch({ description: e.target.value })}
        />
      </label>

      <div className={css.fieldGroup}>
        <label className={css.fieldLabel} htmlFor={`${modelListId}-ws`}>
          {t('bot.editor.workspace')}
        </label>
        <div className={css.inputWithBtn}>
          <input
            id={`${modelListId}-ws`}
            className={css.fieldInput}
            value={form.workspace_root}
            placeholder="/path/to/workspace"
            onChange={(e) => patch({ workspace_root: e.target.value })}
          />
          <button
            type="button"
            className={css.actionBtn}
            title={t('bot.editor.browse')}
            aria-label={t('bot.editor.browse')}
            onClick={() => {
              void pickProjectFolder().then((picked) => {
                if (picked) patch({ workspace_root: picked })
              })
            }}
          >
            <FolderIcon size={13} />
            <span>{t('bot.editor.browse')}</span>
          </button>
        </div>
      </div>

      <label className={css.fieldGroup}>
        <span className={css.fieldLabel}>{t('bot.editor.model')}</span>
        <input
          className={css.fieldInput}
          list={modelListId}
          value={form.model}
          placeholder={t('bot.editor.modelPlaceholder')}
          onChange={(e) => patch({ model: e.target.value })}
        />
        <datalist id={modelListId}>
          {catalogModels.map((m) => {
            const fullId = `${m.provider}/${m.id}`
            return (
              <option key={fullId} value={fullId}>
                {m.id} ({m.provider})
              </option>
            )
          })}
        </datalist>
      </label>

      <label className={css.fieldGroup}>
        <span className={css.fieldLabel}>{t('bot.editor.systemPrompt')}</span>
        <textarea
          className={css.fieldTextarea}
          rows={3}
          value={form.system_prompt}
          onChange={(e) => patch({ system_prompt: e.target.value })}
        />
      </label>

      <div className={css.fieldGroup}>
        <label className={css.checkRow}>
          <input
            type="checkbox"
            checked={form.skills_enabled}
            onChange={(e) => patch({ skills_enabled: e.target.checked })}
          />
          <span className={css.fieldLabel}>{t('bot.editor.skillsEnabled')}</span>
        </label>
        {discoveredSkills.length > 0 && (
          <div className={css.fieldGroup}>
            <span className={css.meta}>{t('bot.editor.discoveredSkills')}</span>
            <div className={css.chipRow}>
              {discoveredSkills.map((sk) => {
                const active = selectedSkills.has(sk.name)
                return (
                  <button
                    key={sk.name}
                    type="button"
                    className={active ? css.skillChipActive : css.skillChip}
                    aria-pressed={active}
                    title={sk.description || sk.path}
                    onClick={() =>
                      patch({
                        skills_allow_text: toggleSkillInAllowText(
                          form.skills_allow_text,
                          sk.name,
                        ),
                      })
                    }
                  >
                    {sk.name}
                  </button>
                )
              })}
            </div>
          </div>
        )}
        <input
          className={css.fieldInput}
          value={form.skills_allow_text}
          placeholder={t('bot.editor.skills')}
          onChange={(e) => patch({ skills_allow_text: e.target.value })}
        />
        <textarea
          className={css.fieldTextarea}
          rows={2}
          value={form.extra_skill_dirs_text}
          placeholder={t('bot.editor.extraSkillDirs')}
          onChange={(e) => patch({ extra_skill_dirs_text: e.target.value })}
        />
      </div>

      <label className={css.fieldGroup}>
        <span className={css.fieldLabel}>{t('bot.editor.permission')}</span>
        <select
          className={css.fieldInput}
          value={form.permission_mode}
          onChange={(e) => patch({ permission_mode: e.target.value as BotPermissionMode })}
        >
          <option value="read_only">{t('bot.editor.permission.read_only')}</option>
          <option value="ask">{t('bot.editor.permission.ask')}</option>
          <option value="auto">{t('bot.editor.permission.auto')}</option>
        </select>
      </label>

      <section className={css.drawerSection}>
        <div className={css.drawerSectionHead}>
          <span className={css.fieldLabel}>{t('bot.editor.triggers')}</span>
          <button type="button" className={css.actionBtn} onClick={addTrigger}>
            {t('bot.editor.addTrigger')}
          </button>
        </div>

        {form.triggers.map((tr, idx) => (
          <div key={idx} className={css.drawerSubCard}>
            <div className={css.drawerSectionHead}>
              <input
                className={css.fieldInput}
                value={tr.id}
                aria-label={t('bot.editor.triggerId')}
                placeholder={t('bot.editor.triggerId')}
                onChange={(e) => updateTrigger(idx, { id: e.target.value })}
              />
              <button
                type="button"
                className={css.linkBtn}
                onClick={() => removeTrigger(idx)}
              >
                {t('bot.editor.remove')}
              </button>
            </div>
            <ScheduleField
              control={tr.control}
              onChange={(control) =>
                updateTrigger(idx, {
                  control,
                  schedule: triggerScheduleString(control),
                })
              }
            />
            <textarea
              className={css.fieldTextarea}
              rows={2}
              value={tr.prompt}
              placeholder={t('bot.editor.triggerPrompt')}
              onChange={(e) => updateTrigger(idx, { prompt: e.target.value })}
            />
          </div>
        ))}
      </section>

      <section className={css.drawerSection}>
        <div className={css.drawerSectionHead}>
          <span className={css.fieldLabel}>{t('bot.editor.channels')}</span>
          <div className={css.inlineActions}>
            <button type="button" className={css.actionBtn} onClick={() => addChannel('feishu')}>
              {t('bot.editor.addFeishu')}
            </button>
            <button type="button" className={css.actionBtn} onClick={() => addChannel('dingtalk')}>
              {t('bot.editor.addDingtalk')}
            </button>
          </div>
        </div>
        <p className={css.hint}>{t('bot.editor.secretHint')}</p>

        {form.channels.map((ch, idx) => (
          <div key={idx} className={css.drawerSubCard}>
            <div className={css.drawerSectionHead}>
              <span className={css.sourceBadge} data-tone={ch.type}>
                {ch.type === 'feishu' || ch.type === 'dingtalk'
                  ? t(`bot.channel.${ch.type}`)
                  : ch.type}
              </span>
              <button
                type="button"
                className={css.linkBtn}
                onClick={() => removeChannel(idx)}
              >
                {t('bot.editor.remove')}
              </button>
            </div>
            <input
              className={css.fieldInput}
              value={ch.id}
              placeholder={t('bot.editor.channelId')}
              onChange={(e) => updateChannel(idx, { id: e.target.value })}
            />
            {ch.credentials_ref && (
              <div className={css.meta}>
                {t('bot.editor.secretRef')}: <code>{ch.credentials_ref}</code>
              </div>
            )}
            <input
              className={css.fieldInput}
              value={ch.secret_key}
              placeholder={t('bot.editor.secretKey')}
              onChange={(e) => updateChannel(idx, { secret_key: e.target.value })}
            />
            <input
              type="password"
              className={css.fieldInput}
              value={ch.secret_value}
              autoComplete="off"
              placeholder={t('bot.editor.secretInput')}
              onChange={(e) => updateChannel(idx, { secret_value: e.target.value })}
            />
          </div>
        ))}
      </section>

      <div className={css.drawerActions}>
        <button type="submit" className={css.primary} disabled={saving}>
          {t(saving ? 'bot.editor.saving' : 'bot.editor.save')}
        </button>
        {existing && (
          <button
            type="button"
            className={css.danger}
            disabled={saving}
            onClick={() => void handleDelete()}
          >
            {t('bot.editor.delete')}
          </button>
        )}
      </div>
    </form>
  )
}
