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
