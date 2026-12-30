'use client'

import { useEffect, useMemo, useState } from 'react'
import { keepPreviousData, useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Clock, MessageCircle, Trash2, Play, RefreshCw, Search, Loader2,
  Download, Pencil, Check, X, Sparkles, CloudOff,
} from 'lucide-react'
import { toast } from 'react-hot-toast'
import { api } from '@/lib/api'
import { errorMessage } from '@/lib/errors'
import { fetchHistoryPage, mergeHistoryPages } from '@/lib/historyPages'
import { isImeKey } from '@/lib/ime'
import type { ChatMessage, Avatar } from '@/lib/types'

interface HistoryPanelProps {
  /** Called when the user clicks "Open" — receives the avatar to resume against. */
  onResume: (avatarId: string, sessionId: string) => void
}

function timeAgo(iso: string): string {
  const then = new Date(iso).getTime()
  const diffSec = Math.max(0, Math.floor((Date.now() - then) / 1000))
  if (diffSec < 60) return `${diffSec}s ago`
  const m = Math.floor(diffSec / 60)
  if (m < 60) return `${m}m ago`
  const h = Math.floor(m / 60)
  if (h < 24) return `${h}h ago`
  const d = Math.floor(h / 24)
  if (d < 30) return `${d}d ago`
  return new Date(iso).toLocaleDateString()
}

function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
}

