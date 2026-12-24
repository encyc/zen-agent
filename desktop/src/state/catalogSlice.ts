/** Catalog and lists: models, commands, secrets, skills, MCP servers and the
 * session sidebar's refresh lane.
 *
 * Extracted from `appStore.ts` (that file may only shrink under the
 * architecture budget). Every action here is request-then-store: the wire
 * shape never leaves this file. */

import type { StateCreator } from 'zustand'
import type {
  BuiltinMcpRow,
  ErrorFrame,
  LimitsResult,
  McpServerRow,
  ProviderItem,
  ProviderPreset,
  ProvidersFetchModelsResult,
  SecretProviderRow,
  SessionSummary,
  SkillRow,
} from '../rpc/types.ts'
import type { AppState } from './appTypes.ts'
import { reportRefreshFailure } from './refresh.ts'
import {
  useArchivedStore,
  useCatalogStore,
  useMcpStore,
  useSecretsStore,
  useSessionStore,
  useSkillsStore,
} from './stores.ts'
import { useProvidersStore } from './providersStore.ts'

type CatalogSlice = Pick<
  AppState,
  | 'refreshSessions'
  | 'refreshArchivedSessions'
  | 'refreshCatalog'
  | 'refreshSecrets'
  | 'saveSecret'
  | 'clearSecret'
  | 'testSecret'
  | 'refreshProviders'
  | 'saveProvider'
  | 'refreshRouter'
  | 'saveRouter'
  | 'deleteProvider'
  | 'resetProvider'
  | 'fetchProviderModels'
  | 'refreshSkills'
  | 'fetchLimits'
  | 'setLimit'
  | 'resetLimit'
  | 'readSkill'
  | 'rescanSkills'
  | 'toggleSkill'
  | 'refreshMcp'
  | 'setBuiltinMcp'
  | 'addMcpServer'
  | 'removeMcpServer'
  | 'setMcpEnabled'
  | 'moveMcpServer'
  | 'testMcpServer'
  | 'relocateProject'
>

