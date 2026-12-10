/** The "ZN" cube, as the three solid faces it is made of, traced off the source
 * art into its own 581.9 × 632.1 box. The gaps between the faces are paper, so
 * they are left unfilled: whatever surface the mark sits on shows through and
 * the drawing carries no background of its own.
 *
 * Two callers share it — `AppMark`'s drawn fallback, and the running indicator,
 * which needs a vector because it is drawn at 11px, rotating, on both sides of
 * the mode switch. */
export const ZEN_MARK = {
  width: 581.9,
  height: 632.1,
  faces: [
    'M367.6 39.9L187 131.4 180.6 134.8 180.3 136.1 225.2 160.1 413 70 471.4 100.4 286.6 192.1 286.4 193.2 326.8 214.9 329.8 213.6 514.3 123.2 564.2 148.9 291.4 298.4 16.9 148.8 293.4 0Z',
    'M581.9 483.5L506.9 524.8 391.4 414 392.9 582.4 303.8 631.6 303.8 321.9 392.8 272.4 496.4 371 495.5 215.9 581.1 168.1Z',
    'M274.3 321.7L274.5 371.3 124.6 451.4 275.3 529.5 275.6 632.1 0.8 487.3 0.8 429.2 145.2 342.9 0.6 270.2 0 170.9Z',
  ],
} as const
