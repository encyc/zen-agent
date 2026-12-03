/** Which project row the settings detail pane shows.
 *
 * The page is a master/detail split: the list stays scannable, and everything
 * that belongs to one project lives in the detail pane. The selection is kept
 * by row *path* (a registered subfolder and its canonical root are two rows
 * that both point at the same project, so root alone would collide). */

import type { ProjectRowData } from './projectRows'

/** The row to show when nothing was picked yet: the open project, else first. */
export function defaultSelection(
  rows: ProjectRowData[],
  activePath: string | null,
): string | null {
  if (rows.length === 0) return null
  if (activePath !== null) {
    const match = rows.find(
      (row) => row.path === activePath || row.root === activePath,
    )
    if (match !== undefined) return match.path
  }
  return rows[0].path
}

/** Keep a picked row while it exists; fall back when it was deleted. */
export function resolveSelection(
  rows: ProjectRowData[],
  selected: string | null,
  activePath: string | null,
): string | null {
  if (selected !== null && rows.some((row) => row.path === selected)) {
    return selected
  }
  return defaultSelection(rows, activePath)
}

/** A back-out pressed on the narrow layout: show the index until a row is
 * picked again. Kept separate from ``selected`` so the wide layout, where both
 * panes fit, keeps its row highlighted while the list is not being browsed. */
export type Browse = { kind: 'index' } | { kind: 'row'; path: string }

export function resolveBrowse(
  rows: ProjectRowData[],
  browse: Browse,
  activePath: string | null,
): { selected: string | null; showIndex: boolean } {
  if (browse.kind === 'index') {
    return { selected: defaultSelection(rows, activePath), showIndex: true }
  }
  return {
    selected: resolveSelection(rows, browse.path, activePath),
    showIndex: false,
  }
}
