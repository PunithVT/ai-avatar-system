import { AxiosError, type InternalAxiosRequestConfig } from 'axios'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api, apiClient } from '@/lib/api'
import { GUEST_RENEW_INTERVAL_MS, keepGuestTokenFresh, renewGuestToken } from '@/lib/guestSession'
import { HISTORY_PAGE_SIZE, fetchHistoryPage, mergeHistoryPages } from '@/lib/historyPages'
import { authAfterUpdate } from '@/lib/profile'
import { adoptStoredAuth, useStore, type User } from '@/store/useStore'

const guest: User = { id: 'g1', email: 'g@guest', username: 'guest', is_guest: true }
const member: User = { id: 'u1', email: 'a@b.c', username: 'ann', is_guest: false }
const signIn = (token: string | null, user: User | null) => useStore.setState({ token, user, hasHydrated: true })

/** Answers every request; each test says how. */
let respond: (config: InternalAxiosRequestConfig) => { status: number; data?: unknown } | Promise<{ status: number; data?: unknown }>
let requests: InternalAxiosRequestConfig[]

beforeEach(() => {
  requests = []
  vi.stubGlobal('window', {}) // the token is only read in a browser
  signIn(null, null)
  apiClient.defaults.adapter = async (config) => {
    requests.push(config)
    const { status, data } = await respond(config)
    const response = { status, data, statusText: '', headers: {}, config }
    if (status >= 400) throw new AxiosError('failed', undefined, config, null, response)
    return response
  }
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('renewing a guest’s token', () => {
  it('stores the fresh token and leaves the user as they were', async () => {
    signIn('old', guest)
    respond = () => ({ status: 200, data: { access_token: 'new' } })
    await renewGuestToken()
    expect(requests.map((r) => [r.method, r.url])).toEqual([['post', '/api/v1/users/refresh']])
    expect(useStore.getState()).toMatchObject({ token: 'new', user: guest })
  })
  it('asks nothing for a registered user or when signed out', async () => {
    signIn('t', member)
    await renewGuestToken()
    signIn(null, null)
    await renewGuestToken()
    expect(requests).toHaveLength(0)
  })
  it.each([403, 404, 500])('ignores a %i', async (status) => {
    signIn('old', guest)
    respond = () => ({ status })
    await renewGuestToken()
    expect(useStore.getState().token).toBe('old')
  })
  it('signs out on a 401, like every other request', async () => {
    signIn('old', guest)
    respond = () => ({ status: 401 })
    await renewGuestToken()
    expect(useStore.getState().token).toBeNull()
  })
  it('does not undo a sign-out or an account made while it was in flight', async () => {
    signIn('old', guest)
    respond = () => { signIn(null, null); return { status: 200, data: { access_token: 'new' } } }
    await renewGuestToken()
    expect(useStore.getState().token).toBeNull()

    signIn('old', guest)
    respond = () => { signIn('mine', { ...guest, is_guest: false }); return { status: 200, data: { access_token: 'new' } } }
    await renewGuestToken()
    expect(useStore.getState().token).toBe('mine')
  })
  it('runs on load, every six hours, and on coming back after a sleep', () => {
    vi.useFakeTimers()
    let onVisible = () => {}
    vi.stubGlobal('document', {
      visibilityState: 'visible',
      addEventListener: (_: string, fn: () => void) => { onVisible = fn },
      removeEventListener: () => { onVisible = () => {} },
    })
    const refresh = vi.spyOn(api, 'refreshGuest').mockResolvedValue({})
    signIn('old', guest)

    const stop = keepGuestTokenFresh()
    expect(refresh).toHaveBeenCalledTimes(1)
    vi.advanceTimersByTime(GUEST_RENEW_INTERVAL_MS)
    expect(refresh).toHaveBeenCalledTimes(2)
    onVisible()
    expect(refresh).toHaveBeenCalledTimes(2) // just renewed
    vi.setSystemTime(Date.now() + GUEST_RENEW_INTERVAL_MS) // asleep: no timer ran
    onVisible()
    expect(refresh).toHaveBeenCalledTimes(3)
    stop()
    vi.advanceTimersByTime(GUEST_RENEW_INTERVAL_MS * 2)
    expect(refresh).toHaveBeenCalledTimes(3)
    refresh.mockRestore()
  })
})

describe('a 401', () => {
  it('for a token replaced since the request left does not sign out', async () => {
    signIn('old', member)
    respond = () => { signIn('new', member); return { status: 401 } }
    await expect(api.getAvatars()).rejects.toThrow()
    expect(useStore.getState().token).toBe('new')
  })
  it('for the current token does', async () => {
    signIn('old', member)
    respond = () => ({ status: 401 })
    await expect(api.getAvatars()).rejects.toThrow()
    expect(useStore.getState().token).toBeNull()
  })
})

describe('authAfterUpdate', () => {
  it('takes the replacement token when the response carries one', () => {
    expect(authAfterUpdate('old', { ...member, access_token: 'new' })).toEqual({ token: 'new', user: member })
  })
  it('keeps the current one otherwise', () => {
    expect(authAfterUpdate('old', { ...member, access_token: null })).toEqual({ token: 'old', user: member })
    expect(authAfterUpdate('old', member)).toEqual({ token: 'old', user: member })
  })
})

describe('adoptStoredAuth', () => {
  const event = (state: object, key = 'avatar-system-storage') => ({ key, newValue: JSON.stringify({ state }) })

  it('takes over a newer token for the same account, but not the preferences', () => {
    signIn('old', member)
    adoptStoredAuth(event({ token: 'new', user: member, handsFree: true }))
    expect(useStore.getState()).toMatchObject({ token: 'new', user: member, handsFree: false })
  })
  it('ignores another account, a sign-out, another key and rubbish', () => {
    signIn('old', member)
    adoptStoredAuth(event({ token: 'x', user: guest }))
    adoptStoredAuth(event({ token: null, user: null }))
    adoptStoredAuth(event({ token: 'x', user: member }, 'other'))
    adoptStoredAuth({ key: 'avatar-system-storage', newValue: '{' })
    expect(useStore.getState().token).toBe('old')
  })
  it('does not sign in a tab that is signed out', () => {
    adoptStoredAuth(event({ token: 'x', user: member }))
    expect(useStore.getState().token).toBeNull()
  })
})

describe('history pages', () => {
  const session = (n: number) => ({ id: `s${n}`, user_id: 'u1', avatar_id: 'a', status: 'ended' as const, started_at: '' })

  it('asks for the right rows, and for the titles of exactly those', async () => {
    const all = Array.from({ length: HISTORY_PAGE_SIZE * 2 }, (_, i) => session(i))
    respond = (c) => ({
      status: 200,
      data: c.url!.includes('sessions') ? all.slice(c.params.skip, c.params.skip + c.params.limit) : [],
    })
    const first = await fetchHistoryPage(0, ' trip ')
    expect(first.sessions).toHaveLength(HISTORY_PAGE_SIZE)
    expect(first.hasMore).toBe(true)
    expect(requests[0].params).toMatchObject({ skip: 0, include_empty: false, q: 'trip' })

    const last = await fetchHistoryPage(1, '')
    expect(last.sessions.map((s) => s.id)).toEqual(all.slice(HISTORY_PAGE_SIZE).map((s) => s.id))
    // An exactly full last page is still the last.
    expect(last.hasMore).toBe(false)
    expect(requests[2].params.q).toBeUndefined()
    expect(apiClient.getUri(requests[3])).toContain(`?session_id=s50&session_id=s51&`)
  })
  it('asks for no titles when nothing was found', async () => {
    respond = () => ({ status: 200, data: [] })
    expect(await fetchHistoryPage(0, 'nothing')).toEqual({ sessions: [], conversations: [], hasMore: false })
    expect(requests).toHaveLength(1)
  })
  it('lists a session shifted onto the next page once, with its latest title', () => {
    const convo = (id: string, session_id: string) => ({ id, session_id, title: id, message_count: 1, created_at: '' })
    const merged = mergeHistoryPages([
      { sessions: [session(1), session(2)], conversations: [convo('newer', 's2'), convo('older', 's2')], hasMore: true },
      { sessions: [session(2), session(3)], conversations: [convo('older', 's2')], hasMore: false },
    ])
    expect(merged.sessions.map((s) => s.id)).toEqual(['s1', 's2', 's3'])
    expect(merged.conversationBySession.s2.title).toBe('newer')
  })
})
