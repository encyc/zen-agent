import assert from 'node:assert/strict'
import { test } from 'node:test'

import { chipModel } from '../src/state/modelChip.ts'

test('a live status answer wins, even an empty one', () => {
  // The desktop child boots with --no-default-model: model:'' means "nothing
  // selected yet". Falling back to the saved ref would name a model that is
  // not live, so the chip must show its placeholder instead.
  assert.equal(chipModel({ model: '' }, 'deepseek/deepseek-flash'), '')
  assert.equal(chipModel({ model: 'deepseek-flash' }, 'opencode-go/glm-5.3'), 'deepseek-flash')
})

test('without a live status, the saved ref supplies the label', () => {
  // Pre-bind state: no resident slot, so the person's saved choice is shown
  // (InputBar extracts the label with prefModelLabel before calling).
  assert.equal(chipModel(null, 'glm-5.3'), 'glm-5.3')
  assert.equal(chipModel(null, null), '')
})

test('an empty label is the placeholder signal', () => {
  // ModelChip renders t('menu.model') ("选择模型") when this returns ''.
  assert.equal(chipModel({ model: '  ' }, null), '')
})