export function HistoryPanel({ onResume }: HistoryPanelProps) {
  const queryClient = useQueryClient()
  const [query, setQuery] = useState('')
  const [expandedId, setExpandedId] = useState<string | null>(null)
  const [messagesById, setMessagesById] = useState<Record<string, ChatMessage[]>>({})
  const [loadingMessagesId, setLoadingMessagesId] = useState<string | null>(null)
  const [renameTarget, setRenameTarget] = useState<{ convId: string; sessionId: string } | null>(null)
  const [renameValue, setRenameValue] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  const [summarizingId, setSummarizingId] = useState<string | null>(null)

  // The search runs on the server, so it waits for a pause in the typing.
  const [search, setSearch] = useState('')
  useEffect(() => {
    const timer = setTimeout(() => setSearch(query.trim()), 300)
    return () => clearTimeout(timer)
  }, [query])

  const {
    data, isLoading, isError, isPlaceholderData, refetch,
    hasNextPage, fetchNextPage, isFetchingNextPage, isFetchNextPageError,
  } = useInfiniteQuery({
    queryKey: ['history', search],
    queryFn: ({ pageParam }) => fetchHistoryPage(pageParam, search),
    initialPageParam: 0,
    getNextPageParam: (last, _pages, lastParam) => (last.hasMore ? lastParam + 1 : undefined),
    placeholderData: keepPreviousData,
    refetchOnWindowFocus: false,
    // A refetch repeats every page that has been loaded, so the automatic one
    // stops once there is more than the first.
    refetchInterval: (q) => ((q.state.data?.pages.length ?? 0) > 1 ? false : 30_000),
  })

  const { data: avatars } = useQuery<Avatar[]>({
    queryKey: ['avatars'],
    queryFn: api.getAvatars,
    refetchOnWindowFocus: false,
  })

  const avatarMap = useMemo(() => {
    const m: Record<string, Avatar> = {}
    for (const a of avatars || []) m[a.id] = a
    return m
  }, [avatars])

  const { sessions, conversationBySession } = useMemo(() => mergeHistoryPages(data?.pages ?? []), [data])
  const isSearching = isPlaceholderData || query.trim() !== search

  const toggleExpand = async (sessionId: string) => {
    if (expandedId === sessionId) {
      setExpandedId(null)
      return
    }
    setExpandedId(sessionId)
    if (!messagesById[sessionId]) {
      setLoadingMessagesId(sessionId)
      try {
        const msgs = await api.getMessages(sessionId)
        setMessagesById(prev => ({ ...prev, [sessionId]: msgs }))
      } catch {
        toast.error('Could not load messages')
      } finally {
        setLoadingMessagesId(null)
      }
    }
  }

  const handleDelete = async (sessionId: string) => {
    if (!window.confirm('Delete this conversation? This cannot be undone.')) return
    setBusy(sessionId)
    try {
      await api.deleteSession(sessionId)
      toast.success('Conversation deleted')
      setMessagesById(prev => {
        const next = { ...prev }
        delete next[sessionId]
        return next
      })
      if (expandedId === sessionId) setExpandedId(null)
      queryClient.invalidateQueries({ queryKey: ['history'] })
    } catch {
      toast.error('Could not delete conversation')
    } finally {
      setBusy(null)
    }
  }

  const handleExport = async (sessionId: string) => {
    setBusy(sessionId)
    try {
      const blob = await api.exportSession(sessionId)
      downloadBlob(blob, `session-${sessionId.slice(0, 8)}.json`)
      toast.success('Exported')
    } catch {
      toast.error('Could not export conversation')
    } finally {
      setBusy(null)
    }
  }

  const handleSummarize = async (convId: string) => {
    setSummarizingId(convId)
    try {
      await api.summarizeConversation(convId)
      toast.success('Summary generated', { icon: '✨' })
      queryClient.invalidateQueries({ queryKey: ['history'] })
    } catch (err) {
      toast.error(errorMessage(err, 'Could not summarize — backend or LLM unavailable'))
    } finally {
      setSummarizingId(null)
    }
  }

  const handleStartRename = (convId: string, sessionId: string, currentTitle: string | null) => {
    setRenameTarget({ convId, sessionId })
    setRenameValue(currentTitle || '')
  }

  const handleSaveRename = async () => {
    if (!renameTarget) return
    const title = renameValue.trim()
    if (!title) {
      toast.error('Title cannot be empty')
      return
    }
    setBusy(renameTarget.sessionId)
    try {
      await api.renameConversation(renameTarget.convId, title)
      toast.success('Renamed')
      setRenameTarget(null)
      setRenameValue('')
      queryClient.invalidateQueries({ queryKey: ['history'] })
    } catch {
      toast.error('Could not rename')
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="max-w-4xl mx-auto px-6 py-10 animate-fade-in">
      <div className="mb-8 flex items-start justify-between gap-4 flex-wrap">
        <div>
          <h1 className="text-3xl font-black text-gray-900 mb-2">Conversation History</h1>
          <p className="text-gray-500">Re-open, review, export, and clean up your past sessions.</p>
        </div>
        <button onClick={() => refetch()} className="btn-icon" title="Refresh" aria-label="Refresh">
          <RefreshCw size={15} />
        </button>
      </div>

      <div className="relative mb-6">
        <Search size={15} className="absolute left-4 top-1/2 -translate-y-1/2 text-gray-500" />
        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search by avatar name, conversation title, or session id…"
          className="input-field pl-11 pr-10"
          aria-label="Search conversations"
          maxLength={200}
        />
        {isSearching && (
          <Loader2 size={15} className="absolute right-4 top-1/2 -mt-2 animate-spin text-gray-400" aria-hidden="true" />
        )}
      </div>

      {isLoading ? (
        <div className="flex items-center justify-center py-16">
          <Loader2 size={28} className="animate-spin text-primary-600" />
        </div>
      ) : isError && !data ? (
        // Distinguish "the request failed" from "you have no history".
        <div className="card flex flex-col items-center justify-center gap-4 py-16 text-center" role="alert">
          <div className="flex h-16 w-16 items-center justify-center rounded-xl border border-error-600/20 bg-error-50">
            <CloudOff size={28} className="text-error-600" aria-hidden="true" />
          </div>
          <div>
            <p className="font-medium text-gray-900">Couldn&apos;t load your conversations</p>
            <p className="mt-1 text-sm text-gray-500">The server didn&apos;t respond. Check that it is running, then retry.</p>
          </div>
          <button onClick={() => refetch()} className="btn-secondary">
            <RefreshCw size={14} aria-hidden="true" />
            Retry
          </button>
        </div>
      ) : sessions.length === 0 ? (
        <div className="card flex flex-col items-center justify-center py-16 gap-4 text-center">
          <div className="w-16 h-16 rounded-2xl bg-gray-100 flex items-center justify-center border border-gray-200">
            <MessageCircle size={28} className="text-gray-500" />
          </div>
          <div>
            <p className="text-gray-900 font-medium">{isSearching ? 'Searching…' : search ? 'No matches' : 'No conversations yet'}</p>
            <p className="text-gray-500 text-sm mt-1">
              {isSearching ? 'Looking through all your conversations.' : search ? 'Nothing matches that search.' : 'Start a chat with an avatar to see it here.'}
            </p>
          </div>
        </div>
      ) : (
        <div className="space-y-3">
          {sessions.map((s) => {
            const av = avatarMap[s.avatar_id]
            const convo = conversationBySession[s.id]
            const isExpanded = expandedId === s.id
            const msgs = messagesById[s.id]
            const isRenaming = renameTarget?.sessionId === s.id
            const isBusy = busy === s.id
            const title = convo?.title || av?.name || 'Untitled conversation'
            return (
              <div key={s.id} className="card overflow-hidden p-0">
                <div className="flex flex-wrap items-center gap-4 px-5 py-4">
                  <div className="w-12 h-12 rounded-xl overflow-hidden bg-gray-100 shrink-0 flex items-center justify-center">
                    {av?.thumbnail_url || av?.image_url ? (
                      // eslint-disable-next-line @next/next/no-img-element
                      <img
                        src={av.thumbnail_url || av.image_url}
                        alt={av.name}
                        className="w-full h-full object-cover"
                      />
                    ) : (
                      <MessageCircle size={20} className="text-gray-500" />
                    )}
                  </div>
                  <div className="flex-1 min-w-0">
                    {isRenaming ? (
                      <div className="flex items-center gap-2">
                        <input
                          autoFocus
                          type="text"
                          value={renameValue}
                          onChange={(e) => setRenameValue(e.target.value)}
                          onKeyDown={(e) => {
                            if (isImeKey(e)) return
                            if (e.key === 'Enter') handleSaveRename()
                            if (e.key === 'Escape') { setRenameTarget(null); setRenameValue('') }
                          }}
                          maxLength={200}
                          className="input-field py-1.5 text-sm"
                          aria-label="Conversation title"
                        />
                        <button
                          onClick={handleSaveRename}
                          className="btn-icon text-success-600"
                          aria-label="Save title"
                          disabled={isBusy}
                        >
                          {isBusy ? <Loader2 size={13} className="animate-spin" /> : <Check size={14} />}
                        </button>
                        <button
                          onClick={() => { setRenameTarget(null); setRenameValue('') }}
                          className="btn-icon"
                          aria-label="Cancel rename"
                        >
                          <X size={14} />
                        </button>
                      </div>
                    ) : (
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className="font-semibold text-gray-900 truncate">{title}</span>
                        <span className={
 s.status === 'active' ? 'badge-green' :
 s.status === 'paused' ? 'badge-amber' :
 'badge-gray'
 }>
                          {s.status}
                        </span>
                      </div>
                    )}
                    <div className="flex items-center gap-2 mt-1 text-xs text-gray-500">
                      <Clock size={11} />
                      <span>{timeAgo(s.started_at)}</span>
                      {av && <><span>·</span><span>{av.name}</span></>}
                      {convo && <><span>·</span><span>{convo.message_count} msgs</span></>}
                      <span>·</span>
                      <span className="font-mono">{s.id.slice(0, 8)}</span>
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    {convo && !isRenaming && (
                      <button
                        onClick={() => handleStartRename(convo.id, s.id, convo.title)}
                        className="btn-icon h-8 w-8"
                        title="Rename conversation"
                        aria-label="Rename conversation"
                      >
                        <Pencil size={13} />
                      </button>
                    )}
                    {convo && !isRenaming && (
                      <button
                        onClick={() => handleSummarize(convo.id)}
                        className="btn-icon h-8 w-8"
                        title={convo.summary ? 'Regenerate AI summary' : 'Generate AI summary'}
                        aria-label="Summarize conversation with AI"
                        disabled={summarizingId === convo.id}
                      >
                        {summarizingId === convo.id ? <Loader2 size={13} className="animate-spin" /> : <Sparkles size={13} />}
                      </button>
                    )}
                    <button
                      onClick={() => handleExport(s.id)}
                      className="btn-icon h-8 w-8"
                      title="Export as JSON"
                      aria-label="Export conversation"
                      disabled={isBusy}
                    >
                      {isBusy ? <Loader2 size={13} className="animate-spin" /> : <Download size={13} />}
                    </button>
                    <button
                      onClick={() => toggleExpand(s.id)}
                      className="btn-icon h-8 w-8"
                      title="Preview messages"
                      aria-label="Toggle message preview"
                      aria-expanded={isExpanded}
                    >
                      {loadingMessagesId === s.id ? <Loader2 size={13} className="animate-spin" /> : <MessageCircle size={13} />}
                    </button>
                    {av && (
                      <button
                        onClick={() => onResume(s.avatar_id, s.id)}
                        className="btn-primary px-3 py-1.5 text-xs"
                        title="Open in chat"
                        aria-label={`Open conversation ${title} in chat`}
                      >
                        <Play size={12} />
                        Open
                      </button>
                    )}
                    <button
                      onClick={() => handleDelete(s.id)}
                      className="btn-icon h-8 w-8 hover:text-error-700"
                      title="Delete conversation"
                      aria-label="Delete conversation"
                      disabled={isBusy}
                    >
                      <Trash2 size={13} />
                    </button>
                  </div>
                </div>

                {convo?.summary && !isExpanded && (
                  <div className="flex items-start gap-2 border-t border-gray-200 bg-gray-50 px-5 py-3">
                    <Sparkles size={12} className="text-primary-600 mt-0.5 shrink-0" />
                    <p className="text-xs text-gray-700 leading-relaxed">{convo.summary}</p>
                  </div>
                )}
                {isExpanded && (
                  <div className="border-t border-gray-200 px-5 py-4 bg-white">
                    {convo?.summary && (
                      <div className="mb-3 flex items-start gap-2 rounded-md bg-gray-50 px-3 py-2 ring-1 ring-inset ring-gray-200">
                        <Sparkles size={12} className="text-primary-600 mt-0.5 shrink-0" />
                        <p className="text-xs text-gray-700 leading-relaxed">{convo.summary}</p>
                      </div>
                    )}
                    {!msgs ? (
                      <p className="text-sm text-gray-500">Loading…</p>
                    ) : msgs.length === 0 ? (
                      <p className="text-sm text-gray-500">No messages in this session.</p>
                    ) : (
                      <div className="space-y-2 max-h-72 overflow-y-auto messages-scroll">
                        {msgs.map((m) => (
                          <div key={m.id} className="flex gap-2 text-sm">
                            <span className={`h-fit rounded-xs px-1.5 py-0.5 font-mono text-xs ${
 m.role === 'user' ? 'bg-ink text-white' : 'bg-primary-50 text-primary-700'
 }`}>
                              {m.role === 'user' ? 'YOU' : 'AI'}
                            </span>
                            <span className="text-gray-800 flex-1 leading-relaxed whitespace-pre-wrap">{m.content}</span>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>
            )
          })}
          {hasNextPage && !isPlaceholderData && (
            <div className="flex flex-col items-center gap-2 pt-3">
              <button onClick={() => fetchNextPage()} disabled={isFetchingNextPage} className="btn-secondary">
                {isFetchingNextPage && <Loader2 size={14} className="animate-spin" aria-hidden="true" />}
                {isFetchingNextPage ? 'Loading…' : 'Load more'}
              </button>
              {isFetchNextPageError && !isFetchingNextPage && (
                <p className="text-sm text-error-700" role="alert">Couldn&apos;t load more. Try again.</p>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
