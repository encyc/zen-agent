import assert from 'node:assert/strict'
import { test } from 'node:test'
import { APP_NAME } from '../src/brand.ts'
import { translate } from '../src/i18n/messages.ts'

test('APP_NAME falls back to ZenAgent without a Vite define', () => {
  assert.equal(APP_NAME, 'ZenAgent')
})

test('the {app} placeholder is substituted without params', () => {
  assert.equal(translate('zh', 'composer.placeholder'), '给 ZenAgent 一个任务…（/ 唤出命令）')
  assert.ok(!translate('en', 'rpc.error.sessionLeaseBusy').includes('{app}'))
})

test('{app} and {version} coexist', () => {
  assert.equal(translate('en', 'update.available', { version: '9.9.9' }), 'ZenAgent 9.9.9 is available')
  assert.equal(translate('zh', 'update.manual', { version: '9.9.9' }), 'ZenAgent 9.9.9 可用（请下载安装包）')
})
