import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import {
  base64ToBlob,
  classifyKeyDown,
  extractModifiers,
  fitViewportRect,
  hostnameOrTitle,
  mapPointerToViewport,
} from '../src/ui/rightbar/browserInput.ts'

describe('browserInput coordinate mapping', () => {
  it('centers aspect-fit viewport inside wider and taller containers', () => {
    const wide = fitViewportRect(1600, 800, { width: 1280, height: 800 })
    assert.deepEqual(wide, { offsetX: 160, offsetY: 0, drawWidth: 1280, drawHeight: 800 })

    const tall = fitViewportRect(640, 800, { width: 1280, height: 800 })
    assert.deepEqual(tall, { offsetX: 0, offsetY: 200, drawWidth: 640, drawHeight: 400 })
  })

  it('maps pointer inside draw box to viewport CSS pixels and rejects letterbox margins', () => {
    const rect = { left: 100, top: 50, width: 640, height: 800 }
    const vp = { width: 1280, height: 800 }
    // Top letterbox margin (y < 50 + 200)
    assert.equal(mapPointerToViewport(200, 100, rect, vp), null)
    // Center of draw box -> (640, 400)
    assert.deepEqual(mapPointerToViewport(100 + 320, 50 + 400, rect, vp), { x: 640, y: 400 })
    // Top-left of draw box -> (0, 0)
    assert.deepEqual(mapPointerToViewport(100, 250, rect, vp), { x: 0, y: 0 })
  })
})

describe('browserInput key classification', () => {
  it('classifies Escape, paste, IME composing, control keys, and printable keys', () => {
    assert.equal(classifyKeyDown({ key: 'Escape' }), 'escape')
    assert.equal(classifyKeyDown({ key: 'v', metaKey: true }), 'paste')
    assert.equal(classifyKeyDown({ key: 'V', ctrlKey: true }), 'paste')
    assert.equal(classifyKeyDown({ key: 'a', isComposing: true }), 'ignore')
    assert.equal(classifyKeyDown({ key: 'Process', keyCode: 229 }), 'ignore')
    assert.equal(classifyKeyDown({ key: 'a' }), 'ignore')
    assert.equal(classifyKeyDown({ key: 'a', metaKey: true }), 'control')
    assert.equal(classifyKeyDown({ key: 'Enter' }), 'control')
    assert.equal(classifyKeyDown({ key: 'Backspace' }), 'control')
    assert.equal(classifyKeyDown({ key: 'ArrowLeft', shiftKey: true }), 'control')
    assert.equal(classifyKeyDown({ key: 'Meta', metaKey: true }), 'ignore')
  })

  it('extracts modifiers and formats address / decodes base64 blob', async () => {
    assert.deepEqual(extractModifiers({ key: 'a', metaKey: true, shiftKey: true }), {
      alt: false,
      ctrl: false,
      meta: true,
      shift: true,
    })
    assert.equal(hostnameOrTitle('https://example.com/login', 'Login'), 'example.com')
    assert.equal(hostnameOrTitle(null, 'My Title'), 'My Title')
    const blob = base64ToBlob(Buffer.from('hello').toString('base64'), 'image/jpeg')
    assert.equal(blob.type, 'image/jpeg')
    assert.equal(await blob.text(), 'hello')
  })
})
