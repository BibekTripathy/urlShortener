import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { mockApi, mkKey } from '../test/api-mock'
import CreateKeyDialog from './CreateKeyDialog'

afterEach(() => vi.unstubAllGlobals())

const SECRET = 'shrt_abcd0001_' + 'y'.repeat(43)

describe('CreateKeyDialog', () => {
  it('hands the row (without the secret) to onCreated only after "I have saved it"', async () => {
    mockApi({ 'POST /api/v1/keys': [201, { ...mkKey(1), key: SECRET }] })
    const onCreated = vi.fn()
    const onClose = vi.fn()
    render(<CreateKeyDialog onClose={onClose} onCreated={onCreated} />)

    await userEvent.type(screen.getByLabelText('Name'), 'ci')
    await userEvent.click(screen.getByRole('button', { name: 'Create key' }))
    const reveal = await screen.findByRole('dialog', { name: 'API key created' })
    expect(onCreated).not.toHaveBeenCalled()

    await userEvent.click(within(reveal).getByRole('button', { name: 'I have saved it' }))
    expect(onCreated).toHaveBeenCalledOnce()
    expect(onCreated.mock.calls[0][0]).not.toHaveProperty('key')
    expect(JSON.stringify(onCreated.mock.calls[0][0])).not.toContain(SECRET)
    expect(onClose).not.toHaveBeenCalled()
  })

  it('Cancel and Escape close the form step', async () => {
    mockApi()
    const onClose = vi.fn()
    render(<CreateKeyDialog onClose={onClose} onCreated={vi.fn()} />)
    await userEvent.keyboard('{Escape}')
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(onClose).toHaveBeenCalledTimes(2)
  })

  it('defaults to read-only access and a 90 day expiry', () => {
    mockApi()
    render(<CreateKeyDialog onClose={vi.fn()} onCreated={vi.fn()} />)
    expect(screen.getByRole('checkbox', { name: /links:read/ })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: /links:write/ })).not.toBeChecked()
    expect(screen.getByRole('checkbox', { name: /stats:read/ })).not.toBeChecked()
    expect(screen.getByLabelText('Expires')).toHaveValue('90')
  })
})
