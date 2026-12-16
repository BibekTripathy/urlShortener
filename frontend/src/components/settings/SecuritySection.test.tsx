import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { callsTo, mockApi, renderAt, user } from '../../test/api-mock'

afterEach(() => vi.unstubAllGlobals())

const body = (call: [unknown, RequestInit?]) => JSON.parse(call[1]!.body as string)

describe('settings → change password', () => {
  const fill = async (cur: string, next: string, confirm: string) => {
    await userEvent.type(await screen.findByLabelText('Current password'), cur)
    await userEvent.type(screen.getByLabelText('New password'), next)
    await userEvent.type(screen.getByLabelText('Confirm new password'), confirm)
    await userEvent.click(screen.getByRole('button', { name: 'Change password' }))
  }

  it('checks the new password locally', async () => {
    const fetchMock = mockApi({ 'GET /api/v1/auth/me': [200, user] })
    renderAt('/app/settings')
    await fill('old password', 'short', 'short')
    expect(screen.getByRole('alert')).toHaveTextContent('8–128')
    await userEvent.clear(screen.getByLabelText('New password'))
    await userEvent.type(screen.getByLabelText('New password'), 'long enough now')
    await userEvent.click(screen.getByRole('button', { name: 'Change password' }))
    expect(screen.getByRole('alert')).toHaveTextContent('do not match')
    expect(callsTo(fetchMock, 'POST /api/v1/auth/change-password')).toHaveLength(0)
  })

  it('changes it and clears the form', async () => {
    const fetchMock = mockApi({
      'GET /api/v1/auth/me': [200, user],
      'POST /api/v1/auth/change-password': [200, { id: 1, email: user.email, created_at: user.created_at }],
    })
    renderAt('/app/settings')
    await fill('old password', 'a new password', 'a new password')
    expect(await screen.findByText(/Password changed/)).toBeInTheDocument()
    expect(body(callsTo(fetchMock, 'POST /api/v1/auth/change-password')[0] as never))
      .toEqual({ current_password: 'old password', new_password: 'a new password' })
    expect(screen.getByLabelText('Current password')).toHaveValue('')
  })

  it('shows a wrong current password without logging out', async () => {
    mockApi({
      'GET /api/v1/auth/me': [200, user],
      'POST /api/v1/auth/change-password': [403, { detail: 'current password is incorrect' }],
    })
    renderAt('/app/settings')
    await fill('wrong password', 'a new password', 'a new password')
    expect(await screen.findByRole('alert')).toHaveTextContent('current password is incorrect')
    expect(screen.getByRole('heading', { name: 'Security' })).toBeInTheDocument()
  })
})

