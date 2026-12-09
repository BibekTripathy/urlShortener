import { screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { loggedIn, mockApi, renderAt, user } from './test/api-mock'

afterEach(() => vi.unstubAllGlobals())

const PUBLIC: [string, string][] = [
  ['/app/verify-email', 'Verify email'],
  ['/app/forgot-password', 'Forgot password'],
  ['/app/reset-password', 'Reset password'],
  ['/app/report', 'Report a link'],
]

describe('M8 routes', () => {
  it.each(PUBLIC)('%s is public', async (path, heading) => {
    mockApi()
    renderAt(path)
    expect(await screen.findByRole('heading', { name: heading })).toBeInTheDocument()
  })

  it('settings renders its sections when logged in', async () => {
    loggedIn()
    renderAt('/app/settings')
    expect(await screen.findByRole('heading', { name: 'Settings' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Security' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'API keys' })).toBeInTheDocument()
  })

  it.each(['/app/settings', '/app/admin/reports'])('%s sends a logged-out visitor to login', async (path) => {
    mockApi()
    renderAt(path)
    expect(await screen.findByRole('heading', { name: /log in/i })).toBeInTheDocument()
  })

  it('admin reports renders for a logged-in user', async () => {
    loggedIn()
    renderAt('/app/admin/reports')
    expect(await screen.findByRole('heading', { name: 'Abuse reports' })).toBeInTheDocument()
  })

  it('nav shows Settings, and Admin only for admins', async () => {
    loggedIn()
    const { unmount } = renderAt('/app/settings')
    const nav = await screen.findByRole('navigation', { name: 'Main' })
    expect(nav).toHaveTextContent('Settings')
    expect(screen.queryByRole('link', { name: 'Admin' })).not.toBeInTheDocument()
    unmount()

    mockApi({ 'GET /api/v1/auth/me': [200, { ...user, is_admin: true }] })
    renderAt('/app/settings')
    expect(await screen.findByRole('link', { name: 'Admin' })).toHaveAttribute('href', '/app/admin/reports')
  })
})
