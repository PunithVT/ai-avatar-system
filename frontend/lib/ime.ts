/** The parts of a keydown event this needs; React's and the DOM's both fit. */
interface KeyLike {
  keyCode?: number
  nativeEvent?: { isComposing?: boolean }
  isComposing?: boolean
}

/**
 * This key press belongs to an input method (Japanese, Chinese, Korean…), not
 * to the page. Enter then accepts a candidate and Escape cancels the
 * composition, so acting on either sends, saves or throws away half-typed
 * text.
 *
 * Safari ends the composition before it reports the Enter that ended it, so
 * `isComposing` is already false there; the key code 229 is what remains.
 */
export function isImeKey(e: KeyLike): boolean {
  return Boolean(e.nativeEvent?.isComposing ?? e.isComposing) || e.keyCode === 229
}
