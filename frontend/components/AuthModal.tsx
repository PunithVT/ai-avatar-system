'use client'

import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Sparkles, Loader2, Eye, EyeOff, UserPlus, LogIn, User } from 'lucide-react'
import { toast } from 'react-hot-toast'
import { api } from '@/lib/api'
import { useStore } from '@/store/useStore'
import { errorMessage } from '@/lib/errors'
import { emailProblem, passwordProblem, usernameProblem } from '@/lib/validation'

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])'

export function AuthModal() {
  const setAuth = useStore((s) => s.setAuth)
  const [tab, setTab] = useState<'login' | 'register'>('login')
  const [isLoading, setIsLoading] = useState(false)
  const [showPassword, setShowPassword] = useState(false)
  const dialogRef = useRef<HTMLDivElement>(null)

  // Focus trap: keep Tab cycling inside the modal, and auto-focus the first
  // input when it opens. ESC is intentionally not used to close — there's
  // nothing to fall back to (the auth gate IS the app).
  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return

    const focusables = () =>
      Array.from(dialog.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR))
        .filter(el => !el.hasAttribute('disabled') && el.offsetParent !== null)

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Tab') return
      const els = focusables()
      if (els.length === 0) return
      const first = els[0]
      const last = els[els.length - 1]
      const active = document.activeElement as HTMLElement | null
      if (e.shiftKey) {
        if (active === first || !dialog.contains(active)) {
          e.preventDefault()
          last.focus()
        }
      } else if (active === last) {
        e.preventDefault()
        first.focus()
      }
    }

    // Focus the first field, not the first focusable: index 1 of the
    // focusables was the "Register" tab, so keyboard users started on a
    // button they did not want.
    const t = window.setTimeout(() => {
      const el = dialog.querySelector<HTMLElement>('input') ?? focusables()[0]
      el?.focus()
    }, 50)

    document.addEventListener('keydown', onKeyDown)
    const prevOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      window.clearTimeout(t)
      document.removeEventListener('keydown', onKeyDown)
      document.body.style.overflow = prevOverflow
    }
  }, [])

  // Login fields
  const [loginEmail, setLoginEmail] = useState('')
  const [loginPassword, setLoginPassword] = useState('')

  // Register fields
  const [regEmail, setRegEmail] = useState('')
  const [regUsername, setRegUsername] = useState('')
  const [regPassword, setRegPassword] = useState('')
  const [regFullName, setRegFullName] = useState('')

  const handleLogin = async (e: FormEvent) => {
    e.preventDefault()
    if (!loginEmail || !loginPassword) return
    setIsLoading(true)
    try {
      const data = await api.login(loginEmail, loginPassword)
      const profile = await api.getProfile(data.access_token)
      setAuth(data.access_token, profile)
      toast.success(`Welcome back, ${profile.username}!`, { icon: '👋' })
    } catch (err: unknown) {
      toast.error(errorMessage(err, 'Invalid credentials'))
    } finally {
      setIsLoading(false)
    }
  }

  const handleRegister = async (e: FormEvent) => {
    e.preventDefault()
    if (!regEmail || !regUsername || !regPassword) return
    const problem = emailProblem(regEmail) || usernameProblem(regUsername) || passwordProblem(regPassword)
    if (problem) {
      toast.error(problem)
      return
    }
    setIsLoading(true)
    try {
      await api.register({ email: regEmail.trim(), username: regUsername.trim(), password: regPassword, full_name: regFullName })
      // Auto-login after register
      const data = await api.login(regEmail, regPassword)
      const profile = await api.getProfile(data.access_token)
      setAuth(data.access_token, profile)
      toast.success(`Account created! Welcome, ${profile.username}!`, { icon: '🎉' })
    } catch (err: unknown) {
      toast.error(errorMessage(err, 'Registration failed'))
    } finally {
      setIsLoading(false)
    }
  }

  const continueAsGuest = async () => {
    // Ask the backend for a real (throwaway) account instead of faking a
    // client-side user. Guests used to share one global `demo-user` row,
    // which meant every guest could see every other guest's avatars and
    // transcripts — and it failed outright in production, where that row is
    // never seeded. A per-guest identity is what makes the "private to you"
    // promise below actually true.
    setIsLoading(true)
    try {
      const data = await api.createGuest()
      const profile = await api.getProfile(data.access_token)
      setAuth(data.access_token, profile)
      toast('Continuing as guest — sign up to keep your data', { icon: '👤' })
    } catch (err: unknown) {
      toast.error(errorMessage(err, 'Could not start a guest session'))
    } finally {
      setIsLoading(false)
    }
  }

  return (
    <div
      // Centred by the card's auto margins, not by the flex container: that
      // way a card taller than the screen starts at its top and scrolls,
      // where a centred one is cut off at both ends. Above the nav (z-50),
      // which would otherwise cover the top of it.
      className="fixed inset-0 z-[60] flex overflow-y-auto overscroll-contain bg-gray-25 p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="auth-modal-title"
      aria-describedby="auth-modal-desc"
    >
      <div ref={dialogRef} className="card m-auto w-full max-w-md animate-scale-in rounded-2xl p-5 shadow-lg sm:p-8">
        {/* Logo */}
        <div className="flex flex-col items-center gap-3 mb-6 sm:mb-8">
          <div className="flex h-12 w-12 items-center justify-center rounded-lg bg-ink">
            <Sparkles size={22} className="text-white" aria-hidden="true" />
          </div>
          <div className="text-center">
            <h1 id="auth-modal-title" className="text-2xl font-black text-gray-900">AvatarAI</h1>
            <p id="auth-modal-desc" className="text-sm text-gray-500 mt-0.5">Sign in to your account</p>
          </div>
        </div>

        {/* Tab switcher */}
        <div className="mb-6 flex gap-1 rounded-lg border border-gray-200 bg-white p-1" role="group" aria-label="Sign in or register">
          {(['login', 'register'] as const).map(t => (
            <button
              key={t}
              type="button"
              onClick={() => setTab(t)}
              aria-pressed={tab === t}
              className={`flex flex-1 items-center justify-center gap-1.5 rounded-md py-2 text-sm font-medium transition-colors duration-150
 ${tab === t
 ? 'bg-gray-100 text-gray-900'
 : 'text-gray-500 hover:bg-gray-50 hover:text-gray-900'
 }`}
            >
              {t === 'login' ? <><LogIn size={14} /> Sign In</> : <><UserPlus size={14} /> Register</>}
            </button>
          ))}
        </div>

        {/* Login form */}
        {tab === 'login' && (
          <form onSubmit={handleLogin} className="space-y-4">
            <div className="space-y-1.5">
              <label htmlFor="login-email" className="text-sm font-medium text-gray-700">Email</label>
              <input
                id="login-email"
                type="email"
                value={loginEmail}
                onChange={e => setLoginEmail(e.target.value)}
                className="input-field"
                placeholder="you@example.com"
                autoComplete="email"
                required
              />
            </div>
            <div className="space-y-1.5">
              <label htmlFor="login-password" className="text-sm font-medium text-gray-700">Password</label>
              <div className="relative">
                <input
                  id="login-password"
                  type={showPassword ? 'text' : 'password'}
                  value={loginPassword}
                  onChange={e => setLoginPassword(e.target.value)}
                  className="input-field pr-10"
                  placeholder="••••••••"
                  autoComplete="current-password"
                  required
                />
                <button
                  type="button"
                  onClick={() => setShowPassword(s => !s)}
                  aria-label={showPassword ? 'Hide password' : 'Show password'}
                  aria-pressed={showPassword}
                  className="absolute right-3 top-1/2 -translate-y-1/2 rounded-sm text-gray-500 hover:text-gray-700"
                >
                  {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
                </button>
              </div>
            </div>
            <button type="submit" disabled={isLoading} className="btn-primary w-full py-3 rounded-xl mt-2">
              {isLoading ? <Loader2 size={16} className="animate-spin" /> : <LogIn size={16} />}
              Sign In
            </button>
          </form>
        )}

        {/* Register form */}
        {tab === 'register' && (
          <form onSubmit={handleRegister} className="space-y-4">
            <div className="grid grid-cols-2 gap-4">
              <div className="space-y-1.5">
                <label htmlFor="reg-username" className="text-sm font-medium text-gray-700">Username</label>
                <input
                  id="reg-username"
                  autoComplete="username"
                  type="text"
                  value={regUsername}
                  onChange={e => setRegUsername(e.target.value)}
                  className="input-field"
                  placeholder="cooluser"
                  required
                />
              </div>
              <div className="space-y-1.5">
                <label htmlFor="reg-fullname" className="text-sm font-medium text-gray-700">Full Name</label>
                <input
                  id="reg-fullname"
                  autoComplete="name"
                  type="text"
                  value={regFullName}
                  onChange={e => setRegFullName(e.target.value)}
                  className="input-field"
                  placeholder="Optional"
                />
              </div>
            </div>
            <div className="space-y-1.5">
              <label htmlFor="reg-email" className="text-sm font-medium text-gray-700">Email</label>
              <input
                id="reg-email"
                autoComplete="email"
                type="email"
                value={regEmail}
                onChange={e => setRegEmail(e.target.value)}
                className="input-field"
                placeholder="you@example.com"
                required
              />
            </div>
            <div className="space-y-1.5">
              <label htmlFor="reg-password" className="text-sm font-medium text-gray-700">Password</label>
              <div className="relative">
                <input
                  id="reg-password"
                  autoComplete="new-password"
                  type={showPassword ? 'text' : 'password'}
                  value={regPassword}
                  onChange={e => setRegPassword(e.target.value)}
                  className="input-field pr-10"
                  placeholder="Min 8 characters"
                  minLength={8}
                  required
                />
                <button
                  type="button"
                  onClick={() => setShowPassword(s => !s)}
                  aria-label={showPassword ? 'Hide password' : 'Show password'}
                  aria-pressed={showPassword}
                  className="absolute right-3 top-1/2 -translate-y-1/2 rounded-sm text-gray-500 hover:text-gray-700"
                >
                  {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
                </button>
              </div>
            </div>
            <button type="submit" disabled={isLoading} className="btn-primary w-full py-3 rounded-xl mt-2">
              {isLoading ? <Loader2 size={16} className="animate-spin" /> : <UserPlus size={16} />}
              Create Account
            </button>
          </form>
        )}

        {/* Divider */}
        <div className="flex items-center gap-3 my-5">
          <div className="h-px flex-1 bg-gray-200" />
          <span className="text-xs text-gray-500">or</span>
          <div className="h-px flex-1 bg-gray-200" />
        </div>

        {/* Guest mode */}
        <button
          onClick={continueAsGuest}
          disabled={isLoading}
          className="btn-secondary w-full py-2.5 rounded-xl text-sm disabled:opacity-60"
        >
          <User size={15} />
          Continue as Guest
        </button>
        <p className="text-xs text-center text-gray-500 mt-3">
          Guest data is private to you and is deleted after 48 hours of inactivity.
        </p>
      </div>
    </div>
  )
}
