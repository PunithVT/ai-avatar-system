import { describe, expect, it } from 'vitest'
import { isImeKey } from '@/lib/ime'

describe('isImeKey', () => {
  it('spots a key press that belongs to a composition', () => {
    expect(isImeKey({ keyCode: 13, nativeEvent: { isComposing: true } })).toBe(true)
    expect(isImeKey({ keyCode: 13, isComposing: true })).toBe(true)
  })
  it('spots the Enter Safari reports after it has ended the composition', () => {
    expect(isImeKey({ keyCode: 229, nativeEvent: { isComposing: false } })).toBe(true)
  })
  it('leaves an ordinary key alone', () => {
    expect(isImeKey({ keyCode: 13, nativeEvent: { isComposing: false } })).toBe(false)
    expect(isImeKey({})).toBe(false)
  })
})
