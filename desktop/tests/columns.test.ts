import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  CENTER_MIN,
  CHAT_BAND_MAX,
  CHAT_GUTTER,
  RAIL_WIDTH,
  RIGHTBAR_DEFAULT,
  RIGHTBAR_MIN,
  SIDEBAR_DEFAULT,
  SIDEBAR_MAX,
  SIDEBAR_MIN,
  chatBand,
  computeColumns,
  computeFullscreenColumns,
  sidebarMax,
} from '../src/ui/columns.ts'

test('panel defaults, clamps and the viewport cap leave room for the rail', () => {
  assert.equal(RAIL_WIDTH, 48)
  assert.equal(SIDEBAR_DEFAULT, 280)
  assert.equal(SIDEBAR_MIN, 240)
  assert.equal(SIDEBAR_MAX, 520)
  assert.equal(sidebarMax(1280), 520)
  // 700 - 48 (rail) - 320 = 332
  assert.equal(sidebarMax(700), 332)
  assert.equal(sidebarMax(500), 240)
  const open = computeColumns(1280, 280, 0)
  assert.deepEqual(open, { sidebar: 328, panel: 280, center: 952, rightbar: 0 })
  assert.equal(computeColumns(1280, 100, 0).panel, 240)
  assert.equal(computeColumns(1280, 900, 0).panel, 520)
  assert.equal(computeColumns(700, 900, 0).panel, 332)
  assert.equal(computeColumns(500, 900, 0).panel, 240)
})

test('a folded panel leaves the rail: the track keeps its 48px, not zero', () => {
  const folded = computeColumns(1280, 0, 0)
  assert.deepEqual(folded, { sidebar: RAIL_WIDTH, panel: 0, center: 1232, rightbar: 0 })
  // A frame without a rail (a detached session window) closes the track
  // entirely: there is nothing to fold down to.
  const bare = computeColumns(1280, 0, 0, false)
  assert.deepEqual(bare, { sidebar: 0, panel: 0, center: 1280, rightbar: 0 })
  // Without the rail the same panel is 48 narrower.
  assert.equal(computeColumns(1280, 280, 0, false).sidebar, 280)

  const cols = computeColumns(1280, 280, 380)
  assert.equal(cols.sidebar, 328)
  assert.equal(cols.rightbar, 380)
  assert.equal(cols.center, 572)
})

test('work-panel floors: 450 center, 244 panel, 360 default', () => {
  assert.equal(CENTER_MIN, 450)
  assert.equal(RIGHTBAR_MIN, 244)
  assert.equal(RIGHTBAR_DEFAULT, 360)
  const cols = computeColumns(1280, 280, RIGHTBAR_DEFAULT)
  assert.equal(cols.rightbar, 360)
  assert.equal(cols.center, 592)
  // 900 - 328 - 450 = 122, below the 244 floor: the track drops entirely.
  assert.equal(computeColumns(900, 280, 360).rightbar, 0)
})

test('the conversation band is the host width less its two gutters, capped at 1000', () => {
  assert.equal(CHAT_GUTTER, 24)
  assert.equal(CHAT_BAND_MAX, 1000)
  // A 900px center column leaves an 852px band — no 760px plateau: widening
  // the window must widen the transcript, the composer and the ask card.
  assert.equal(chatBand(900), 852)
  // The band follows the host down too; a host narrower than the gutters
  // collapses to zero rather than a negative width.
  assert.equal(chatBand(700), 652)
  assert.equal(chatBand(20), 0)
  // At the ceiling the band stops: 1048 - 48 = 1000, and a wider host keeps
  // it there rather than stretching prose line length without bound.
  assert.equal(chatBand(1048), 1000)
  assert.equal(chatBand(1764), 1000)
})

test('fullscreen gives the work rail everything and drops the destination rail', () => {
  const cols = computeFullscreenColumns(1440)
  assert.deepEqual(cols, { sidebar: 0, panel: 0, center: 0, rightbar: 1440 })
  // Small viewport: the work rail still owns everything; no sidebar reserve.
  const small = computeFullscreenColumns(600)
  assert.deepEqual(small, { sidebar: 0, panel: 0, center: 0, rightbar: 600 })
})
