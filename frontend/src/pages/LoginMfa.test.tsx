import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { basicUser, callsTo, mockApi, renderAt, signInFlow, user } from '../test/api-mock'

afterEach(() => vi.unstubAllGlobals())

const links = { 'GET /api/v1/links': [200, { items: [], total: 0 }] as [number, unknown] }

async function passwordStep() {
  await userEvent.type(await screen.findByLabelText('Email'), 'me@example.com')
  await userEvent.type(screen.getByLabelText('Password'), 'secret-pass')
  await userEvent.click(screen.getByRole('button', { name: 'Log in' }))
}

describe('login with two-factor authentication', () => {
  it('asks for a code, then loads the account state from /me', async () => {
    const fetchMock = mockApi({
      'POST /api/v1/auth/login': [200, { mfa_required: true }],
      ...signInFlow('POST /api/v1/auth/login/mfa', [200, basicUser], { ...user, totp_enabled: true }),
      ...links,
    })
    renderAt('/app/login')
    await passwordStep()
    expect(await screen.findByRole('heading', { name: 'Two-factor authentication' })).toBeInTheDocument()
    await userEvent.type(screen.getByLabelText('Authenticator code'), '123456')
    await userEvent.click(screen.getByRole('button', { name: 'Verify' }))
    expect(await screen.findByRole('heading', { name: /My links/ })).toBeInTheDocument()
    expect(JSON.parse(callsTo(fetchMock, 'POST /api/v1/auth/login/mfa')[0][1]!.body as string))
      .toEqual({ code: '123456' })
  })

  it('accepts a recovery code through the toggle', async () => {
    mockApi({
      'POST /api/v1/auth/login': [200, { mfa_required: true }],
      ...signInFlow('POST /api/v1/auth/login/mfa', [200, basicUser]),
      ...links,
    })
    renderAt('/app/login')
    await passwordStep()
    await userEvent.click(await screen.findByRole('button', { name: 'Use a recovery code' }))
    await userEvent.type(screen.getByLabelText('Recovery code'), 'aaaa-bbbb-cccc-dddd')
    await userEvent.click(screen.getByRole('button', { name: 'Verify' }))
    expect(await screen.findByRole('heading', { name: /My links/ })).toBeInTheDocument()
  })

  it('shows a wrong code and stays on the step', async () => {
    mockApi({
      'POST /api/v1/auth/login': [200, { mfa_required: true }],
      'POST /api/v1/auth/login/mfa': [401, { detail: 'invalid code' }],
    })
    renderAt('/app/login')
    await passwordStep()
    await userEvent.type(await screen.findByLabelText('Authenticator code'), '000000')
    await userEvent.click(screen.getByRole('button', { name: 'Verify' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Invalid code.')
    expect(screen.getByRole('button', { name: 'Verify' })).toBeEnabled()
  })

  it('returns to the password step when the pending login expired', async () => {
    mockApi({
      'POST /api/v1/auth/login': [200, { mfa_required: true }],
      'POST /api/v1/auth/login/mfa': [401, { detail: 'login expired, start again' }],
    })
    renderAt('/app/login')
    await passwordStep()
    await userEvent.type(await screen.findByLabelText('Authenticator code'), '123456')
    await userEvent.click(screen.getByRole('button', { name: 'Verify' }))
    expect(await screen.findByRole('heading', { name: 'Log in' })).toBeInTheDocument()
  })

  it('links to the forgot-password page', async () => {
    mockApi()
    renderAt('/app/login')
    expect(await screen.findByRole('link', { name: 'Forgot password?' })).toHaveAttribute('href', '/app/forgot-password')
  })
})
