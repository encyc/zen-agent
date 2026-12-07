/** Clipboard image extraction and data-URL attachment store behavior. */

import test from 'node:test'
import assert from 'node:assert/strict'
import { attachmentDisplayName, extractClipboardImages } from '../src/ui/composer/pasteImages.ts'
import { useComposerStore } from '../src/state/stores.ts'

test('extractClipboardImages picks only image file items', () => {
  const png = { name: 'clip.png', type: 'image/png', size: 32 } as unknown as File
  const files = extractClipboardImages({
    items: [
      { kind: 'string', type: 'text/plain', getAsFile: () => null },
      { kind: 'file', type: 'image/png', getAsFile: () => png },
      { kind: 'file', type: 'application/pdf', getAsFile: () => null },
    ],
  })
  assert.deepEqual(files, [png])
})

test('extractClipboardImages falls back to clipboard.files when items is empty', () => {
  const jpg = { name: 'photo.jpg', type: '', size: 64 } as unknown as File
  const txt = { name: 'notes.txt', type: 'text/plain', size: 16 } as unknown as File
  const files = extractClipboardImages({ items: [], files: [txt, jpg] })
  assert.deepEqual(files, [jpg])
})

test('attachmentDisplayName formats data URLs and file paths', () => {
  assert.equal(attachmentDisplayName('data:image/jpeg;base64,abc', 3), 'image-3.jpg')
  assert.equal(attachmentDisplayName('data:image/png;base64,abc', 1), 'image-1.png')
  assert.equal(attachmentDisplayName('/tmp/demo/shot.webp', 2), 'shot.webp')
})

test('useComposerStore sets previewUrl immediately for pasted data URLs', () => {
  useComposerStore.getState().clearImages()
  const dataUrl = 'data:image/png;base64,iVBORw0KGgo='
  useComposerStore.getState().addImages([dataUrl, '/tmp/a.png'])
  const items = useComposerStore.getState().images
  assert.equal(items.length, 2)
  assert.equal(items[0].previewUrl, dataUrl)
  assert.match(items[0].name, /^image-\d+\.png$/)
  assert.equal(items[1].previewUrl, undefined)
  assert.equal(items[1].name, 'a.png')
  useComposerStore.getState().clearImages()
})
