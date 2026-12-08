import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { useLocation, useNavigate } from 'react-router'
import * as api from './api'
import type { Credentials, User } from './api'
import { AuthContext } from './useAuth'

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null | undefined>(undefined)
  const navigate = useNavigate()
  const location = useLocation()

  useEffect(() => {
    let live = true
    api.me().then((u) => live && setUser(u), () => live && setUser(null))
    return () => { live = false }
  }, [])

  // Any authenticated call that returns 401 means the session is gone: drop it and
  // send the user to the login page, remembering where they were.
  useEffect(() => {
    api.setUnauthorizedHandler(() => {
      setUser(null)
      if (location.pathname !== '/app/login') {
        navigate('/app/login', { replace: true, state: { from: location.pathname, expired: true } })
      }
    })
    return () => api.setUnauthorizedHandler(null)
  }, [navigate, location.pathname])

  // Login, register and the MFA step return only the identity; the account flags (verified,
  // 2FA, admin) live on /me, so every successful sign-in ends with a refresh from there.
  const refresh = useCallback(async () => {
    setUser(await api.me())
  }, [])

  const signedIn = useCallback(async () => {
    const u = await api.me()
    setUser(u)
    return u
  }, [])

  const login = useCallback(async (c: Credentials) => {
    const res = await api.login(c)
    return 'mfa_required' in res ? null : signedIn()
  }, [signedIn])

  const loginMfa = useCallback(async (code: string) => {
    await api.loginMfa(code)
    return signedIn()
  }, [signedIn])

  const register = useCallback(async (c: Credentials) => {
    await api.register(c)
    return signedIn()
  }, [signedIn])

  const logout = useCallback(async () => {
    try {
      await api.logout()
    } finally {
      setUser(null)
    }
  }, [])

  const value = useMemo(
    () => ({ user, login, loginMfa, register, logout, refresh }),
    [user, login, loginMfa, register, logout, refresh],
  )
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
