import { describe, expect, it } from 'vitest'
import { FOLLOW_MARGIN_PX, isNearEnd, mustFollow } from '@/lib/chat/follow'
import { liveMessage } from '@/lib/chat/messages'

describe('isNearEnd', () => {
  const at = (scrollTop: number) => isNearEnd({ scrollTop, scrollHeight: 1000, clientHeight: 400 })
  it('is true at the end and within the margin of it', () => {
    expect(at(600)).toBe(true)
    expect(at(600 - FOLLOW_MARGIN_PX)).toBe(true)
  })
  it('is false for someone reading further up', () => {
    expect(at(600 - FOLLOW_MARGIN_PX - 1)).toBe(false)
    expect(at(0)).toBe(false)
  })
})

describe('mustFollow', () => {
  const question = liveMessage('user', 'hi')
  const answer = liveMessage('assistant', 'hello')

  it('follows when the history has just been loaded', () => {
    expect(mustFollow([], [question, answer])).toBe(true)
  })
  it('follows the user’s own message', () => {
    expect(mustFollow([question, answer], [question, answer, liveMessage('user', 'more')])).toBe(true)
  })
  it('does not for a reply, which may arrive while they reread something', () => {
    expect(mustFollow([question], [question, answer])).toBe(false)
  })
  it('does not when messages only gain ids, are edited or are deleted', () => {
    expect(mustFollow([question], [{ ...question, id: 'db-1', persisted: true }])).toBe(false)
    expect(mustFollow([question, answer], [question])).toBe(false)
  })
})
