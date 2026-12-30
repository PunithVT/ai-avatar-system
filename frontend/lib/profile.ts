import type { User } from '@/store/useStore'

/**
 * What to keep signed in with after PUT /users/me. A password change revokes
 * every token issued before it and the response carries the replacement;
 * anything else leaves the current one in use. The token is taken out of the
 * profile so that it is stored in one place only.
 */
export function authAfterUpdate(
  current: string | null,
  response: User & { access_token?: string | null },
): { token: string | null; user: User } {
  const { access_token, ...user } = response
  return { token: access_token || current, user }
}
