import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { callsTo, loggedIn, mkKey, renderAt } from '../../test/api-mock'

afterEach(() => vi.unstubAllGlobals())

const SECRET = 'shrt_abcd0001_' + 'x'.repeat(43)
const bodyOf = (fetchMock: ReturnType<typeof loggedIn>, key: string) =>
  JSON.parse(callsTo(fetchMock, key)[0][1].body as string)

describe('Settings → API keys', () => {
  it('lists keys with prefix, scopes and status, never a secret', async () => {
    loggedIn({
      'GET /api/v1/keys': [200, [
        mkKey(2, { name: 'ci', scopes: ['links:read', 'stats:read'], last_used_at: '2026-02-01T00:00:00Z' }),
        mkKey(1, { revoked_at: '2026-01-02T00:00:00Z' }),
        mkKey(3, { name: 'old', expires_at: '2020-01-01T00:00:00Z' }),
      ]],
    })
    renderAt('/app/settings')
    expect(await screen.findByText('ci')).toBeInTheDocument()
    expect(screen.getByText('shrt_abcd0002_…')).toBeInTheDocument()
    expect(screen.getByText('links:read, stats:read')).toBeInTheDocument()
    expect(screen.getByText('revoked')).toBeInTheDocument()
    expect(screen.getByText('expired')).toBeInTheDocument()
    // only the active key offers a revoke button
    expect(screen.getAllByRole('button', { name: /^Revoke / })).toHaveLength(1)
    expect(screen.queryByText(/shrt_[0-9a-f]{8}_x/)).not.toBeInTheDocument()
  })

  it('shows an empty state', async () => {
    loggedIn({ 'GET /api/v1/keys': [200, []] })
    renderAt('/app/settings')
    expect(await screen.findByText('No API keys yet.')).toBeInTheDocument()
  })

  it('creates a key: form → shown once → confirm clears it and adds the row', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/keys': [200, []],
      'POST /api/v1/keys': [201, { ...mkKey(1, { name: 'laptop', scopes: ['links:write'] }), key: SECRET }],
    })
    renderAt('/app/settings')
    await userEvent.click(await screen.findByRole('button', { name: 'Create key' }))

    const form = screen.getByRole('dialog', { name: 'Create API key' })
    await userEvent.type(within(form).getByLabelText('Name'), 'laptop')
    await userEvent.click(within(form).getByRole('checkbox', { name: /links:read/ })) // off
    await userEvent.click(within(form).getByRole('checkbox', { name: /links:write/ })) // on
    await userEvent.selectOptions(within(form).getByLabelText('Expires'), 'Never')
    await userEvent.click(within(form).getByRole('button', { name: 'Create key' }))

    expect(bodyOf(fetchMock, 'POST /api/v1/keys')).toEqual({
      name: 'laptop', scopes: ['links:write'], expires_in_days: null,
    })
    const reveal = await screen.findByRole('dialog', { name: 'API key created' })
    expect(within(reveal).getByTestId('new-key')).toHaveTextContent(SECRET)

    // Escape does not dismiss the one-time key
    await userEvent.keyboard('{Escape}')
    expect(screen.getByRole('dialog', { name: 'API key created' })).toBeInTheDocument()

    await userEvent.click(within(reveal).getByRole('button', { name: 'I have saved it' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(screen.getByText('laptop')).toBeInTheDocument()
    expect(screen.getByText('shrt_abcd0001_…')).toBeInTheDocument()
    expect(document.body.textContent).not.toContain(SECRET)
  })

  it('validates the form before calling the API', async () => {
    const fetchMock = loggedIn({ 'GET /api/v1/keys': [200, []] })
    renderAt('/app/settings')
    await userEvent.click(await screen.findByRole('button', { name: 'Create key' }))
    const form = screen.getByRole('dialog', { name: 'Create API key' })
    await userEvent.click(within(form).getByRole('button', { name: 'Create key' }))
    expect(await within(form).findByRole('alert')).toHaveTextContent('Give the key a name.')
    await userEvent.type(within(form).getByLabelText('Name'), 'x')
    await userEvent.click(within(form).getByRole('checkbox', { name: /links:read/ }))
    await userEvent.click(within(form).getByRole('button', { name: 'Create key' }))
    expect(await within(form).findByRole('alert')).toHaveTextContent('Choose at least one scope.')
    expect(callsTo(fetchMock, 'POST /api/v1/keys')).toHaveLength(0)
  })

  it('shows the server error when creating fails', async () => {
    loggedIn({
      'GET /api/v1/keys': [200, []],
      'POST /api/v1/keys': [409, { detail: 'too many API keys (max 25 active)' }],
    })
    renderAt('/app/settings')
    await userEvent.click(await screen.findByRole('button', { name: 'Create key' }))
    const form = screen.getByRole('dialog', { name: 'Create API key' })
    await userEvent.type(within(form).getByLabelText('Name'), 'x')
    await userEvent.click(within(form).getByRole('button', { name: 'Create key' }))
    expect(await within(form).findByRole('alert')).toHaveTextContent('too many API keys')
  })

  it('revoking asks for confirmation first', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/keys': [200, [mkKey(7, { name: 'deploy' })]],
      'DELETE /api/v1/keys/7': [204, null],
    })
    renderAt('/app/settings')
    await userEvent.click(await screen.findByRole('button', { name: 'Revoke deploy' }))
    expect(callsTo(fetchMock, 'DELETE /api/v1/keys/7')).toHaveLength(0) // nothing yet

    const dialog = screen.getByRole('dialog', { name: 'Revoke deploy' })
    await userEvent.click(within(dialog).getByRole('button', { name: 'Revoke' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(callsTo(fetchMock, 'DELETE /api/v1/keys/7')).toHaveLength(1)
    expect(screen.getByText('revoked')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Revoke deploy' })).not.toBeInTheDocument()
  })

  it('cancelling the revoke dialog keeps the key', async () => {
    const fetchMock = loggedIn({ 'GET /api/v1/keys': [200, [mkKey(7, { name: 'deploy' })]] })
    renderAt('/app/settings')
    await userEvent.click(await screen.findByRole('button', { name: 'Revoke deploy' }))
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(callsTo(fetchMock, 'DELETE /api/v1/keys/7')).toHaveLength(0)
    expect(screen.getByText('active')).toBeInTheDocument()
  })
})
