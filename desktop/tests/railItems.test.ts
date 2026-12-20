import assert from 'node:assert/strict'
import { test } from 'node:test'
import { railItems } from '../src/ui/railItems.ts'

test('the rail names sessions first, then the work surfaces', () => {
  assert.deepEqual(
    railItems(undefined).map((item) => item.id),
    ['chat', 'automations', 'bot'],
  )
  // Sessions is the one destination no flag removes.
  assert.deepEqual(
    railItems({ automationsNav: false }).map((item) => item.id),
    ['chat', 'bot'],
  )
})

test('plugins sits on the rail only where a shell pins it', () => {
  assert.equal(railItems({ pluginsNav: true }).some((item) => item.id === 'plugins'), false)
  assert.equal(railItems({ pluginsRail: true }).at(-1)?.id, 'plugins')
  // Turning the built-in Plugins surface off wins over the pin.
  assert.equal(
    railItems({ pluginsRail: true, pluginsNav: false }).some((item) => item.id === 'plugins'),
    false,
  )
})

test('every destination carries its own label', () => {
  const labels = railItems({ pluginsRail: true }).map((item) => item.label)
  assert.deepEqual(labels, [
    'sidebar.sessions',
    'panel.automations.title',
    'panel.bot.title',
    'panel.overview.plugins',
  ])
})
