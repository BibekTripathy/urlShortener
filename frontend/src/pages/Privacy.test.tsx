import { screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { loggedIn, mockApi, renderAt } from '../test/api-mock'

afterEach(() => vi.unstubAllGlobals())

async function checkPage() {
  expect(await screen.findByRole('heading', { level: 1, name: 'Privacy: what shrt collects' })).toBeInTheDocument()
  expect(screen.getByText(/We do not store the visitor's IP address and set no cookies\./)).toBeInTheDocument()
  expect(screen.getByText('shrt_session')).toBeInTheDocument()
  expect(screen.getByText(/Our host, Vercel, keeps its own request logs/)).toBeInTheDocument()
  expect(screen.getByRole('heading', { level: 2, name: 'IP addresses' })).toBeInTheDocument()
  expect(screen.getByRole('heading', { level: 2, name: 'Cookies and storage' })).toBeInTheDocument()
  expect(screen.getByText(/for IPv6, its \/64 network/)).toBeInTheDocument()
}

describe('privacy page', () => {
  it('renders logged out, with a footer link', async () => {
    mockApi()
    renderAt('/app/privacy')
    await checkPage()
    const foot = within(screen.getByRole('contentinfo'))
    expect(foot.getByRole('link', { name: 'Privacy' })).toHaveAttribute('href', '/app/privacy')
    expect(foot.getByRole('link', { name: 'API' })).toHaveAttribute('href', '/docs')
  })

  it('renders logged in, with a sidebar link', async () => {
    loggedIn()
    renderAt('/app/privacy')
    await checkPage()
    const side = within(screen.getByRole('complementary'))
    expect(side.getByRole('link', { name: 'Privacy' })).toHaveAttribute('href', '/app/privacy')
    expect(side.getByRole('link', { name: 'API docs' })).toHaveAttribute('href', '/docs')
  })
})
