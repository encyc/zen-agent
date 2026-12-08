import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'

function read(relative: string): string {
  return readFileSync(new URL(relative, import.meta.url), 'utf8')
}

function projectVersion(): string {
  const pyproject = read('../../pyproject.toml')
  const match = /^version = "([^"]+)"/m.exec(pyproject.slice(pyproject.indexOf('[project]')))
  assert.ok(match, 'pyproject.toml has no [project] version')
  return match[1]
}

function jsonVersion(relative: string): string {
  return JSON.parse(read(relative)).version as string
}

function cargoTomlVersion(relative: string): string {
  const manifest = read(relative)
  const match = /^version = "([^"]+)"/m.exec(manifest.slice(manifest.indexOf('[package]')))
  assert.ok(match, `${relative} has no [package] version`)
  return match[1]
}

function cargoLockVersion(crateName: string): string {
  const blocks = read('../src-tauri/Cargo.lock').split('\n[[package]]\n')
  const crate = blocks.find((block) => new RegExp(`^name = "${crateName}"$`, 'm').test(block))
  assert.ok(crate, `Cargo.lock has no ${crateName} package`)
  const match = /^version = "([^"]+)"/m.exec(crate)
  assert.ok(match, `${crateName} has no version in Cargo.lock`)
  return match[1]
}

test('desktop manifests share the project version', () => {
  const version = projectVersion()
  assert.equal(jsonVersion('../package.json'), version)
  assert.equal(jsonVersion('../src-tauri/tauri.conf.json'), version)
  assert.equal(cargoTomlVersion('../src-tauri/Cargo.toml'), version)
  assert.equal(cargoLockVersion('zenagent-desktop'), version)
})

test('the reusable core crate shares the project version', () => {
  const version = projectVersion()
  assert.equal(cargoTomlVersion('../src-tauri/crates/zenagent-desktop-core/Cargo.toml'), version)
  assert.equal(cargoLockVersion('zenagent-desktop-core'), version)
})
