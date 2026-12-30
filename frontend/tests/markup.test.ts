import { readFileSync } from 'node:fs'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { AuthModal } from '@/components/AuthModal'
import { AvatarStage } from '@/components/chat/AvatarStage'
import { MessageList } from '@/components/chat/MessageList'
import { liveMessage } from '@/lib/chat/messages'
import tailwind from '@/tailwind.config.js'

const css = readFileSync(new URL('../app/globals.css', import.meta.url), 'utf8')

describe('focus outline', () => {
  const luminance = (hex: string) => {
    const [r, g, b] = [1, 3, 5].map((i) => {
      const c = parseInt(hex.slice(i, i + 2), 16) / 255
      return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
    })
    return 0.2126 * r + 0.7152 * g + 0.0722 * b
  }
  it('is solid, with at least 3:1 contrast on white', () => {
    const rule = /:focus-visible \{([^}]*)\}/.exec(css)![1]
    const shade = /outline: 2px solid theme\('colors\.primary\.(\d+)'\)/.exec(rule)![1]
    const colour = (tailwind.theme!.extend!.colors as unknown as { primary: Record<string, string> }).primary[shade]
    expect(1.05 / (luminance(colour) + 0.05)).toBeGreaterThanOrEqual(3)
  })
  it('is not switched off again by the text fields', () => {
    expect(css).not.toMatch(/outline-none|outline: none/)
  })
})

describe('sign-in dialog', () => {
  const html = renderToStaticMarkup(createElement(
    QueryClientProvider, { client: new QueryClient() }, createElement(AuthModal),
  ))
  it('scrolls, starts at its top when it is taller than the screen, and covers the nav', () => {
    const overlay = /class="([^"]*)" role="dialog"/.exec(html)![1].split(' ')
    expect(overlay).toContain('overflow-y-auto')
    expect(overlay).toContain('z-[60]')
    expect(overlay).not.toContain('items-center')
  })
})

describe('MessageList: a resumed conversation', () => {
  const list = (props: object) => renderToStaticMarkup(createElement(MessageList, {
    messages: [], streamingContent: '', isTyping: false,
    onCopy: vi.fn(), onSaveEdit: vi.fn(), onDelete: vi.fn(), ...props,
  }))
  it('says it is loading, not that there is nothing', () => {
    expect(list({ history: 'loading' })).toContain('Loading conversation')
    expect(list({ history: 'loading' })).not.toContain('Start the conversation')
  })
  it('says it failed and offers a retry', () => {
    const html = list({ history: 'error' })
    expect(html).toContain('load this conversation')
    expect(html).toContain('Retry')
    expect(html).not.toContain('Start the conversation')
  })
  it('keeps saying so above messages sent since', () => {
    const html = list({ history: 'error', messages: [liveMessage('user', 'hi there')] })
    expect(html).toContain('Earlier messages couldn')
    expect(html).toContain('Retry')
    expect(html).toContain('hi there')
  })
  it('invites a first message in a fresh one', () => {
    expect(list({})).toContain('Start the conversation')
  })
})

describe('AvatarStage: a deactivated account', () => {
  it('says so and offers no way to reconnect', () => {
    const html = renderToStaticMarkup(createElement(AvatarStage, {
      videoRef: { current: null }, preloadRef: { current: null }, streamRef: { current: null },
      avatarImageUrl: null, showVideo: false, streamLive: false, isSpeaking: false, transport: 'clips',
      isProcessing: false, statusMsg: '', connectionStatus: 'disconnected', stalled: 'deactivated',
      onReconnect: vi.fn(), onStartNew: vi.fn(), language: 'en', onLanguageChange: vi.fn(),
      muted: false, onToggleMute: vi.fn(), onShowShortcuts: vi.fn(),
    }))
    expect(html).toContain('This account has been deactivated')
    expect(html).not.toMatch(/Reconnect|Start a new/)
  })
})
