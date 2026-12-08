import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { callsTo, mockApi, renderAt } from '../test/api-mock'

afterEach(() => vi.unstubAllGlobals())

describe('verify email page', () => {
  it('posts the token once and confirms', async () => {
    const fetchMock = mockApi({ 'POST /api/v1/auth/verify-email': [200, { verified: true }] })
    renderAt('/app/verify-email?token=abc123')
    expect(await screen.findByText('Your email address is verified.')).toBeInTheDocument()
    const calls = callsTo(fetchMock, 'POST /api/v1/auth/verify-email')
    expect(calls).toHaveLength(1)  // the token must be used exactly once
    expect(JSON.parse(calls[0][1]!.body as string)).toEqual({ token: 'abc123' })
    // The link never triggers a GET on the verify endpoint.
    expect(callsTo(fetchMock, 'GET /api/v1/auth/verify-email')).toHaveLength(0)
  })

  it('shows the server message for a bad link', async () => {
    mockApi({ 'POST /api/v1/auth/verify-email': [400, { detail: 'invalid or expired link' }] })
    renderAt('/app/verify-email?token=old')
    expect(await screen.findByRole('alert')).toHaveTextContent('invalid or expired link')
  })

  it('does not call the API without a token', async () => {
    const fetchMock = mockApi()
    renderAt('/app/verify-email')
    expect(await screen.findByRole('alert')).toHaveTextContent('missing its token')
    expect(callsTo(fetchMock, 'POST /api/v1/auth/verify-email')).toHaveLength(0)
  })
})

describe('forgot password page', () => {
  it('validates the address before calling the API', async () => {
    const fetchMock = mockApi()
    renderAt('/app/forgot-password')
    await userEvent.type(await screen.findByLabelText('Email'), 'nope')
    await userEvent.click(screen.getByRole('button', { name: 'Send reset link' }))
    expect(screen.getByText('Enter a valid email address.')).toBeInTheDocument()
    expect(callsTo(fetchMock, 'POST /api/v1/auth/forgot-password')).toHaveLength(0)
  })

  it('shows a neutral confirmation', async () => {
    const fetchMock = mockApi({ 'POST /api/v1/auth/forgot-password': [202, {}] })
    renderAt('/app/forgot-password')
    await userEvent.type(await screen.findByLabelText('Email'), 'me@example.com')
    await userEvent.click(screen.getByRole('button', { name: 'Send reset link' }))
    expect(await screen.findByRole('status')).toHaveTextContent(/If an account exists for me@example.com/)
    expect(JSON.parse(callsTo(fetchMock, 'POST /api/v1/auth/forgot-password')[0][1]!.body as string))
      .toEqual({ email: 'me@example.com' })
  })

  it('shows the rate limit message', async () => {
    mockApi({ 'POST /api/v1/auth/forgot-password': [429, { detail: 'too many attempts, try again later' }] })
    renderAt('/app/forgot-password')
    await userEvent.type(await screen.findByLabelText('Email'), 'me@example.com')
    await userEvent.click(screen.getByRole('button', { name: 'Send reset link' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('too many attempts')
  })
})

describe('reset password page', () => {
  const fill = async (a: string, b: string) => {
    await userEvent.type(await screen.findByLabelText('New password'), a)
    await userEvent.type(screen.getByLabelText('Confirm new password'), b)
    await userEvent.click(screen.getByRole('button', { name: 'Set new password' }))
  }

  it('asks for a new link when the token is missing', async () => {
    mockApi()
    renderAt('/app/reset-password')
    expect(await screen.findByRole('alert')).toHaveTextContent('missing its token')
  })

  it('checks length and confirmation locally', async () => {
    const fetchMock = mockApi()
    renderAt('/app/reset-password?token=t')
    await fill('short', 'short')
    expect(screen.getByRole('alert')).toHaveTextContent('8–128')
    expect(callsTo(fetchMock, 'POST /api/v1/auth/reset-password')).toHaveLength(0)
  })

  it('resets and points to login', async () => {
    const fetchMock = mockApi({ 'POST /api/v1/auth/reset-password': [204, null] })
    renderAt('/app/reset-password?token=tok')
    await fill('a new password', 'a new password')
    expect(await screen.findByRole('link', { name: /Log in with the new password/ })).toBeInTheDocument()
    expect(JSON.parse(callsTo(fetchMock, 'POST /api/v1/auth/reset-password')[0][1]!.body as string))
      .toEqual({ token: 'tok', password: 'a new password' })
  })

  it('shows an expired link with a way to request another', async () => {
    mockApi({ 'POST /api/v1/auth/reset-password': [400, { detail: 'invalid or expired link' }] })
    renderAt('/app/reset-password?token=old')
    await fill('a new password', 'a new password')
    expect(await screen.findByRole('alert')).toHaveTextContent('invalid or expired link')
    expect(screen.getByRole('link', { name: 'Request a new link' })).toHaveAttribute('href', '/app/forgot-password')
  })
})
