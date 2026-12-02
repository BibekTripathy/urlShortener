import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, getLink, me, setUnauthorizedHandler } from './api'
import { mockApi, user } from './test/api-mock'

afterEach(() => {
  vi.unstubAllGlobals()
  setUnauthorizedHandler(null)
})

describe('api client', () => {
  it('me() returns null on 401 without triggering the redirect', async () => {
    mockApi()
    const handler = vi.fn()
    setUnauthorizedHandler(handler)
    await expect(me()).resolves.toBeNull()
    expect(handler).not.toHaveBeenCalled()
  })

  it('me() returns the user when logged in', async () => {
    mockApi({ 'GET /api/v1/auth/me': [200, user] })
    await expect(me()).resolves.toEqual(user)
  })

  it('calls the unauthorized handler on 401 from authenticated endpoints', async () => {
    mockApi({ 'GET /api/v1/links/abc': [401, { detail: 'not authenticated' }] })
    const handler = vi.fn()
    setUnauthorizedHandler(handler)
    await expect(getLink('abc')).rejects.toBeInstanceOf(ApiError)
    expect(handler).toHaveBeenCalledOnce()
  })

  it('falls back to a full navigation to /app/login without a handler', async () => {
    mockApi({ 'GET /api/v1/links/abc': [401, { detail: 'not authenticated' }] })
    const assign = vi.fn()
    vi.stubGlobal('location', { ...window.location, assign })
    await expect(getLink('abc')).rejects.toThrow('not authenticated')
    expect(assign).toHaveBeenCalledWith('/app/login')
  })
})
