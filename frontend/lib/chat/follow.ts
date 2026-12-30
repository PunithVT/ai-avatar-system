import type { Message } from '@/lib/chat/messages'

/** How close to the end, in pixels, still counts as reading the end. */
export const FOLLOW_MARGIN_PX = 80

/** Whether a scrolled list is showing its end, give or take a line or two. */
export function isNearEnd(el: { scrollTop: number; scrollHeight: number; clientHeight: number }): boolean {
  return el.scrollHeight - el.scrollTop - el.clientHeight <= FOLLOW_MARGIN_PX
}

/**
 * The transcript must show its end now, wherever the reader had scrolled to:
 * they have just said something themselves, or the conversation has just
 * been loaded. Everything else follows only a reader who is at the end.
 */
export function mustFollow(before: Message[], after: Message[]): boolean {
  if (after.length <= before.length) return false
  return before.length === 0 || after[after.length - 1].role === 'user'
}

/**
 * Whether to keep following after the list has scrolled from `previousTop`.
 *
 * Any move up is the reader leaving, however small: a finger or a trackpad
 * moves a few pixels per frame, and with only a margin to cross, each token
 * put them back at the end before they got there. A move of the end itself
 * (content shrinking) also lowers scrollTop, but leaves the list at the end.
 */
export function followAfterScroll(
  el: { scrollTop: number; scrollHeight: number; clientHeight: number },
  previousTop: number,
): boolean {
  const toEnd = el.scrollHeight - el.clientHeight - el.scrollTop
  if (el.scrollTop < previousTop && toEnd > 1) return false
  return isNearEnd(el)
}
