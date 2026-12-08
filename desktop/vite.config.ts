import { readFileSync } from 'node:fs'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// pyproject.toml is the project's single version source; the desktop manifests
// are synced to it by scripts/sync-desktop-version.py.
function projectVersion(): string {
  const pyproject = readFileSync(new URL('../pyproject.toml', import.meta.url), 'utf8')
  const start = pyproject.indexOf('[project]')
  const match = start === -1 ? null : /^version = "([^"]+)"/m.exec(pyproject.slice(start))
  if (match === null) throw new Error('no version in [project] of pyproject.toml')
  return match[1]
}

// Without an updater public key in the Tauri config the shell cannot verify a
// release, so the update UI stays dark: no check, no banner, no dead button.
function updaterEnabled(): boolean {
  const conf = readFileSync(new URL('./src-tauri/tauri.conf.json', import.meta.url), 'utf8')
  const updater = JSON.parse(conf).plugins?.updater
  return typeof updater?.pubkey === 'string' && updater.pubkey.trim() !== ''
}

// The Tauri shell serves the built assets; the dev server is only used with
// `tauri dev`, which reads devUrl below (src-tauri/tauri.conf.json).
export default defineConfig({
  plugins: [react()],
  define: {
    __APP_VERSION__: JSON.stringify(projectVersion()),
    __UPDATE_ENABLED__: JSON.stringify(updaterEnabled()),
    __APP_NAME__: JSON.stringify('ZenAgent'),
  },
  clearScreen: false,
  server: {
    port: 5173,
    strictPort: true,
    // Cargo rewrites src-tauri/target on every build; watching it restarts the
    // dev server mid-`tauri dev` for no frontend change.
    watch: { ignored: ['**/src-tauri/**'] },
  },
  build: {
    target: 'es2022',
    outDir: 'dist',
    emptyOutDir: true,
    // React and its scheduler never change between releases of app code, so
    // they get their own chunk: a rebundle of the shell no longer re-parses
    // them, and the app chunk stops carrying them past the 500 kB warning.
    // Shiki is deliberately absent — its grammars are already split per
    // language by the dynamic imports in highlight.ts, and folding them into
    // one vendor chunk would undo that.
    // The only chunk over Vite's 500 kB default is a Shiki grammar (cpp ~797
    // kB), fetched the first time such a file is opened. The boot path is now
    // index 377 kB + vendor-react 143 kB, so the warning would only fire on the
    // lazy grammar and teach everyone to ignore it.
    chunkSizeWarningLimit: 900,
    rollupOptions: {
      output: {
        manualChunks(id: string): string | undefined {
          if (!id.includes('node_modules')) return undefined
          if (id.includes('/react/') || id.includes('/react-dom/') || id.includes('/scheduler/')) {
            return 'vendor-react'
          }
          return undefined
        },
      },
    },
  },
})
