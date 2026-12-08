import { createContext, useContext } from 'react'
import type { Credentials, User } from './api'

export interface AuthState {
  /** undefined while the initial /auth/me check is in flight, null when logged out. */
  user: User | null | undefined
  /** Resolves to the user, or null when the account has 2FA and `loginMfa` must follow. */
  login: (c: Credentials) => Promise<User | null>
  loginMfa: (code: string) => Promise<User | null>
  register: (c: Credentials) => Promise<User | null>
  logout: () => Promise<void>
  /** Re-read /auth/me (after verifying the email or changing 2FA). */
  refresh: () => Promise<void>
}

export const AuthContext = createContext<AuthState | null>(null)

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth must be used inside <AuthProvider>')
  return ctx
}
