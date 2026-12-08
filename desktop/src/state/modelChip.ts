/** The composer's model chip label, as one pure decision.
 *
 * A live `status` answer always wins — including an **empty** one. The desktop
 * child boots with `--no-default-model`, so `model: ''` means "no model
 * selected yet"; falling back to the saved pref here would name a model the
 * runtime is not running (and `prefsReplay` may be about to select it anyway).
 * Only while there is no live answer at all does the saved ref supply the
 * label, which is the pre-bind state the old code showed. `''` on return is the
 * signal to render the "choose a model" placeholder. */

export function chipModel(
  status: { model?: string } | null,
  savedLabel: string | null,
): string {
  if (status !== null) return (status.model ?? '').trim()
  return (savedLabel ?? '').trim()
}
