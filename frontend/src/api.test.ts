import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, createLink, getLink, getQr, me, request, setUnauthorizedHandler } from './api'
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

  it('request() resolves null on 204', async () => {
    mockApi({ 'DELETE /api/v1/links/abc': [204, null] })
    await expect(request('/api/v1/links/abc', { method: 'DELETE' })).resolves.toBeNull()
  })

  it('uses a generic message when the error body is not JSON', async () => {
    const fn = vi.fn(async () => ({
      ok: false, status: 502, json: async () => { throw new SyntaxError('bad json') },
    } as unknown as Response))
    vi.stubGlobal('fetch', fn)
    const err = await getLink('abc').catch((e) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(502)
    expect(err.message).toBe('Request failed (502)')
  })

  it('uses a string detail as the error message', async () => {
    mockApi({ 'GET /api/v1/links/abc': [404, { detail: 'link not found' }] })
    await expect(getLink('abc')).rejects.toThrow('link not found')
  })

  it('joins array details, stripping the "Value error, " prefix', async () => {
    mockApi({ 'GET /api/v1/links/abc': [422, { detail: [
      { msg: 'Value error, bad url' }, { msg: 'field required' },
    ] }] })
    await expect(getLink('abc')).rejects.toThrow(/^bad url; field required$/)
  })

  it('sends the CSRF header and JSON content type on POST, not on GET', async () => {
    const fn = mockApi({
      'POST /api/v1/links': [200, {}], 'GET /api/v1/links/abc': [200, {}],
    })
    await createLink({ url: 'https://example.com' })
    await getLink('abc')
    const [, post] = fn.mock.calls[0] as [string, RequestInit]
    const [, get] = fn.mock.calls[1] as [string, RequestInit]
    expect(post.headers).toEqual({
      'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest',
    })
    expect(post.credentials).toBe('include')
    expect(get.headers).toEqual({})
    expect(get.credentials).toBe('include')
  })

  it('getQr() returns the image as a Blob', async () => {
    const fn = mockApi({ 'GET /api/v1/links/abc/qr': [200, new Blob(['<svg/>'])] })
    const blob = await getQr('abc', 'png', 128, 3)
    expect(blob).toBeInstanceOf(Blob)
    const [url, init] = fn.mock.calls[0] as [string, RequestInit]
    expect(url).toBe('/api/v1/links/abc/qr?format=png&size=128&domain_id=3')
    expect(init.credentials).toBe('include')
    expect(new Headers(init.headers).has('X-Requested-With')).toBe(false)
  })

  it('getQr() throws an ApiError with the detail message', async () => {
    mockApi({ 'GET /api/v1/links/abc/qr': [404, { detail: 'link not found' }] })
    const err = await getQr('abc').catch((e) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(404)
    expect(err.message).toBe('link not found')
  })

  it('getQr() 401 calls the unauthorized handler', async () => {
    mockApi({ 'GET /api/v1/links/abc/qr': [401, { detail: 'not authenticated' }] })
    const handler = vi.fn()
    setUnauthorizedHandler(handler)
    await expect(getQr('abc')).rejects.toBeInstanceOf(ApiError)
    expect(handler).toHaveBeenCalledOnce()
  })
})
