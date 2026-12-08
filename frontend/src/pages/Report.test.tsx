import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { callsTo, mockApi, renderAt } from '../test/api-mock'

afterEach(() => vi.unstubAllGlobals())

const POST = 'POST /api/v1/reports'

describe('report page', () => {
  it('prefills the short link from ?url= and submits the report', async () => {
    const fn = mockApi({ [POST]: [202, {}] })
    const user = userEvent.setup()
    renderAt('/app/report?url=' + encodeURIComponent('http://sho.rt/abc'))
    expect(await screen.findByLabelText('Short link')).toHaveValue('http://sho.rt/abc')

    await user.selectOptions(screen.getByLabelText('What is wrong with it?'), 'malware')
    await user.type(screen.getByLabelText('Details (optional)'), 'drops an exe')
    await user.click(screen.getByRole('button', { name: 'Send report' }))

    expect(await screen.findByText('Thanks, we will review it.')).toBeInTheDocument()
    const [, init] = callsTo(fn, POST)[0]
    expect(JSON.parse((init as RequestInit).body as string)).toEqual({
      short_url: 'http://sho.rt/abc', category: 'malware', details: 'drops an exe',
      reporter_email: null, website: '',
    })
  })

  it('counts the details and caps them at 1000 characters', async () => {
    mockApi()
    const user = userEvent.setup()
    renderAt('/app/report')
    const box = await screen.findByLabelText('Details (optional)')
    expect(box).toHaveAttribute('maxlength', '1000')
    await user.type(box, 'abc')
    expect(screen.getByText('3/1000')).toBeInTheDocument()
  })

  it('has a honeypot people cannot reach, and sends it empty', async () => {
    mockApi()
    renderAt('/app/report')
    const heading = await screen.findByRole('heading', { name: 'Report a link' })
    const hp = heading.closest('section')!.querySelector('input[name="website"]') as HTMLInputElement
    expect(hp).toHaveAttribute('tabindex', '-1')
    expect(hp.closest('[aria-hidden="true"]')).not.toBeNull()
    expect(hp).toHaveValue('')
  })

  it('shows a friendly message when rate limited', async () => {
    mockApi({ [POST]: [429, { detail: 'too many reports; try again later' }] })
    const user = userEvent.setup()
    renderAt('/app/report?url=http://sho.rt/abc')
    await user.click(await screen.findByRole('button', { name: 'Send report' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/too many reports/i)
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send report' })).toBeEnabled())
  })
})
