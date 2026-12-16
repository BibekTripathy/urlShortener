import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { callsTo, mkLink, mockApi } from '../test/api-mock'
import { ShortenForm } from './ShortenForm'

afterEach(() => vi.unstubAllGlobals())

const domains = { primary: { id: 1, hostname: 'sho.rt' }, items: [] }

function setup() {
  const fetchMock = mockApi({
    'GET /api/v1/domains': [200, domains],
    'POST /api/v1/links': [201, mkLink('new1')],
  })
  const onCreated = vi.fn()
  render(<MemoryRouter><ShortenForm onCreated={onCreated} /></MemoryRouter>)
  return { fetchMock, onCreated }
}

const sentBody = (fetchMock: ReturnType<typeof mockApi>) =>
  JSON.parse(callsTo(fetchMock, 'POST /api/v1/links')[0][1].body as string)

async function fillAndOpen(url = 'https://example.com/x') {
  await userEvent.type(screen.getByLabelText('Long URL'), url)
  await userEvent.click(screen.getByRole('button', { name: 'More options' }))
}

describe('ShortenForm access options', () => {
  it('offers a password field that browsers will not fill with the account password', async () => {
    setup()
    await fillAndOpen()
    const pw = screen.getByLabelText('Password')
    expect(pw).toHaveAttribute('type', 'password')
    expect(pw).toHaveAttribute('autocomplete', 'new-password')
    expect(screen.getByLabelText('Max clicks')).toHaveAttribute('placeholder', 'unlimited')
  })

  it('sends password and max_clicks when set, then clears them', async () => {
    const { fetchMock, onCreated } = setup()
    await fillAndOpen()
    await userEvent.type(screen.getByLabelText('Password'), 'open sesame')
    await userEvent.type(screen.getByLabelText('Max clicks'), '3')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1))
    expect(sentBody(fetchMock)).toEqual({
      url: 'https://example.com/x', password: 'open sesame', max_clicks: 3,
    })
    expect(screen.getByLabelText('Password')).toHaveValue('')
    expect(screen.getByLabelText('Max clicks')).toHaveValue('')
  })

  it('sends neither when left empty (unlimited, no password)', async () => {
    const { fetchMock } = setup()
    await fillAndOpen()
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(callsTo(fetchMock, 'POST /api/v1/links')).toHaveLength(1))
    expect(sentBody(fetchMock)).toEqual({ url: 'https://example.com/x' })
  })

  it.each([
    ['too short', 'abc'],
    ['one short of the minimum (7)', 'abcdefg'],
    ['too long', 'x'.repeat(129)],
  ])('rejects a password that is %s without calling the API', async (_label, pw) => {
    const { fetchMock } = setup()
    await fillAndOpen()
    await userEvent.type(screen.getByLabelText('Password'), pw)
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    expect(screen.getByRole('alert')).toHaveTextContent('Password must be 8–128 characters.')
    expect(screen.getByLabelText('Password')).toHaveAttribute('aria-invalid', 'true')
    expect(callsTo(fetchMock, 'POST /api/v1/links')).toHaveLength(0)
  })

  it('counts characters like the server (an emoji is one)', async () => {
    const { fetchMock } = setup()
    await fillAndOpen()
    await userEvent.type(screen.getByLabelText('Password'), '🔑🔑🔑🔑🔑🔑🔑🔑')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(callsTo(fetchMock, 'POST /api/v1/links')).toHaveLength(1))
    expect(sentBody(fetchMock).password).toBe('🔑🔑🔑🔑🔑🔑🔑🔑')
  })

  it('rejects 7 emoji (7 characters, although 28 UTF-16 units)', async () => {
    const { fetchMock } = setup()
    await fillAndOpen()
    await userEvent.type(screen.getByLabelText('Password'), '🔑🔑🔑🔑🔑🔑🔑')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    expect(screen.getByRole('alert')).toHaveTextContent('Password must be 8–128 characters.')
    expect(callsTo(fetchMock, 'POST /api/v1/links')).toHaveLength(0)
  })

  it('sends a password of exactly 8 characters, spaces included and not trimmed', async () => {
    const { fetchMock } = setup()
    await fillAndOpen()
    await userEvent.type(screen.getByLabelText('Password'), ' abcdef ')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(callsTo(fetchMock, 'POST /api/v1/links')).toHaveLength(1))
    expect(sentBody(fetchMock).password).toBe(' abcdef ')
  })

  it.each(['0', '1000001', '1.5', '-3', 'ten'])('rejects max clicks %j', async (value) => {
    const { fetchMock } = setup()
    await fillAndOpen()
    await userEvent.type(screen.getByLabelText('Max clicks'), value)
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Max clicks must be a whole number from 1 to 1,000,000.')
    expect(screen.getByLabelText('Max clicks')).toHaveAttribute('aria-invalid', 'true')
    expect(callsTo(fetchMock, 'POST /api/v1/links')).toHaveLength(0)
  })

  it('accepts the largest limit', async () => {
    const { fetchMock } = setup()
    await fillAndOpen()
    await userEvent.type(screen.getByLabelText('Max clicks'), '1000000')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(callsTo(fetchMock, 'POST /api/v1/links')).toHaveLength(1))
    expect(sentBody(fetchMock).max_clicks).toBe(1_000_000)
  })

  it('reopens the options to show which hidden field is wrong', async () => {
    const { fetchMock } = setup()
    await fillAndOpen()
    await userEvent.type(screen.getByLabelText('Password'), 'abc')
    await userEvent.click(screen.getByRole('button', { name: 'More options' })) // collapse
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    expect(screen.getByLabelText('Password')).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByRole('button', { name: 'More options' })).toHaveAttribute('aria-expanded', 'true')
    expect(callsTo(fetchMock, 'POST /api/v1/links')).toHaveLength(0)
  })
})

describe('ShortenForm privacy hint', () => {
  it('explains what is collected and links to the privacy page', () => {
    mockApi({ 'GET /api/v1/domains': [200, domains] })
    render(<MemoryRouter><ShortenForm onCreated={vi.fn()} /></MemoryRouter>)
    expect(screen.getByText(/We count clicks without storing IP addresses or setting cookies: only the time, referring site, device\/browser type and the/)).toBeInTheDocument()
    expect(screen.getByText('?src=').tagName).toBe('CODE')
    expect(screen.getByRole('link', { name: 'What we collect' })).toHaveAttribute('href', '/app/privacy')
  })
})