describe('settings → two-factor authentication', () => {
  it('walks setup → confirm → recovery codes shown once', async () => {
    let enabled = false
    const codes = ['aaaa-bbbb-cccc-dddd', 'eeee-ffff-0000-1111']
    const fetchMock = mockApi({
      'GET /api/v1/auth/me': () => [200, { ...user, totp_enabled: enabled }],
      'POST /api/v1/auth/2fa/setup': [200, {
        secret: 'JBSWY3DPEHPK3PXP', otpauth_uri: 'otpauth://totp/x',
        qr_data_uri: 'data:image/svg+xml;base64,AAAA',
      }],
      'POST /api/v1/auth/2fa/enable': () => { enabled = true; return [200, { recovery_codes: codes }] },
    })
    renderAt('/app/settings')
    await userEvent.click(await screen.findByRole('button', { name: 'Set up' }))
    expect(await screen.findByAltText('QR code for your authenticator app'))
      .toHaveAttribute('src', 'data:image/svg+xml;base64,AAAA')
    expect(screen.getByText('JBSWY3DPEHPK3PXP')).toBeInTheDocument()
    await userEvent.type(screen.getByLabelText('Code'), '123456')
    await userEvent.click(screen.getByRole('button', { name: 'Turn on' }))
    const list = await screen.findByRole('list', { name: 'Recovery codes' })
    expect(within(list).getAllByRole('listitem').map((li) => li.textContent)).toEqual(codes)
    expect(body(callsTo(fetchMock, 'POST /api/v1/auth/2fa/enable')[0] as never)).toEqual({ code: '123456' })
    await userEvent.click(screen.getByRole('button', { name: 'I have saved them' }))
    expect(screen.queryByRole('list', { name: 'Recovery codes' })).not.toBeInTheDocument()
    expect(await screen.findByText(/Two-factor authentication is/)).toHaveTextContent('on')
  })

  it('keeps 2FA off and shows the error on a wrong code', async () => {
    mockApi({
      'GET /api/v1/auth/me': [200, user],
      'POST /api/v1/auth/2fa/setup': [200, { secret: 'S', otpauth_uri: 'u', qr_data_uri: 'data:,' }],
      'POST /api/v1/auth/2fa/enable': [400, { detail: 'invalid code' }],
    })
    renderAt('/app/settings')
    await userEvent.click(await screen.findByRole('button', { name: 'Set up' }))
    await userEvent.type(await screen.findByLabelText('Code'), '000000')
    await userEvent.click(screen.getByRole('button', { name: 'Turn on' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('invalid code')
    expect(screen.queryByRole('list', { name: 'Recovery codes' })).not.toBeInTheDocument()
  })

  it('turns 2FA off with password and code', async () => {
    let enabled = true
    const fetchMock = mockApi({
      'GET /api/v1/auth/me': () => [200, { ...user, totp_enabled: enabled }],
      'POST /api/v1/auth/2fa/disable': () => { enabled = false; return [204, null] },
    })
    renderAt('/app/settings')
    await userEvent.click(await screen.findByRole('button', { name: 'Turn off…' }))
    await userEvent.type(screen.getByLabelText('Password'), 'my password')
    await userEvent.type(screen.getByLabelText('Code'), '654321')
    await userEvent.click(screen.getByRole('button', { name: 'Turn off' }))
    expect(await screen.findByRole('button', { name: 'Set up' })).toBeInTheDocument()
    expect(body(callsTo(fetchMock, 'POST /api/v1/auth/2fa/disable')[0] as never))
      .toEqual({ password: 'my password', code: '654321' })
  })

  it('shows a wrong password or code on disable', async () => {
    mockApi({
      'GET /api/v1/auth/me': [200, { ...user, totp_enabled: true }],
      'POST /api/v1/auth/2fa/disable': [403, { detail: 'password or code is incorrect' }],
    })
    renderAt('/app/settings')
    await userEvent.click(await screen.findByRole('button', { name: 'Turn off…' }))
    await userEvent.type(screen.getByLabelText('Password'), 'x')
    await userEvent.type(screen.getByLabelText('Code'), '1')
    await userEvent.click(screen.getByRole('button', { name: 'Turn off' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('password or code is incorrect')
  })
})

describe('settings → log out everywhere', () => {
  const URL = 'POST /api/v1/auth/sessions/revoke-all'

  it('calls the API and confirms', async () => {
    const fetchMock = mockApi({ 'GET /api/v1/auth/me': [200, user], [URL]: [204, null] })
    renderAt('/app/settings')
    expect(await screen.findByText(/Signs out every other browser session/)).toBeInTheDocument()
    expect(screen.getByText((_, el) =>
      el?.tagName === 'P' && /API keys are not revoked/.test(el.textContent ?? ''))).toBeInTheDocument()
    const link = screen.getByRole('link', { name: 'API keys' })
    expect(link).toHaveAttribute('href', '#api-keys-heading')
    await userEvent.click(screen.getByRole('button', { name: 'Log out everywhere' }))
    expect(await screen.findByText('Other browser sessions were logged out. API keys still work.')).toBeInTheDocument()
    expect(callsTo(fetchMock, URL)).toHaveLength(1)
    expect(screen.getByRole('heading', { name: 'Security' })).toBeInTheDocument()
  })

  it('shows the error and stays on the page', async () => {
    mockApi({ 'GET /api/v1/auth/me': [200, user], [URL]: [429, { detail: 'too many attempts' }] })
    renderAt('/app/settings')
    await userEvent.click(await screen.findByRole('button', { name: 'Log out everywhere' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('too many attempts')
    expect(screen.queryByText('Other browser sessions were logged out. API keys still work.')).not.toBeInTheDocument()
  })
})
