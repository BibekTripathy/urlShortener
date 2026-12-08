import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { callsTo, mockApi, renderAt, unverifiedUser, user } from '../test/api-mock'

afterEach(() => vi.unstubAllGlobals())

const links = { 'GET /api/v1/links': [200, { items: [], total: 0 }] as [number, unknown] }

describe('verify banner', () => {
  it('shows for an unverified user and resends', async () => {
    const fetchMock = mockApi({
      'GET /api/v1/auth/me': [200, unverifiedUser], 'POST /api/v1/auth/resend-verification': [202, {}], ...links,
    })
    renderAt('/app/dashboard')
    expect(await screen.findByText(/Verify me@example.com/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Resend email' }))
    expect(await screen.findByText(/We sent a new link/)).toBeInTheDocument()
    const [[, init]] = callsTo(fetchMock, 'POST /api/v1/auth/resend-verification')
    expect(init!.headers).toMatchObject({ 'X-Requested-With': 'XMLHttpRequest' })
  })

  it('shows the rate limit message', async () => {
    mockApi({
      'GET /api/v1/auth/me': [200, unverifiedUser],
      'POST /api/v1/auth/resend-verification': [429, { detail: 'too many attempts, try again later' }],
      ...links,
    })
    renderAt('/app/dashboard')
    await userEvent.click(await screen.findByRole('button', { name: 'Resend email' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('too many attempts')
    expect(screen.getByRole('button', { name: 'Resend email' })).toBeEnabled()
  })

  it.each([
    ['a verified user', { ...user }],
    ['a deployment that does not require verification', { ...user, email_verified: false, verification_required: false }],
  ])('is hidden for %s', async (_name, me) => {
    mockApi({ 'GET /api/v1/auth/me': [200, me], ...links })
    renderAt('/app/dashboard')
    await screen.findByTestId('user-email')
    expect(screen.queryByRole('button', { name: 'Resend email' })).not.toBeInTheDocument()
  })
})
