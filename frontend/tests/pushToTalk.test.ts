import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { usePushToTalk } from '@/hooks/usePushToTalk'

class FakeRecorder {
  static made: FakeRecorder[] = []
  static isTypeSupported = () => true
  state = 'inactive'
  mimeType = 'audio/webm'
  ondataavailable: ((e: { data: Blob }) => void) | null = null
  onstop: (() => void) | null = null
  constructor() { FakeRecorder.made.push(this) }
  start() { this.state = 'recording' }
  // As in a browser, the data and `stop` arrive after stop() has returned.
  stop() {
    this.state = 'inactive'
    queueMicrotask(() => {
      this.ondataavailable?.({ data: new Blob(['x']) })
      this.onstop?.()
    })
  }
}

const track = { stop: vi.fn() }
const microphone = { getTracks: () => [track] } as unknown as MediaStream
let grant: (stream: MediaStream) => void
let getUserMedia: ReturnType<typeof vi.fn>

/** The hook's functions work through refs, so one render is enough to use them. */
function hook() {
  const onBlob = vi.fn()
  let api!: ReturnType<typeof usePushToTalk>
  const levelRef = { current: 0 }
  function Host() {
    api = usePushToTalk({ onBlob, levelRef })
    return null
  }
  renderToStaticMarkup(createElement(Host))
  return { api, onBlob }
}
const settle = () => new Promise((resolve) => setTimeout(resolve, 0))

beforeEach(() => {
  FakeRecorder.made = []
  track.stop.mockClear()
  getUserMedia = vi.fn(() => new Promise<MediaStream>((resolve) => { grant = resolve }))
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia } })
  vi.stubGlobal('MediaRecorder', FakeRecorder)
  vi.stubGlobal('requestAnimationFrame', () => 1)
  vi.stubGlobal('cancelAnimationFrame', () => {})
  vi.stubGlobal('AudioContext', class {
    state = 'running'
    createAnalyser() { return { frequencyBinCount: 8 } }
    createMediaStreamSource() { return { connect() {} } }
    close() { return Promise.resolve() }
  })
})
afterEach(() => vi.unstubAllGlobals())

describe('usePushToTalk', () => {
  it('stop() sends the recording', async () => {
    const { api, onBlob } = hook()
    void api.start()
    grant(microphone)
    await settle()
    api.stop()
    await settle()
    expect(onBlob).toHaveBeenCalledOnce()
    expect(track.stop).toHaveBeenCalled()
  })

  it('discard() ends the recording, frees the microphone and sends nothing', async () => {
    const { api, onBlob } = hook()
    void api.start()
    grant(microphone)
    await settle()
    api.discard()
    await settle()
    expect(FakeRecorder.made[0].state).toBe('inactive')
    expect(track.stop).toHaveBeenCalled()
    expect(onBlob).not.toHaveBeenCalled()
  })

  it('discard() calls off a recording still waiting for permission', async () => {
    const { api } = hook()
    void api.start()
    api.discard()
    grant(microphone)
    await settle()
    expect(FakeRecorder.made).toHaveLength(0)
    expect(track.stop).toHaveBeenCalled()
  })
})
