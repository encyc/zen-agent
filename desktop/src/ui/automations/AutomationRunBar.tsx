/** The composer's run bar: while the OPEN session belongs to a live automation
 * round, it replaces the send button — the round owns the slot, typing into
 * it would interleave with the agent's transcript. */

import { useEffect, useState, type ReactNode } from 'react'
import { useAutomationsStore } from '../../state/automationsStore.ts'
import { runBarState } from '../../state/automationRunBar.ts'
import { useSettingsStore } from '../../state/stores'
import { useT } from '../../i18n/locale'
import css from './AutomationRunBar.module.css'

export function AutomationRunBar(props: { currentPath: string; children?: ReactNode }) {
  const t = useT()
  const locale = useSettingsStore((state) => state.locale)
  const tasks = useAutomationsStore((state) => state.tasks)
  const stop = useAutomationsStore((state) => state.stop)
  const goAutomations = useAutomationsStoreGoAutomations()
  const [now, setNow] = useState(() => Date.now() / 1000)

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now() / 1000), 1000)
    return () => clearInterval(timer)
  }, [])

  const state = runBarState(tasks, props.currentPath, now)
  if (state === null) return props.children ?? null
  return (
    <div className={css.bar} data-automation-run-bar>
      <span className={css.dot} aria-hidden>●</span>
      <span className={css.text}>
        {locale === 'zh'
          ? `自动化任务运行中 · 第 ${state.runNumber} 次 · 已运行 ${state.elapsedS} 秒`
          : `automation run in progress · #${state.runNumber} · ${state.elapsedS}s`}
        <span className={css.titleHidden}>{state.title}</span>
      </span>
      <button
        type="button"
        className={css.open}
        onClick={() => goAutomations()}
      >
        {t('automations.title')}
      </button>
      <button
        type="button"
        className={css.stop}
        data-automation-stop
        onClick={() => void stop(state.taskId)}
      >
        {t('automations.stop')}
      </button>
    </div>
  )
}

function useAutomationsStoreGoAutomations(): () => void {
  return () =>
    void import('../../state/automationNav.ts').then((module) => module.goAutomations())
}
