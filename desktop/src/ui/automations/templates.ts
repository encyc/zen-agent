/** The automation templates: four ready-made tasks whose prompts are complete
 * agent instructions (spec §7.8) — what to do, and how to write the report.
 * The analysis ones are read-only on purpose: looking is enough. */

import type { AutomationInput } from '../../state/automationsStore.ts'

export interface AutomationTemplate {
  id: string
  title: { zh: string; en: string }
  prompt: { zh: string; en: string }
  schedule: Record<string, unknown>
  permission: 'auto' | 'read-only'
}

export const AUTOMATION_TEMPLATES: AutomationTemplate[] = [
  {
    id: 'standup',
    title: { zh: '晨会动态', en: 'Standup digest' },
    prompt: {
      zh: '浏览当前项目昨天以来的变化：git log/diff、新提交、打开的 TODO。写一段可以直接贴进晨会消息的汇报：先一句话总结昨天完成了什么，再列今天值得注意的三件事以内（按重要性排序），每件附上文件或提交号。没有值得说的就用一句话说明。',
      en: "Review what changed in this project since yesterday: git log/diff, new commits, open TODOs. Write a standup-ready report: one sentence on what was completed, then at most three things worth attention today (most important first), each with a file or commit reference. If there is nothing to report, say so in one sentence.",
    },
    schedule: { kind: 'daily', at: '09:00' },
    permission: 'auto',
  },
  {
    id: 'risk-scan',
    title: { zh: '风险扫描', en: 'Risk scan' },
    prompt: {
      zh: '只读检查当前项目：git status 里的未提交改动、明显的 TODO/FIXME/XXX、依赖清单里标注了已知问题的条目、以及任何看起来危险的操作痕迹（硬编码密钥、被跳过的测试）。按严重程度排序输出；每条说明它在哪个文件、为什么值得注意、建议谁来看。没有异常也要一句话确认检查过。',
      en: "Read-only scan of this project: uncommitted changes in git status, obvious TODO/FIXME/XXX markers, dependency entries with known advisories, and any dangerous traces (hard-coded secrets, skipped tests). Order findings by severity; for each, name the file, why it matters, and who should look. Confirm the scan with one sentence even when nothing is found.",
    },
    schedule: { kind: 'weekly', days: [1, 2, 3, 4, 5], at: '09:00' },
    permission: 'read-only',
  },
  {
    id: 'deps',
    title: { zh: '依赖体检', en: 'Dependency check' },
    prompt: {
      zh: '只读检查项目的依赖清单（package.json / pyproject.toml / Cargo.toml 等按项目实际）：列出直接依赖里明显过时的主版本、标记了已知安全通告的包、以及互相冲突的版本约束。每条给出包名、当前版本、问题一句话。全部正常就用一句话确认。',
      en: "Read-only check of the project's manifests (package.json / pyproject.toml / Cargo.toml as applicable): list direct dependencies on clearly outdated majors, packages with known advisories, and conflicting version constraints. For each: name, current version, one sentence on the problem. One sentence confirming all-clear when nothing shows up.",
    },
    schedule: { kind: 'weekly', days: [1], at: '09:00' },
    permission: 'read-only',
  },
  {
    id: 'uncommitted',
    title: { zh: '未提交变更提醒', en: 'Uncommitted changes watch' },
    prompt: {
      zh: '查看 git status 和 diff 的统计（不要展开大段 diff）。如果工作区是干净的，输出一句话"干净"。否则按文件列出未提交的改动：路径、改动规模（+/-行数）、一句话推断它是什么（从 diff 内容判断）。如果改动看起来已经堆了一天以上，提醒一句该提交或该开分支。',
      en: "Look at git status and diff --stat (never dump full diffs). If the worktree is clean, output one sentence saying so. Otherwise list uncommitted changes per file: path, size in +/- lines, one sentence inferring what it is from the content. If changes look more than a day old, add a reminder to commit or branch.",
    },
    schedule: { kind: 'daily', at: '18:00' },
    permission: 'auto',
  },
]

/** A template → a complete create payload, in the interface language. */
export function fromTemplate(
  template: AutomationTemplate,
  locale: 'zh' | 'en',
  project: string,
): AutomationInput {
  return {
    title: template.title[locale],
    prompt: template.prompt[locale],
    project,
    schedule: template.schedule,
    permission: template.permission,
    model: null,
    thinking: null,
    timeout_minutes: 30,
    max_runs: null,
    keep_runs: 20,
  }
}