export const catalogSlice: StateCreator<AppState, [], [], CatalogSlice> = (_set, get) => ({
  refreshSessions(options) {
    // pi lists every project at once; the sidebar sections do the grouping.
    return get()
      .client()
      .send({ type: 'session', op: 'list', scope: 'all' })
      .then((frame) => {
        if (frame.type === 'result' && frame.ok) {
          const sessions = (frame.sessions ?? []) as { path: string; current: boolean }[]
          useSessionStore.getState().setSessions(sessions as never)
          // The view is the client's own: a periodic listing must not yank it
          // back to the slot's current session. Follow the server only when
          // the caller asks (a session-changing action) or the viewed session
          // has left the listing — but not for a held, file-less fresh
          // session, which the listing cannot name yet.
          const current = sessions.find((session) => session.current)
          const store = useSessionStore.getState()
          const viewed = store.currentPath
          if (
            options?.adopt === true ||
            (viewed !== null && !sessions.some((session) => session.path === viewed) && !store.resident)
          ) {
            useSessionStore.getState().setCurrent(current?.path ?? null)
          }
        }
      })
      .catch((error) => reportRefreshFailure('sessions', error))
  },

  refreshArchivedSessions() {
    // The settings view's data: the same listing, filtered to archived only.
    return get()
      .client()
      .send({ type: 'session', op: 'list', scope: 'all', archived: 'only' })
      .then((frame) => {
        if (frame.type === 'result' && frame.ok) {
          useArchivedStore
            .getState()
            .setArchived((frame.sessions ?? []) as SessionSummary[])
        }
      })
      .catch((error) => reportRefreshFailure('sessions', error))
  },

  refreshCatalog() {
    const rpc = get().client()
    void rpc
      .send({ type: 'models' })
      .then((frame) => {
        if (frame.type === 'result' && frame.ok) {
          useCatalogStore.getState().setModels((frame.models ?? []) as never)
        }
      })
      .catch((error) => reportRefreshFailure('models', error))
    void rpc
      .send({ type: 'commands' })
      .then((frame) => {
        if (frame.type === 'result' && frame.ok) {
          useCatalogStore.getState().setCommands((frame.commands ?? []) as never)
        }
      })
      .catch((error) => reportRefreshFailure('commands', error))
    return Promise.resolve()
  },

  refreshSecrets() {
    return get()
      .client()
      .send({ type: 'secrets', op: 'list' })
      .then((frame) => {
        if (frame.type === 'result' && frame.ok) {
          useSecretsStore
            .getState()
            .setProviders(
              (frame.model_providers ?? []) as SecretProviderRow[],
              (frame.search_providers ?? []) as SecretProviderRow[],
            )
        }
      })
      .catch((error) => reportRefreshFailure('secrets', error))
  },

  async saveSecret(name, value) {
    const frame = await get()
      .client()
      .send({ type: 'secrets', op: 'set', name, value })
    if (frame.type === 'result' && frame.ok) {
      await get().refreshSecrets()
      void get().refreshCatalog()
    }
    return frame
  },

  async clearSecret(name) {
    const frame = await get()
      .client()
      .send({ type: 'secrets', op: 'clear', name })
    if (frame.type === 'result' && frame.ok) {
      await get().refreshSecrets()
      void get().refreshCatalog()
    }
    return frame
  },

  testSecret(scope, target) {
    return get().client().send({ type: 'secrets', op: 'test', scope, target })
  },

  refreshProviders() {
    return get()
      .client()
      .send({ type: 'providers', op: 'list' })
      .then((frame) => {
        if (frame.type === 'result' && frame.ok) {
          useProvidersStore
            .getState()
            .setProviders(
              (frame.configured ?? []) as ProviderItem[],
              (frame.available_builtins ?? []) as ProviderPreset[],
            )
        }
      })
      .catch((error) => reportRefreshFailure('providers', error))
  },

  async saveProvider(input) {
    const frame = await get()
      .client()
      .send({ type: 'providers', op: 'save', ...input })
    if (frame.type === 'result' && frame.ok) {
      useProvidersStore
        .getState()
        .setProviders(
          (frame.configured ?? []) as ProviderItem[],
          (frame.available_builtins ?? []) as ProviderPreset[],
        )
      void get().refreshCatalog()
      void get().refreshStatus()
    }
    return frame
  },

  async deleteProvider(providerId) {
    const frame = await get()
      .client()
      .send({ type: 'providers', op: 'delete', provider_id: providerId })
    if (frame.type === 'result' && frame.ok) {
      useProvidersStore
        .getState()
        .setProviders(
          (frame.configured ?? []) as ProviderItem[],
          (frame.available_builtins ?? []) as ProviderPreset[],
        )
      void get().refreshCatalog()
      void get().refreshStatus()
    }
    return frame
  },

  async resetProvider(providerId, clearKey = false) {
    const frame = await get()
      .client()
      .send({ type: 'providers', op: 'reset', provider_id: providerId, clear_key: clearKey })
    if (frame.type === 'result' && frame.ok) {
      useProvidersStore
        .getState()
        .setProviders(
          (frame.configured ?? []) as ProviderItem[],
          (frame.available_builtins ?? []) as ProviderPreset[],
        )
      void get().refreshCatalog()
      void get().refreshStatus()
    }
    return frame
  },

  refreshRouter() {
    return get()
      .client()
      .send({ type: 'providers', op: 'router_get' })
      .then((frame) => {
        if (frame.type === 'result' && frame.ok) {
          const router = frame.router as {
            enabled?: boolean
            fast?: string
            balanced?: string
            strong?: string
          } | undefined
          if (router) {
            useProvidersStore.getState().setRouter({
              enabled: router.enabled === true,
              fast: router.fast ?? '',
              balanced: router.balanced ?? '',
              strong: router.strong ?? '',
            })
          }
        }
      })
      .catch((error) => reportRefreshFailure('router', error))
  },

  async saveRouter(input) {
    const frame = await get()
      .client()
      .send({ type: 'providers', op: 'router_save', ...input })
    if (frame.type === 'result' && frame.ok) {
      const router = frame.router as {
        enabled?: boolean
        fast?: string
        balanced?: string
        strong?: string
      } | undefined
      if (router) {
        useProvidersStore.getState().setRouter({
          enabled: router.enabled === true,
          fast: router.fast ?? '',
          balanced: router.balanced ?? '',
          strong: router.strong ?? '',
        })
      }
      void get().refreshCatalog()
      void get().refreshStatus()
    }
    return frame
  },

  fetchProviderModels(input) {
    return get()
      .client()
      .send({ type: 'providers', op: 'fetch_models', ...input }) as Promise<
      ProvidersFetchModelsResult | Record<string, unknown>
    >
  },

  refreshSkills() {
    return get()
      .client()
      .send({ type: 'skills', op: 'list' })
      .then((frame) => {
        if (frame.type === 'result' && frame.ok) {
          useSkillsStore.getState().setSkills((frame.skills ?? []) as SkillRow[])
        }
      })
      .catch((error) => reportRefreshFailure('skills', error))
  },

  fetchLimits() {
    return get().client().send<LimitsResult | ErrorFrame>({ type: 'limits', op: 'get' })
  },

  setLimit(key, value) {
    return get()
      .client()
      .send<LimitsResult | ErrorFrame>({ type: 'limits', op: 'set', key, value })
  },

  resetLimit(key) {
    return get().client().send<LimitsResult | ErrorFrame>({ type: 'limits', op: 'reset', key })
  },

  readSkill(name) {
    return get().client().send({ type: 'skills', op: 'read', name })
  },

  async rescanSkills() {
    const frame = await get().client().send({ type: 'skills', op: 'rescan' })
    if (frame.type === 'result' && frame.ok) {
      useSkillsStore.getState().setSkills((frame.skills ?? []) as SkillRow[])
    }
    return frame
  },

  async toggleSkill(name, enabled) {
    const frame = await get()
      .client()
      .send({ type: 'skills', op: 'toggle', name, enabled })
    if (frame.type === 'result' && frame.ok) await get().refreshSkills()
    return frame
  },

  refreshMcp() {
    return get()
      .client()
      .send({ type: 'mcp', op: 'list' })
      .then((frame) => {
        if (frame.type === 'result' && frame.ok) {
          useMcpStore
            .getState()
            .setServers(
              (frame.servers ?? []) as McpServerRow[],
              (frame.builtin ?? []) as BuiltinMcpRow[],
              typeof frame.problem === 'string' ? frame.problem : null,
            )
        }
      })
      .catch((error) => reportRefreshFailure('mcp', error))
  },

  async addMcpServer(input) {
    const frame = await get()
      .client()
      .send({ type: 'mcp', op: 'add', ...input })
    if (frame.type === 'result' && frame.ok) await get().refreshMcp()
    return frame
  },

  async removeMcpServer(name, layer) {
    const frame = await get()
      .client()
      .send({ type: 'mcp', op: 'remove', name, layer })
    if (frame.type === 'result' && frame.ok) await get().refreshMcp()
    return frame
  },

  async setMcpEnabled(name, enabled) {
    const frame = await get()
      .client()
      .send({ type: 'mcp', op: 'toggle', name, enabled })
    if (frame.type === 'result' && frame.ok) await get().refreshMcp()
    return frame
  },

  async moveMcpServer(name, layer) {
    const frame = await get()
      .client()
      .send({ type: 'mcp', op: 'scope', name, layer })
    if (frame.type === 'result' && frame.ok) await get().refreshMcp()
    return frame
  },

  testMcpServer(name) {
    return get().client().send({ type: 'mcp', op: 'test', name })
  },

  async setBuiltinMcp(id, enabled) {
    const frame = await get()
      .client()
      .send({ type: 'mcp', op: 'builtin', name: id, enabled })
    if (frame.type === 'result' && frame.ok) {
      useMcpStore
        .getState()
        .setServers(
          (frame.servers ?? []) as McpServerRow[],
          (frame.builtin ?? []) as BuiltinMcpRow[],
          typeof frame.problem === 'string' ? frame.problem : null,
        )
    }
    return frame
  },

  async relocateProject(from, to) {
    const frame = await get()
      .client()
      .send({ type: 'project', op: 'relocate', from, to })
    if (frame.type === 'result' && frame.ok) {
      // The archive sidecar moves with the state dir: the settings page's
      // archived rows would keep pointing at the old root until refreshed.
      await Promise.all([
        get().refreshSessions(),
        get().refreshArchivedSessions(),
      ])
    }
    return frame
  },
})
