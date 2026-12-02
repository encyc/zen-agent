/** Deleting a project from either surface: leave it if it is on screen,
 * close its runtimes and trash its sessions on the host, then forget the rail
 * entries that pointed at it. The folder on disk is never touched. */

import type { StateCreator } from 'zustand'
import { translate } from '../i18n/messages.ts'
import type { AppState } from './appTypes.ts'
import { showFrameError } from './frameRouter.ts'
import { defaultProjectCwd } from './lastCwd.ts'
import { useNoticeStore, useProjectStore, useSettingsStore } from './stores.ts'

type ProjectOpsSlice = Pick<AppState, 'deleteProject'>

/** Rail entries that describe the same project: the row's own path, the
 * canonical root, and any registration under it. A sibling whose path merely
 * starts with the root string (`/w/p2` vs `/w/p`) is not one of them. */
export function projectEntriesToForget(
  entries: { path: string }[],
  path: string,
  root: string,
): string[] {
  return entries
    .filter(
      (entry) =>
        entry.path === path || entry.path === root || entry.path.startsWith(`${root}/`),
    )
    .map((entry) => entry.path)
}

/** The project the shell opens before deleting the one on screen: the first
 * rail entry that is not this project (nor a registration under it). */
export function nextProjectTarget(
  entries: { path: string }[],
  path: string,
  root: string,
): string | null {
  return (
    entries.find(
      (entry) =>
        entry.path !== path && entry.path !== root && !entry.path.startsWith(`${root}/`),
    )?.path ?? null
  )
}

function reportBlocked(): void {
  useNoticeStore.getState().show({
    kind: 'error',
    text: translate(useSettingsStore.getState().locale, 'project.deleteBlocked'),
  })
}

export const projectOpsSlice: StateCreator<AppState, [], [], ProjectOpsSlice> = (_set, get) => ({
  async deleteProject(path, root) {
    const current = get().project
    if (current === root) {
      const next =
        nextProjectTarget(useProjectStore.getState().projects, path, root) ??
        (await defaultProjectCwd()) ??
        ''
      if (next === '') {
        reportBlocked()
        return false
      }
      await get().openProject(next, null)
      // A switch the host refused leaves the doomed project on screen;
      // deleting it then would leave the shell pointing at a closed slot.
      if (get().project === current) {
        reportBlocked()
        return false
      }
    }
    const frame = await get().client().send({ type: 'project', op: 'delete', root })
    if (frame.type !== 'result' || frame.ok !== true) {
      showFrameError(frame)
      return false
    }
    const canonical = typeof frame.root === 'string' && frame.root !== '' ? frame.root : root
    const store = useProjectStore.getState()
    for (const entry of projectEntriesToForget(store.projects, path, canonical)) {
      store.removeProject(entry)
    }
    await Promise.all([get().refreshSessions(), get().refreshArchivedSessions()])
    return true
  },
})
