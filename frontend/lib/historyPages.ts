import { api } from '@/lib/api'
import type { ConversationSummary, SessionSummary } from '@/lib/types'

export const HISTORY_PAGE_SIZE = 50

export interface HistoryPage {
  sessions: SessionSummary[]
  conversations: ConversationSummary[]
  hasMore: boolean
}

/**
 * One page of History with the titles of the sessions on it. Asks for one
 * session more than it returns, which is how it knows whether another page
 * exists: the endpoint reports no total.
 */
export async function fetchHistoryPage(page: number, search: string): Promise<HistoryPage> {
  const rows = await api.getSessions({
    skip: page * HISTORY_PAGE_SIZE,
    limit: HISTORY_PAGE_SIZE + 1,
    search,
  })
  const sessions = rows.slice(0, HISTORY_PAGE_SIZE)
  const conversations = await api.listConversations(sessions.map((s) => s.id))
  return { sessions, conversations, hasMore: rows.length > HISTORY_PAGE_SIZE }
}

/**
 * The loaded pages as one list. A conversation started between two page loads
 * shifts every later row down by one, so the same session can be on both.
 */
export function mergeHistoryPages(pages: HistoryPage[]): {
  sessions: SessionSummary[]
  conversationBySession: Record<string, ConversationSummary>
} {
  const sessions = new Map<string, SessionSummary>()
  const conversationBySession: Record<string, ConversationSummary> = {}
  for (const page of pages) {
    for (const s of page.sessions) if (!sessions.has(s.id)) sessions.set(s.id, s)
    // Newest first, so the first one seen for a session is its latest.
    for (const c of page.conversations) conversationBySession[c.session_id] ??= c
  }
  return { sessions: [...sessions.values()], conversationBySession }
}
