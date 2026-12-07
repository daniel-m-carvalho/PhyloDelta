/**
 * What to do with a panel's mark when the view re-renders.
 *
 * Kept out of the view's effect so it can be tested: the effect runs for
 * *both* panels whenever *either* panel's slice changes, so the decision must
 * look at which one changed.
 */

/** An arrival a panel has marked: which node, what the chip calls it, on which drawing. */
export interface Placed {
  arrival: number;
  label: string;
  /** False once a jump into the other panel has taken the mark. */
  shown: boolean;
  /**
   * The drawing the mark was last placed on — the panel's tree, compared by
   * identity. Every redraw reassigns graph ids, so a new one means re-place.
   */
  drawn: unknown;
}

/**
 * - `flash`: a new arrival. Mark it and blink, so the eye finds it.
 * - `move`: the same arrival, drawn anew in *this* panel (back, a resize, a
 *   relabel). Re-place it steadily: blinking again would announce an arrival
 *   that did not happen.
 * - `keep`: nothing about this panel changed. Touching it anyway — even a
 *   steady re-place — would stop a blink still running from its own arrival.
 */
export function markAction(
  prior: Placed | null,
  arrival: number,
  drawn: unknown,
): "flash" | "move" | "keep" {
  if (!prior || prior.arrival !== arrival) return "flash";
  // A jump into the other panel took the mark: this one still holds the pin,
  // but showing it again would put two marks on screen.
  if (!prior.shown) return "keep";
  return prior.drawn === drawn ? "keep" : "move";
}
