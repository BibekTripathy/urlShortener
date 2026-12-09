import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { basicUser, callsTo, loggedIn, mockApi, renderAt, signInFlow, user } from './test/api-mock'
import { validateLogin, validateRegister } from './validation'

afterEach(() => vi.unstubAllGlobals())

const dashboardRoutes = { 'GET /api/v1/links': [200, { items: [], total: 0 }] as [number, unknown] }

describe('validation', () => {
  it('validates login input', () => {
    expect(validateLogin('', '')).toEqual({ email: 'Email is required.', password: 'Password is required.' })
    expect(validateLogin('nope', 'x').email).toBe('Enter a valid email address.')
    expect(validateLogin('a@b.co', 'x')).toEqual({})
  })
  it('validates register input', () => {
    expect(validateRegister('a@b.co', 'short', 'short').password).toMatch(/8–128/)
    expect(validateRegister('a@b.co', 'x'.repeat(129), 'x'.repeat(129)).password).toMatch(/8–128/)
    expect(validateRegister('a@b.co', 'longenough', 'different').confirm).toBe('Passwords do not match.')
    expect(validateRegister('a@b.co', 'longenough', 'longenough')).toEqual({})
  })
})

describe('header / sidebar', () => {
  it('shows login/register links when logged out', async () => {
    mockApi()
    renderAt()
    const nav = await screen.findByRole('navigation', { name: 'Account' })
    expect(within(nav).getByRole('link', { name: 'Log in' })).toHaveAttribute('href', '/app/login')
    expect(within(nav).getByRole('link', { name: 'Register' })).toHaveAttribute('href', '/app/register')
    expect(screen.queryByRole('button', { name: 'Log out' })).not.toBeInTheDocument()
  })

  it('shows the email and a logout button when logged in', async () => {
    const fetchMock = loggedIn({ ...dashboardRoutes, 'POST /api/v1/auth/logout': [204, null] })
    renderAt('/app/dashboard')
    expect(await screen.findByTestId('user-email')).toHaveTextContent(user.email)
    expect(screen.queryByRole('link', { name: 'Register' })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Log out' }))
    expect(await screen.findByText('You have been logged out.')).toBeInTheDocument()
    const nav = screen.getByRole('navigation', { name: 'Account' })
    expect(within(nav).getByRole('link', { name: 'Register' })).toBeInTheDocument()
    const [[, init]] = callsTo(fetchMock, 'POST /api/v1/auth/logout')
    expect(init.headers).toMatchObject({ 'X-Requested-With': 'XMLHttpRequest' })
    expect(init.credentials).toBe('include')
  })
})

describe('login page', () => {
  it('shows validation errors and does not call the API', async () => {
    const fetchMock = mockApi()
    renderAt('/app/login')
    await userEvent.click(await screen.findByRole('button', { name: 'Log in' }))
    expect(screen.getByText('Email is required.')).toBeInTheDocument()
    expect(screen.getByText('Password is required.')).toBeInTheDocument()
    await userEvent.type(screen.getByLabelText('Email'), 'not-an-email')
    await userEvent.click(screen.getByRole('button', { name: 'Log in' }))
    expect(screen.getByText('Enter a valid email address.')).toBeInTheDocument()
    expect(callsTo(fetchMock, 'POST /api/v1/auth/login')).toHaveLength(0)
  })

  it('shows a clear message on wrong credentials and stays on the page', async () => {
    mockApi({ 'POST /api/v1/auth/login': [401, { detail: 'invalid email or password' }] })
    renderAt('/app/login')
    await userEvent.type(await screen.findByLabelText('Email'), 'me@example.com')
    await userEvent.type(screen.getByLabelText('Password'), 'wrongpass')
    await userEvent.click(screen.getByRole('button', { name: 'Log in' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Invalid email or password.')
    expect(screen.getByRole('heading', { name: 'Log in' })).toBeInTheDocument()
  })

  it('shows rate-limit errors from the API', async () => {
    mockApi({ 'POST /api/v1/auth/login': [429, { detail: 'too many attempts, try again later' }] })
    renderAt('/app/login')
    await userEvent.type(await screen.findByLabelText('Email'), 'me@example.com')
    await userEvent.type(screen.getByLabelText('Password'), 'whatever1')
    await userEvent.click(screen.getByRole('button', { name: 'Log in' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('too many attempts')
  })

  it('logs in, redirects to the dashboard and updates the header', async () => {
    const fetchMock = mockApi({
      ...signInFlow('POST /api/v1/auth/login', [200, basicUser]), ...dashboardRoutes,
    })
    renderAt('/app/login')
    await userEvent.type(await screen.findByLabelText('Email'), '  me@example.com ')
    await userEvent.type(screen.getByLabelText('Password'), 'secret-pass')
    await userEvent.click(screen.getByRole('button', { name: 'Log in' }))
    expect(await screen.findByText(`Logged in as ${user.email}.`)).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: /My links/ })).toBeInTheDocument()
    expect(screen.getByTestId('user-email')).toHaveTextContent(user.email)
    const [[, init]] = callsTo(fetchMock, 'POST /api/v1/auth/login')
    expect(JSON.parse(init.body as string)).toEqual({ email: 'me@example.com', password: 'secret-pass' })
    expect(init.credentials).toBe('include')
  })

  it('redirects an already logged-in user to the dashboard', async () => {
    loggedIn(dashboardRoutes)
    renderAt('/app/login')
    expect(await screen.findByRole('heading', { name: /My links/ })).toBeInTheDocument()
  })
})

describe('register page', () => {
  it('validates password length and confirmation', async () => {
    const fetchMock = mockApi()
    renderAt('/app/register')
    await userEvent.type(await screen.findByLabelText('Email'), 'new@example.com')
    await userEvent.type(screen.getByLabelText('Password'), 'short')
    await userEvent.type(screen.getByLabelText('Confirm password'), 'other')
    await userEvent.click(screen.getByRole('button', { name: 'Create account' }))
    expect(screen.getByText('Password must be 8–128 characters.')).toBeInTheDocument()
    expect(screen.getByText('Passwords do not match.')).toBeInTheDocument()
    expect(callsTo(fetchMock, 'POST /api/v1/auth/register')).toHaveLength(0)
  })

  it('shows a message when the email is taken', async () => {
    mockApi({ 'POST /api/v1/auth/register': [409, { detail: 'email already registered' }] })
    renderAt('/app/register')
    await userEvent.type(await screen.findByLabelText('Email'), 'me@example.com')
    await userEvent.type(screen.getByLabelText('Password'), 'longenough')
    await userEvent.type(screen.getByLabelText('Confirm password'), 'longenough')
    await userEvent.click(screen.getByRole('button', { name: 'Create account' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('An account with this email already exists.')
  })

  it('registers and lands on the dashboard', async () => {
    const fetchMock = mockApi({
      ...signInFlow('POST /api/v1/auth/register', [201, basicUser]), ...dashboardRoutes,
    })
    renderAt('/app/register')
    await userEvent.type(await screen.findByLabelText('Email'), 'me@example.com')
    await userEvent.type(screen.getByLabelText('Password'), 'longenough')
    await userEvent.type(screen.getByLabelText('Confirm password'), 'longenough')
    await userEvent.click(screen.getByRole('button', { name: 'Create account' }))
    expect(await screen.findByText(/Account created/)).toBeInTheDocument()
    await waitFor(() => expect(callsTo(fetchMock, 'GET /api/v1/links')).toHaveLength(1))
    const [[, init]] = callsTo(fetchMock, 'POST /api/v1/auth/register')
    expect(init.headers).toMatchObject({ 'X-Requested-With': 'XMLHttpRequest' })
  })
})
