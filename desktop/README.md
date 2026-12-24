# ZenAgent Desktop (Tauri)

The zen-agent desktop frontend: a Tauri shell that drives `zen rpc` over
JSONL and mirrors the **dsh (DeepSeek Harness) desktop interaction
architecture** — three-column frame, event-sourced chat rendering, a
stateful composer, approval takeover, and the same design-token system.

```
desktop/
├── src/            React + TypeScript frontend (Vite, CSS modules)
│   ├── styles/     design tokens ported from dsh's ui-theme (1:1 names)
│   ├── rpc/        wire types + the id-correlated JSONL client
│   ├── state/      zustand stores: chat assembly, status, sessions, composer…
│   ├── i18n/       zh/en chrome strings
│   └── ui/
│       ├── AppFrame.tsx          left track + center + right, drag handles (dsh AppFrame)
│       ├── columns.ts            column solve (RAIL_WIDTH/CENTER_MIN/SIDEBAR_*/RIGHTBAR_*)
│       ├── Rail.tsx              destination rail: sessions · Automations · Bot; bell, theme, settings
│       ├── Sidebar.tsx           the panel beside it: the open destination's list + status
│       ├── PanelParts.tsx        the head and filter every destination's panel is built from
│       ├── SidebarCoding.tsx     sessions: pinned, projects on guide lines
│       ├── SidebarAutomations.tsx  tasks by urgency; the row picks the profile beside it
│       ├── SidebarBots.tsx       approvals, the room, the team; picks what the Bot page shows
│       ├── chat/                 ChatView, user bubble, assistant markdown,
│       │                         thinking row, tool card, notices, usage rows
│       ├── composer/             InputBar capsule, slash menu, docks, menus
│       ├── approval/             ApprovalPanel composer takeover
│       └── rightbar/             session inspector (usage/context/jobs/subagents)
└── src-tauri/      Rust shell: spawns `zen rpc`, bridges JSONL ↔ webview
    └── src/rpc.rs  process lifecycle, pending-request correlation, events
```

## Install

