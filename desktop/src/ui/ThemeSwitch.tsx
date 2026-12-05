/** The three-position appearance switch: system · dark · light.
 *
 * Built after docs/demo/theme-toggle.html: a deep inset track, a squircle knob
 * with a gradient face, a masked rim light on its lit side, and a pool of the
 * climate's light travelling with it under the glass. The knob slides on the
 * same spring the reference uses.
 *
 * All three stops are visible: choosing is a click, not a cycle. */

import { useRef, type CSSProperties, type KeyboardEvent } from 'react'
import clsx from 'clsx'
import { PixelGlyph, type GlyphShape } from './PixelGlyph'
import { PixelMorph } from './PixelMorph'
import type { ThemeMode } from '../state/stores'
import { useT } from '../i18n/locale'
import type { MessageKey } from '../i18n/messages'
import css from './ThemeSwitch.module.css'

const MODES: { value: ThemeMode; labelKey: MessageKey; shape: GlyphShape }[] = [
  { value: 'auto', labelKey: 'theme.auto', shape: 'display' },
  { value: 'dark', labelKey: 'theme.dark', shape: 'moon' },
  { value: 'light', labelKey: 'theme.light', shape: 'sun' },
]

export function ThemeSwitch({
  theme,
  onChange,
  size = 'default',
  fluid = false,
}: {
  theme: ThemeMode
  onChange(theme: ThemeMode): void
  /** `large` is the settings-page control: same switch, more hand. */
  size?: 'default' | 'large'
  /** Take the width the parent leaves instead of a fixed track (the footer). */
  fluid?: boolean
}) {
  const t = useT()
  const rootRef = useRef<HTMLDivElement | null>(null)
  const index = Math.max(
    0,
    MODES.findIndex((mode) => mode.value === theme),
  )
  const glyph = size === 'large' ? 26 : 20

  // A radiogroup, so the arrow keys walk the stops and focus follows the choice.
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
    event.preventDefault()
    const step = event.key === 'ArrowRight' ? 1 : -1
    const next = (index + step + MODES.length) % MODES.length
    onChange(MODES[next].value)
    rootRef.current?.querySelectorAll<HTMLButtonElement>('[role="radio"]')[next]?.focus()
  }

  return (
    <div
      ref={rootRef}
      className={clsx(css.switch, size === 'large' && css.large, fluid && css.fluid)}
      role="radiogroup"
      aria-label={t('menu.theme')}
      style={{ '--switch-index': index } as CSSProperties}
      onKeyDown={onKeyDown}
      data-theme={theme}
    >
      {/* The light the knob casts into the bed — it travels with the knob. */}
      <span className={css.pool} aria-hidden />

      {/* The knob: gradient face, masked rim, interior light, and the glyph
          that morphs as it travels. It rides above the stops, so it covers the
          glyph of the stop it rests on. */}
      <span className={css.knob} aria-hidden>
        <span className={css.knobGlow} />
        <span className={css.knobRim} />
        <PixelMorph shape={MODES[index].shape} size={glyph} />
      </span>

      {MODES.map(({ value, labelKey, shape }) => (
        <button
          key={value}
          type="button"
          role="radio"
          aria-checked={theme === value}
          aria-label={t(labelKey)}
          title={t(labelKey)}
          tabIndex={theme === value ? 0 : -1}
          className={css.stop}
          data-active={theme === value || undefined}
          onClick={() => onChange(value)}
        >
          <PixelGlyph shape={shape} size={glyph} className={css.glyph} />
        </button>
      ))}
    </div>
  )
}
