/** The conversation pane: a chat / trace tab pair over one session's views.
 *
 * Both layouts render this — the single conversation and each session pane —
 * so the feature exists wherever a conversation does. The tab choice is keyed
 * by session path (see viewMode), which is what keeps one pane's trace from
 * flipping another pane back to chat.
 *
 * The chat view itself is untouched: it renders exactly as before, and only
 * stops being mounted when the trace tab is active. */

import { Suspense, lazy } from 'react'
import { useChatStore } from '../../state/chatStore'
import { useViewModeStore } from '../../state/viewMode'
import { ChatView, type ChatViewProps } from '../chat/ChatView'
import { ViewModeTabs } from './ViewModeTabs'
import css from './SessionView.module.css'

const TraceView = lazy(() =>
  import('./TraceView').then((module) => ({ default: module.TraceView })),
)

/** Everything except the tab pair is the chat view's own contract: this
 * component adds the strip and swaps the body, nothing else. */
export interface SessionViewProps extends ChatViewProps {
  /** Session path the tab state is keyed by. */
  sessionPath: string | null
}


export function SessionView({ sessionPath, ...rest }: SessionViewProps) {
  const mode = useViewModeStore((state) => state.mode(sessionPath))
  const setMode = useViewModeStore((state) => state.setMode)
  // ChatView keys a behaviour off `chat === undefined` (the width handles are
  // for the focused transcript only), so this wrapper passes the prop through
  // untouched instead of resolving it to a default store. The trace view reads
  // the same store the chat view would have.

  return (
    <div className={css.root} data-session-view>
      <ViewModeTabs
        mode={mode}
        onChange={(next) => {
          if (sessionPath !== null) setMode(sessionPath, next)
        }}
      />
      <div className={css.body}>
        {mode === 'trace' ? (
          <Suspense fallback={null}>
            <TraceView store={rest.chat ?? useChatStore} />
          </Suspense>
        ) : (
          <ChatView {...rest} />
        )}
      </div>
    </div>
  )
}