Download the file for your platform from the
[releases page](https://github.com/encyc/zen-agent/releases):

| Platform | File |
|---|---|
| macOS (Apple silicon) | `ZenAgent_<version>_aarch64.dmg` |
| macOS (Intel) | `ZenAgent_<version>_x64.dmg` |
| Windows (x64 / arm64) | `ZenAgent_<version>_<arch>-setup.exe` |
| Linux (x64 / arm64) | `.AppImage` (portable) or `.deb` |

Every installer carries its own `zen` runtime, so nothing else has to be
installed — the app you download is the whole agent. That also means the
runtime cannot be upgraded on its own: the shell and its sidecar always change
version together.

The builds are **ad-hoc signed but not notarized** — there is no paid Apple
Developer ID behind them. The app's own signature is intact (`codesign --verify
--deep --strict` passes), so macOS accepts the bundle as unmodified; what it
cannot do is attest where it came from.

- **macOS** shows *"Apple could not verify "ZenAgent.app" is free of malware"*
  on the first launch. Any one of these gets past it:
  1. **System Settings → Privacy & Security**, scroll to *Security*, and click
     **Open Anyway** next to ZenAgent (macOS 15 and later moved it here).
  2. Right-click the app → *Open* → *Open* (works on older releases of macOS).
  3. `xattr -dr com.apple.quarantine /Applications/ZenAgent.app`, then open it.
- **Windows**: SmartScreen shows "Windows protected your PC" → *More info* →
  *Run anyway*.

Updates are checked in the background after launch (cached for an hour, silent
on failure) and can be turned off in Settings → Conversation. When a new
version exists, the rail's notification bell offers *Update and restart*; the
button stays hidden while a turn is running or an approval is waiting, because
installing restarts the app. The `.deb` cannot self-update — download the new
package.

Only builds published with an update signature can self-update; a release whose
notes say "no update signature" must be downloaded manually.

## Architecture mapping (dsh → this app)

| dsh concept | Here |
|---|---|
| Electron shell + desktop-host | `src-tauri` Rust shell |
| Host spawn (`DesktopHostProcess`) | one `rpc_start` command spawning `zen rpc --cwd <dir>`; project switches go through the host's resident slots instead of respawning |
| `JsonRpcLineTransport` (JSONL, id-correlated) | `rpc_send` + pending map keyed by request id |
| `session.follow` snapshot + journal frames | `transcript` RPC snapshot + streamed agent events |
| `session.control` projections | `status` polling (2s) — zen rpc has no push channel |
| Cordis slot plugins | direct React components (no plugin runtime needed) |
| keyed node stores + selector subscriptions | zustand chat store mirroring `TranscriptBuilder` |
| `body[data-ds-dark-theme]` tokens | same attribute + same token names in `tokens.css` |
| ApprovalPanel composer takeover | same pattern, decision = `allow`/`always`/`deny` |
| Composer input machine (steer/follow-up/queue) | Enter steers while running, Ctrl/Cmd+Enter continues the same turn, Esc interrupts |
| One sidebar column | A destination rail (sessions, Automations, Bot; bell, theme cycle and settings at its foot) with a panel beside it that shows the open destination's list — sessions, tasks by urgency, or the Bot roster. ⌘B folds the panel and leaves the rail; ⌘N starts a session |
| OS notification surface | `tauri-plugin-notification` registered in `src-tauri/src/lib.rs` with the `notification:default` capability; the run-finished notice is scheduled only while the window is in the background |

## RPC surface used

Requests: `prompt`, `cancel`, `steer`, `follow_up`, `status`, `transcript`, `models`,
`commands`, `model`, `mode`, `approval`, `session` (op: `list`/`new`/`fork`/
`resume`/`delete`/`compact`/`undo`), `command` (48 built-ins), `shutdown`.

`models` / `commands` / `transcript` are additive methods added to
`zenagent/cli/rpc.py` for this frontend (the TUI reads them in-process).

`project` (op: `open`/`switch`/`close`/`relocate`) drives the resident host
added in the Phase B backend work: one child keeps up to four project slots,
every frame is tagged with its project, and switching projects sends
`{type: 'project', op: 'switch', root}` instead of restarting the process.
The shell retains up to three transcript panes so switching back paints the
previous conversation before the fresh snapshot lands.

## Develop

```bash
cd desktop
pnpm install
pnpm tauri dev      # full app: vite dev server + Rust shell + zen rpc child
pnpm build          # type-check + production frontend bundle
pnpm dev:browser    # vite only: real UI in a browser, scripted bridge, no shell
cd src-tauri && cargo check
```

The child binary is resolved as: `$ZEN_DESKTOP_BIN` → explicit `bin` option →
**the `zen` sitting next to this executable** (the bundled sidecar) → (debug
builds) the checkout's `.venv/bin/zen` → `~/.local/bin`, `/opt/homebrew/bin`,
`/usr/local/bin` → `$PATH`. A plain `pnpm tauri dev` therefore runs the
working-tree CLI, which carries the `transcript` / `models` / `commands` RPC
methods this frontend needs; set `ZEN_DESKTOP_BIN` to override it.

`cargo check` and `pnpm tauri dev` never need the sidecar: the
`bundle.externalBin` entry lives in `src-tauri/tauri.release.conf.json`, which
only the release workflow passes. Building a real installer locally means
building the runtime first:

```bash
uv run python scripts/build-sidecar.py          # -> src-tauri/binaries/zen-<triple>
cd desktop
pnpm tauri build --config src-tauri/tauri.release.conf.json
```

The default child flags are `--mode ask --no-mcp` (compatible with released
zen binaries); the mode chip switches plan/ask/auto at runtime. GUI apps
inherit launchd's minimal environment, so the shell spawns `zen rpc` with the
user's **login-shell environment** merged in (same approach as the dsh
desktop shell).

The screenshots both READMEs embed are fixtures, not a live runtime: each scene
is a `BridgeState` (the same sessions, diffs and automations the e2e suite
drives) shot at 2× through the browser build.

```bash
pnpm dev --host 127.0.0.1 --port 5173   # in one shell
node scripts/screenshots.mjs            # -> ../assets/screenshots/*.png
node scripts/screenshots.mjs --only review
```

## Design language: Lumen

![The same session at night: ink glass, and a moon-glow rising under the panes](../assets/screenshots/desktop-dark.png)

The desktop is one instrument lit from within. **Night is ink glass with a cool
moon-glow rising through it; day is white paper with a low sun behind it.** But
light is a budget, not a wash: it is spent on what floats and on what is
selected, and everything else is separated by a luminance step and a hairline.
Four rules carry the idea.

- **Only what floats casts.** Elevation is a closed ladder of five depths —
  `--ds-shadow-soft`, `-thumb`, `-raised`, `-canvas`, `-knob` — and a component
  names a role, never a shadow. A button is flat, a selected row is a tint, and
  a ring, a rule or a focus halo is drawn flat (`inset` or centred, no blur),
  so it offsets no darkness.
- **The spring is spent on geometry that settles.** A pane gliding in, a menu,
  a switch thumb, the send key: these take `--ds-ease-spring`. A hover is a
  colour change on `--ds-ease-out`. A transition may animate only `opacity`,
  `transform` and colour — never a layout property, never `box-shadow`; a
  shadow that fades is a pseudo-element whose opacity fades.
- **The pill belongs to the lights.** A status dot, a chip, a switch track and
  the send key are round. A button or a field takes `--ds-radius-control`, a
  row `--ds-radius-small`, a card or a pane `--ds-radius-card`.
- **Colour is mixed in one space, `oklab`.** Every derived colour is a
  `color-mix(in oklab, …)`. Not the polar space a palette generator would
  reach for: a near-neutral colour has no stable hue, so `oklch` carries
  `none` for it and the mix renders at hue 0 — tried once on this palette, a
  dark surface came out brown. OKLab is rectangular, so a neutral steps
  through neutrals.

Two tokens carry the light:

| Token | Role |
| --- | --- |
| `--ds-light` | The climate's light (`sun-500` by day, `moon-500` at night). Every emissive surface reads it, so a flip re-lights the app instead of repainting it. A named palette brings its own. |
| `--ds-shadow-ink` | What a cast shadow is mixed from: the climate's ink, never a fixed brown, so a cool palette is not left sitting in a warm shadow. `--ds-shadow-ambient` is that ink with the room's light in it. |

Everything else is mixed from the alias layer, so a named palette (VS Code,
GitHub, Tokyo Night, Linear) replaces the light, the shadow ink and the aliases and the
whole instrument is re-lit in its temperature rather than tinted over:
`--ds-surface-window/canvas/raised/1…3`, `--ds-glass`, `--ds-bloom` and the
`--ds-tint-*` washes. The house palette keeps its warmth in the light and the
ink — gold light, umber ink — and not in the paper, so the canvas stays white
and a palette that is not the house's own cannot be tinted by it. A component
never names a colour; it names the role.

Linear is the first palette written here rather than ported from another
product's stylesheet: an indigo accent (`#5e6ad2`) on paper-white and
near-black neutrals, a primary button in the ink itself, and the accent spent
on links, focus and selection. Its label ladder is authored to the house
floor — every tier clears 4.5:1 on the canvas and on the sidebar rail — and
`tests/labelContrast.test.ts` holds it there.

Type is one family: Onest for Latin over the platform CJK face, with a short
ladder (11 micro · 12 metadata · 13 chrome · 14 body · 16 section · 28 page ·
32 the conversation opener) on a unitless leading ladder. Onest ships with the
app — four weights, Latin subset, woff2, under the SIL Open Font License
(`public/licenses/Onest-OFL.txt`) — so the Latin voice is the same face on
every platform; before it the shell borrowed the system's, which was Avenir
Next on macOS and something else everywhere else. Night sets it with subpixel
smoothing (`-webkit-font-smoothing: auto`): the thinned stems of `antialiased`
are right for dark type on paper and read a weight lighter on ink. The code
face stays separate. Nothing is set below 11: a timestamp, a count or a key
hint is 11, a description or a section label is 12, and anything the user
clicks or reads as the name of a row is 13. A section label is a sentence
("Working tree"), never tracked capitals. Prose keeps a measure — paragraphs,
lists and quotes stop at `--ds-chat-prose-width` (600px) inside the 760px
lane — while a code block, a table or an image keeps the whole lane, because
its width belongs to the content.

The one ornament is the pixel dial (`src/ui/PixelDial.tsx`): a 15 × 15 field of
7px rounded cells that resolves into a moon at night and a sun by day. It marks
the boot and, on macOS, the top of the destination rail (elsewhere the topbar
brand carries it); the theme flip scatters and reassembles its cells on the
spring curve.

## Design tokens and the style guards

`src/styles/tokens.css` is the single source of every design value: the static
palette, the light/dark alias layer, elevation, and six ladders — radius,
spacing, type, leading, motion and stacking. A component stylesheet picks a
rung; it never writes the number.

| Ladder | Names | Example |
| --- | --- | --- |
| radius | `--ds-radius-micro…window`, `full`, plus the `knob`/`composer`/`bubble` intents | `var(--ds-radius-control)` |
| spacing | `--ds-space-<px>` | `var(--ds-space-8)` |
| type | `--ds-font-11…32` | `var(--ds-font-13)` |
| leading | `--ds-leading-compact…loose` (unitless) | `var(--ds-leading-text)` |
| motion | `--ds-motion-fast/normal/slow` (beats), `glide`/`calm` (geometry, light), two loop rungs; `--ds-ease-*` | `var(--ds-motion-fast)` |
| stacking | `--ds-z-behind…modal` | `var(--ds-z-menu)` |

Seven guards enforce this and run in CI (`desktop` job) before the build:

```bash
pnpm lint:tokens     # no raw colour literal in a component stylesheet
pnpm lint:motion     # no raw duration; a transition animates only opacity, transform and colour
pnpm lint:elevation  # a shadow layer with an offset or a blur is a ladder token (--ds-shadow-*)
pnpm lint:radius     # no raw corner length
pnpm lint:mix        # every color-mix names oklab
pnpm lint:refs       # no var(--x) that no stylesheet defines
pnpm lint:scales     # no raw px in spacing / font-size / line-height, no raw z-index
pnpm lint            # hooks, a11y and un-awaited promises (eslint, warnings are errors)
```

`lint:refs` matters most: CSS drops a declaration whose custom property is
undefined and reports nothing, so a typo'd token is a silently unstyled
surface. The runtime properties it cannot see in CSS (`--ds-font-scale`,
`--ds-chat-content-width`, …) are discovered by scanning the TypeScript for
`setProperty('--x', …)` and `'--x': …` style objects, so the allowlist cannot
go stale.

`lint:elevation` reads a `box-shadow` by its shape rather than by what it is
for: a layer with a blur, or an offset that is not an inset rule, is elevation
and has to be `var(--ds-shadow-<role>)`; a layer with no blur that is inset or
centred is a flat ring or rule and may name any colour. `lint:mix` and
`lint:elevation` carry no `BASELINE` — both are mechanical, so a violation is
always a paste, never a decision.

Every guard has a `BASELINE` list for values that are deliberate — a pictogram's
8px "font", a code block's leading, a sub-pixel `clamp()` step. A baselined
entry prints as skipped on every run, and an entry that stops matching fails the
run, so the list cannot rot.

Two conventions a new rung must respect. Adding one is a design decision, not a
refactor: the ladders record values the renderer had already earned, so the
spacing ladder carries 3px and 5px because they were in real use — consolidating
them changes pixels on every surface at once and belongs in its own pass. And
one concept gets one name; the retired `--dsw-radius-*` aliases are gone for
exactly that reason. The motion ladder is closed on purpose: `glide` and `calm`
exist because a pane opening and a theme flip are not hover beats, and the test
in `tests/motionTokens.test.ts` fails if a fifth duration appears without a
role.

## Known gaps (v1)

- Pending queue rows are display-only: zen rpc has no promote/dequeue ops yet.
- The `+` attachment button falls back to drag-drop for real file paths (the
  webview cannot hand out paths from `<input type=file>`); the dialog plugin
  is wired but the picker result is not yet routed to image attachments.
- Menus render locally instead of delegating to `command` `screen` tokens.
- No shiki code highlighting yet; code blocks use the dsh typography ladder.
