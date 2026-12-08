import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  type ReactNode,
} from 'react'
import type { ExtEventNotification, ExtTarget } from '../rpc/client.ts'
import { useAppStore } from '../state/appStore'
import { useSessionStore } from '../state/stores'
import { DEFAULT_SHELL_CONFIG } from './defaults.ts'
import { setSpawnConfig } from './spawn.ts'
import type { ShellRpcContextValue, ZenShellConfig, ZenShellSlots } from './types.ts'

const ShellConfigContext = createContext<ZenShellConfig>(DEFAULT_SHELL_CONFIG)

export function ShellProvider({
  config,
  children,
}: {
  config?: ZenShellConfig
  children: ReactNode
}) {
  const value = useMemo<ZenShellConfig>(() => {
    const resolved = config ?? DEFAULT_SHELL_CONFIG
    // Written during render, not in an effect: child effects run before the
    // parent's, so `App`'s automatic `connect` (a child) would read the spawn
    // config before a ShellProvider effect ever installed it.
    setSpawnConfig(resolved.spawn)
    return resolved
  }, [config])
  return <ShellConfigContext.Provider value={value}>{children}</ShellConfigContext.Provider>
}

export function useShellConfig(): ZenShellConfig {
  return useContext(ShellConfigContext)
}

export function useShellSlots(): ZenShellSlots {
  return useContext(ShellConfigContext).slots ?? {}
}

export function useShellRpc(): ShellRpcContextValue {
  const connection = useAppStore((state) => state.connection)
  const projectRoot = useAppStore((state) => state.project)
  const getClient = useAppStore((state) => state.client)
  const sessionPath = useSessionStore((state) => state.currentPath)

  const ext = useCallback(
    <T = Record<string, unknown>>(
      ns: string,
      op: string,
      params?: Record<string, unknown>,
      target?: ExtTarget,
    ) => getClient().ext<T>(ns, op, params, target),
    [getClient],
  )

  const onExtEvent = useCallback(
    (ns: string, op: string | null, handler: (event: ExtEventNotification) => void) =>
      getClient().onExtEvent(ns, op, handler),
    [getClient],
  )

  return useMemo(
    () => ({
      connection,
      projectRoot,
      sessionPath,
      ext,
      onExtEvent,
    }),
    [connection, projectRoot, sessionPath, ext, onExtEvent],
  )
}

export function useExtEvent(
  ns: string,
  op: string | null,
  handler: (event: ExtEventNotification) => void,
): void {
  const { onExtEvent } = useShellRpc()
  const handlerRef = useRef(handler)
  useEffect(() => {
    handlerRef.current = handler
  }, [handler])
  useEffect(
    () => onExtEvent(ns, op, (event) => handlerRef.current(event)),
    [onExtEvent, ns, op],
  )
}
