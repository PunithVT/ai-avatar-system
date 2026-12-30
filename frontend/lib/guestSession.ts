import { api } from '@/lib/api'
import { useStore } from '@/store/useStore'

/** How often a guest's token is renewed while the app is open. */
export const GUEST_RENEW_INTERVAL_MS = 6 * 60 * 60 * 1000

/**
 * Swap a guest's token for a fresh one.
 *
 * A guest has no password, so an expired token is not a sign-in prompt but
 * the end of the account: nothing can ever reach it again. Registered users
 * are not renewed (the server refuses), so that a stolen token still ends.
 */
export async function renewGuestToken(): Promise<void> {
  const { token, user } = useStore.getState()
  if (!token || user?.is_guest !== true) return
  try {
    const data = await api.refreshGuest()
    // Only over the token it was renewed from. Signing out, or becoming a
    // real account, while this was in flight must not be undone by it.
    if (typeof data?.access_token === 'string' && useStore.getState().token === token) {
      useStore.setState({ token: data.access_token })
    }
  } catch {
    // The API client handles a 401. Anything else can wait for the next
    // round: the token in use has days left.
  }
}

/**
 * Renew now, then for as long as the app stays open. Returns the teardown.
 * A sleeping laptop stops the interval, so coming back to the tab counts too.
 */
export function keepGuestTokenFresh(): () => void {
  let last = Date.now()
  const renew = () => {
    last = Date.now()
    void renewGuestToken()
  }
  const onVisible = () => {
    if (document.visibilityState === 'visible' && Date.now() - last >= GUEST_RENEW_INTERVAL_MS) renew()
  }
  renew()
  const interval = setInterval(renew, GUEST_RENEW_INTERVAL_MS)
  document.addEventListener('visibilitychange', onVisible)
  return () => {
    clearInterval(interval)
    document.removeEventListener('visibilitychange', onVisible)
  }
}
