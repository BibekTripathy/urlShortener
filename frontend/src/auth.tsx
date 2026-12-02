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

  const login = useCallback(async (c: Credentials) => {
    const u = await api.login(c)
    setUser(u)
    return u
  }, [])

  const register = useCallback(async (c: Credentials) => {
    const u = await api.register(c)
    setUser(u)
    return u
  }, [])

  const logout = useCallback(async () => {
    try {
      await api.logout()
    } finally {
      setUser(null)
    }
  }, [])

  const value = useMemo(() => ({ user, login, register, logout }), [user, login, register, logout])
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
