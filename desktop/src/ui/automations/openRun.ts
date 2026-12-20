/** Open the session of a task's live round, through the project switch. The
 * row's verb (on the panel) and the finished-run notice (on the overview)
 * both lead here; the chain is async, so callers fire and forget. */

import type { AutomationTaskView } from '../../rpc/types.ts'

export function openLiveRun(tasks: AutomationTaskView[], taskId: string): void {
  const task = tasks.find((candidate) => candidate.id === taskId)
  const session = task?.current?.run?.session
  if (task === undefined || session === undefined || session === '') return
  void import('../../state/automationNav.ts').then((module) =>
    module.openAutomationRun(task.project, session),
  )
}
