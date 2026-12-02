import { createContext, useContext } from 'react'
import type { Credentials, User } from './api'

export interface AuthState {
  /** undefined while the initial /auth/me check is in flight, null when logged out. */
  user: User | null | undefined
  login: (c: Credentials) => Promise<User>
  register: (c: Credentials) => Promise<User>
  logout: () => Promise<void>
}

export const AuthContext = createContext<AuthState | null>(null)

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth must be used inside <AuthProvider>')
  return ctx
}
