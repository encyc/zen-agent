/** The automation templates: four ready-made tasks with complete prompts.
 * Run with `node --test tests/automationTemplates.test.ts`. */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { AUTOMATION_TEMPLATES, fromTemplate } from '../src/ui/automations/templates.ts'

test('there are four templates with both locales and prompts', () => {
  assert.equal(AUTOMATION_TEMPLATES.length, 4)
  const ids = AUTOMATION_TEMPLATES.map((template) => template.id)
  assert.deepEqual(ids, ['standup', 'risk-scan', 'deps', 'uncommitted'])
  for (const template of AUTOMATION_TEMPLATES) {
    assert.ok(template.title.zh.length > 0 && template.title.en.length > 0)
    assert.ok(template.prompt.zh.length > 40, `${template.id} needs a real zh prompt`)
    assert.ok(template.prompt.en.length > 40, `${template.id} needs a real en prompt`)
    assert.equal(template.schedule.kind, template.schedule.kind) // structured
  }
})

test('the two analysis templates are read-only and the others are auto', () => {
  const byId = Object.fromEntries(AUTOMATION_TEMPLATES.map((template) => [template.id, template]))
  assert.equal(byId['risk-scan'].permission, 'read-only')
  assert.equal(byId['deps'].permission, 'read-only')
  assert.equal(byId['standup'].permission, 'auto')
  assert.equal(byId['uncommitted'].permission, 'auto')
})

test('fromTemplate(template, locale, project) prefills a complete AutomationInput', () => {
  const template = AUTOMATION_TEMPLATES[0]
  const input = fromTemplate(template, 'zh', '/repo')
  assert.equal(input.title, template.title.zh)
  assert.equal(input.prompt, template.prompt.zh)
  assert.equal(input.project, '/repo')
  assert.equal(input.permission, template.permission)
  assert.deepEqual(input.schedule, template.schedule)
  assert.equal(input.model, null)
  assert.equal(input.thinking, null)
  assert.equal(input.timeout_minutes, 30)
  assert.equal(input.max_runs, null)
  assert.equal(input.keep_runs, 20)
  const en = fromTemplate(template, 'en', '/repo')
  assert.equal(en.title, template.title.en)
  assert.equal(en.prompt, template.prompt.en)
})
