import type { ReactElement, ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { Composer } from '@/components/chat/Composer'

type Props = Parameters<typeof Composer>[0]
type Node = ReactElement<any>

/** Composer has no state of its own, so its output can be read directly. */
function render(over: Partial<Props> = {}) {
  const props: Props = {
    value: 'hello', onChange: vi.fn(), onSend: vi.fn(), onStop: vi.fn(),
    isBusy: false, isProcessing: false, isRecording: false, isPushToTalk: false,
    onToggleRecording: vi.fn(), handsFree: false, onToggleHandsFree: vi.fn(),
    levelRef: { current: 0 }, ...over,
  }
  const found: Node[] = []
  const walk = (node: ReactNode): void => {
    if (Array.isArray(node)) return node.forEach(walk)
    if (!node || typeof node !== 'object' || !('props' in node)) return
    found.push(node as Node)
    walk((node as Node).props.children)
  }
  walk(Composer(props))
  const input = found.find((n) => n.type === 'textarea')!
  const button = (label: string) => found.find((n) => n.type === 'button' && n.props['aria-label'] === label)
  const press = (key: string, extra: object = {}) => {
    const event = { key, keyCode: 13, shiftKey: false, preventDefault: vi.fn(), nativeEvent: { isComposing: false }, ...extra }
    input.props.onKeyDown(event)
    return event
  }
  return { props, input, button, press }
}

describe('Composer: Enter', () => {
  it('sends', () => {
    const { props, press } = render()
    expect(press('Enter').preventDefault).toHaveBeenCalled()
    expect(props.onSend).toHaveBeenCalledOnce()
  })
  it('accepts an input method’s candidate instead of sending half-typed text', () => {
    const { props, press } = render({ value: 'にほん' })
    const event = press('Enter', { keyCode: 229, nativeEvent: { isComposing: true } })
    expect(props.onSend).not.toHaveBeenCalled()
    // The key is the input method's: cancelling it would block the candidate.
    expect(event.preventDefault).not.toHaveBeenCalled()
  })
  it.each([
    ['a reply is being prepared', { isProcessing: true, isBusy: true }],
    ['the user is being recorded', { isRecording: true }],
    ['the conversation is still loading', { isLoadingHistory: true }],
    ['there is nothing to send', { value: '  ' }],
  ])('does not send while %s', (_, over) => {
    const { props, press } = render(over)
    press('Enter')
    expect(props.onSend).not.toHaveBeenCalled()
  })
})

describe('Composer: the message box', () => {
  it('stays usable while a reply is prepared, and never drops the focus', () => {
    const processing = render({ isProcessing: true, isBusy: true }).input.props
    expect(processing.disabled).toBeFalsy()
    expect(processing.readOnly).toBeFalsy()
    // Being recorded only makes it read-only: a disabled box loses focus.
    const recording = render({ isRecording: true }).input.props
    expect(recording.disabled).toBeFalsy()
    expect(recording.readOnly).toBe(true)
  })
})

describe('Composer: the record button', () => {
  it.each([
    ['hands-free is on', { handsFree: true }],
    ['a turn is processing', { isProcessing: true }],
    ['the conversation is loading', { isLoadingHistory: true }],
  ])('can always stop a recording, even when %s', (_, over) => {
    const { button } = render({ isRecording: true, isPushToTalk: true, ...over })
    expect(button('Stop recording')?.props.disabled).toBe(false)
    expect(render(over).button('Start voice recording')?.props.disabled).toBe(true)
  })
  it('does not offer to stop what hands-free is capturing', () => {
    const { button } = render({ isRecording: true, handsFree: true })
    expect(button('Stop recording')).toBeUndefined()
  })
})
