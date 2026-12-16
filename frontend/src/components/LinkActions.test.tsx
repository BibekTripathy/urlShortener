import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { callsTo, loggedIn, mkLink, renderAt } from '../test/api-mock'

afterEach(() => vi.unstubAllGlobals())

const linksRegion = () => screen.getByRole('region', { name: 'Links' })
const bodyOf = (fetchMock: ReturnType<typeof loggedIn>, key: string, i = 0) =>
  JSON.parse(callsTo(fetchMock, key)[i][1].body as string)

const openMenu = (code: string) =>
  userEvent.click(screen.getByRole('button', { name: `More actions for ${code}` }))

const emptyStats = {
  code: 'abc', days: 7, total: 0, bots: 0, by_day: [],
  referrers: [], devices: [], browsers: [], os: [], sources: [],
}

describe('dashboard edit / delete', () => {
  const twoLinks = () => ({
    'GET /api/v1/links': [200, { items: [mkLink('aaa'), mkLink('bbb')], total: 2 }] as [number, unknown],
  })

  it('edit dialog submits a PATCH and updates the row', async () => {
    const fetchMock = loggedIn({
      ...twoLinks(),
      'PATCH /api/v1/links/aaa': (_url, init) => {
        const body = JSON.parse(init.body as string)
        return [200, mkLink('aaa', { url: body.url })]
      },
    })
    renderAt('/app/dashboard')
    await screen.findByText('sho.rt/aaa')
    await openMenu('aaa')
    await userEvent.click(screen.getByRole('menuitem', { name: 'Edit aaa' }))

    const dialog = screen.getByRole('dialog', { name: 'Edit aaa' })
    const input = within(dialog).getByLabelText('Destination URL')
    expect(input).toHaveValue('https://example.com/aaa')
    await userEvent.clear(input)
    await userEvent.type(input, 'https://new.example/path')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(within(linksRegion()).getByText('https://new.example/path')).toBeInTheDocument()
    expect(within(linksRegion()).getByText('https://example.com/bbb')).toBeInTheDocument()

    const [[url, init]] = callsTo(fetchMock, 'PATCH /api/v1/links/aaa')
    expect(url).toBe('/api/v1/links/aaa')
    expect((init.headers as Record<string, string>)['X-Requested-With']).toBe('XMLHttpRequest')
    // only the changed field is sent; the code is never part of the body
    expect(bodyOf(fetchMock, 'PATCH /api/v1/links/aaa')).toEqual({ url: 'https://new.example/path' })
  })

  it('can set and clear an expiry', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/links': [200, { items: [mkLink('aaa')], total: 1 }],
      'PATCH /api/v1/links/aaa': (_url, init) =>
        [200, mkLink('aaa', JSON.parse(init.body as string))],
    })
    renderAt('/app/dashboard')
    await screen.findByText('sho.rt/aaa')
    await openMenu('aaa')
    await userEvent.click(screen.getByRole('menuitem', { name: 'Edit aaa' }))
    let dialog = screen.getByRole('dialog', { name: 'Edit aaa' })
    expect(within(dialog).getByLabelText('Never expires')).toBeChecked()
    await userEvent.click(within(dialog).getByLabelText('Never expires'))
    const when = new Date(Date.now() + 5 * 86400000)
    const pad = (n: number) => String(n).padStart(2, '0')
    const local = `${when.getFullYear()}-${pad(when.getMonth() + 1)}-${pad(when.getDate())}T10:30`
    await userEvent.type(within(dialog).getByLabelText('Expires at'), local)
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(bodyOf(fetchMock, 'PATCH /api/v1/links/aaa')).toEqual({
      expires_at: new Date(local).toISOString(),
    })

    // reopen: the stored expiry is shown; "never expires" sends explicit null
    await openMenu('aaa')
    await userEvent.click(screen.getByRole('menuitem', { name: 'Edit aaa' }))
    dialog = screen.getByRole('dialog', { name: 'Edit aaa' })
    expect(within(dialog).getByLabelText('Expires at')).toHaveValue(local)
    await userEvent.click(within(dialog).getByLabelText('Never expires'))
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(callsTo(fetchMock, 'PATCH /api/v1/links/aaa')).toHaveLength(2))
    expect(bodyOf(fetchMock, 'PATCH /api/v1/links/aaa', 1)).toEqual({ expires_at: null })
  })

  it('shows a server validation error and keeps the dialog open', async () => {
    loggedIn({
      ...twoLinks(),
      'PATCH /api/v1/links/aaa': [422, { detail: 'cannot shorten links to this service' }],
    })
    renderAt('/app/dashboard')
    await screen.findByText('sho.rt/aaa')
    await openMenu('aaa')
    await userEvent.click(screen.getByRole('menuitem', { name: 'Edit aaa' }))
    const dialog = screen.getByRole('dialog', { name: 'Edit aaa' })
    const input = within(dialog).getByLabelText('Destination URL')
    await userEvent.clear(input)
    await userEvent.type(input, 'https://sho.rt/xyz')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('cannot shorten links')
    expect(within(linksRegion()).getByText('https://example.com/aaa')).toBeInTheDocument()
  })

  it('rejects a non-http URL without calling the API', async () => {
    const fetchMock = loggedIn(twoLinks())
    renderAt('/app/dashboard')
    await screen.findByText('sho.rt/aaa')
    await openMenu('aaa')
    await userEvent.click(screen.getByRole('menuitem', { name: 'Edit aaa' }))
    const dialog = screen.getByRole('dialog', { name: 'Edit aaa' })
    const input = within(dialog).getByLabelText('Destination URL')
    await userEvent.clear(input)
    await userEvent.type(input, 'ftp://x')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save' }))
    expect(within(dialog).getByRole('alert')).toHaveTextContent('http(s)')
    expect(callsTo(fetchMock, 'PATCH /api/v1/links/aaa')).toHaveLength(0)
  })

  it('cancelling the edit dialog sends nothing', async () => {
    const fetchMock = loggedIn(twoLinks())
    renderAt('/app/dashboard')
    await screen.findByText('sho.rt/aaa')
    await openMenu('aaa')
    await userEvent.click(screen.getByRole('menuitem', { name: 'Edit aaa' }))
    const dialog = screen.getByRole('dialog', { name: 'Edit aaa' })
    await userEvent.type(within(dialog).getByLabelText('Destination URL'), 'zzz')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(callsTo(fetchMock, 'PATCH /api/v1/links/aaa')).toHaveLength(0)
    expect(within(linksRegion()).getByText('https://example.com/aaa')).toBeInTheDocument()
  })

  it('delete confirm calls DELETE and removes the row', async () => {
    const fetchMock = loggedIn({ ...twoLinks(), 'DELETE /api/v1/links/aaa': [204, null] })
    renderAt('/app/dashboard')
    await screen.findByText('sho.rt/aaa')
    await openMenu('aaa')
    await userEvent.click(screen.getByRole('menuitem', { name: 'Delete aaa' }))
    const dialog = screen.getByRole('dialog', { name: 'Delete aaa' })
    expect(dialog).toHaveTextContent('Delete sho.rt/aaa?')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))

    await waitFor(() => expect(screen.queryByText('sho.rt/aaa')).not.toBeInTheDocument())
    expect(screen.getByText('sho.rt/bbb')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'My links (1)' })).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Deleted aaa.')
    const [[, init]] = callsTo(fetchMock, 'DELETE /api/v1/links/aaa')
    expect((init.headers as Record<string, string>)['X-Requested-With']).toBe('XMLHttpRequest')
  })

  it('cancelling the delete confirm does nothing', async () => {
    const fetchMock = loggedIn({ ...twoLinks(), 'DELETE /api/v1/links/aaa': [204, null] })
    renderAt('/app/dashboard')
    await screen.findByText('sho.rt/aaa')
    await openMenu('aaa')
    await userEvent.click(screen.getByRole('menuitem', { name: 'Delete aaa' }))
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(callsTo(fetchMock, 'DELETE /api/v1/links/aaa')).toHaveLength(0)
    expect(screen.getByText('sho.rt/aaa')).toBeInTheDocument()
  })

  it('Escape closes the delete confirm', async () => {
    const fetchMock = loggedIn({ ...twoLinks(), 'DELETE /api/v1/links/aaa': [204, null] })
    renderAt('/app/dashboard')
    await screen.findByText('sho.rt/aaa')
    await openMenu('aaa')
    await userEvent.click(screen.getByRole('menuitem', { name: 'Delete aaa' }))
    await userEvent.keyboard('{Escape}')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(callsTo(fetchMock, 'DELETE /api/v1/links/aaa')).toHaveLength(0)
  })

  describe('actions menu', () => {
    const setup = async () => {
      loggedIn(twoLinks())
      renderAt('/app/dashboard')
      await screen.findByText('sho.rt/aaa')
      return screen.getByRole('button', { name: 'More actions for aaa' })
    }

    it('opens a menu with QR, Edit and Delete, and toggles aria-expanded', async () => {
      const trigger = await setup()
      expect(trigger).toHaveAttribute('aria-haspopup', 'menu')
      expect(trigger).toHaveAttribute('aria-expanded', 'false')
      expect(screen.queryByRole('menu')).not.toBeInTheDocument()
      await userEvent.click(trigger)
      expect(trigger).toHaveAttribute('aria-expanded', 'true')
      const menu = within(screen.getByRole('menu'))
      expect(menu.getAllByRole('menuitem').map((i) => i.textContent)).toEqual(['QR code', 'Edit', 'Delete'])
      expect(screen.getAllByRole('link', { name: 'Stats for aaa' })).toHaveLength(1)
      await userEvent.click(trigger)
      expect(trigger).toHaveAttribute('aria-expanded', 'false')
      expect(screen.queryByRole('menu')).not.toBeInTheDocument()
    })

    it('Escape closes the menu and returns focus to the button', async () => {
      const trigger = await setup()
      await userEvent.click(trigger)
      expect(within(screen.getByRole('menu')).getByRole('menuitem', { name: 'QR code for aaa' })).toHaveFocus()
      await userEvent.keyboard('{ArrowDown}')
      expect(screen.getByRole('menuitem', { name: 'Edit aaa' })).toHaveFocus()
      await userEvent.keyboard('{Escape}')
      expect(screen.queryByRole('menu')).not.toBeInTheDocument()
      expect(trigger).toHaveFocus()
    })

    it('choosing Edit closes the menu and opens the dialog', async () => {
      const trigger = await setup()
      await userEvent.click(trigger)
      await userEvent.click(screen.getByRole('menuitem', { name: 'Edit aaa' }))
      expect(screen.queryByRole('menu')).not.toBeInTheDocument()
      expect(screen.getByRole('dialog', { name: 'Edit aaa' })).toBeInTheDocument()
    })

    it('an outside click closes the menu', async () => {
      const trigger = await setup()
      await userEvent.click(trigger)
      expect(screen.getByRole('menu')).toBeInTheDocument()
      await userEvent.click(screen.getByRole('heading', { name: /My links/ }))
      expect(screen.queryByRole('menu')).not.toBeInTheDocument()
      expect(trigger).toHaveAttribute('aria-expanded', 'false')
    })
  })
})

describe('stats page edit / delete', () => {
  const statsRoutes = () => ({
    'GET /api/v1/links/abc': [200, mkLink('abc')] as [number, unknown],
    'GET /api/v1/links/abc/stats': [200, emptyStats] as [number, unknown],
    'GET /api/v1/links/abc/qr': [200, new Blob(['<svg/>'])] as [number, unknown],
  })

  it('edits the link from the stats page', async () => {
    const fetchMock = loggedIn({
      ...statsRoutes(),
      'PATCH /api/v1/links/abc': [200, mkLink('abc', { url: 'https://edited.example' })],
    })
    renderAt('/app/links/abc')
    await screen.findByText('https://example.com/abc')
    await userEvent.click(screen.getByRole('button', { name: 'Edit abc' }))
    const dialog = screen.getByRole('dialog', { name: 'Edit abc' })
    const input = within(dialog).getByLabelText('Destination URL')
    await userEvent.clear(input)
    await userEvent.type(input, 'https://edited.example')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('https://edited.example')).toBeInTheDocument()
    expect(bodyOf(fetchMock, 'PATCH /api/v1/links/abc')).toEqual({ url: 'https://edited.example' })
  })

  it('deleting from the stats page navigates to the dashboard', async () => {
    const fetchMock = loggedIn({
      ...statsRoutes(),
      'DELETE /api/v1/links/abc': [204, null],
      'GET /api/v1/links': [200, { items: [], total: 0 }],
    })
    renderAt('/app/links/abc')
    await screen.findByText('https://example.com/abc')
    await userEvent.click(screen.getByRole('button', { name: 'Delete abc' }))
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete' }))

    expect(await screen.findByRole('heading', { name: /My links/ })).toBeInTheDocument()
    // The dashboard's "Loading links…" is also a status until the list arrives.
    expect(await screen.findByText('Deleted abc.')).toHaveAttribute('role', 'status')
    expect(callsTo(fetchMock, 'DELETE /api/v1/links/abc')).toHaveLength(1)
  })

  it('cancelling delete on the stats page stays put', async () => {
    const fetchMock = loggedIn({ ...statsRoutes(), 'DELETE /api/v1/links/abc': [204, null] })
    renderAt('/app/links/abc')
    await screen.findByText('https://example.com/abc')
    await userEvent.click(screen.getByRole('button', { name: 'Delete abc' }))
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancel' }))
    expect(screen.getByText('https://example.com/abc')).toBeInTheDocument()
    expect(callsTo(fetchMock, 'DELETE /api/v1/links/abc')).toHaveLength(0)
  })
})

describe('edit dialog: max clicks and password', () => {
  // The PATCH handler applies the body to the link, like the API would (has_password only).
  const setup = (link: ReturnType<typeof mkLink>) => {
    const fetchMock = loggedIn({
      'GET /api/v1/links': [200, { items: [link], total: 1 }],
      'PATCH /api/v1/links/aaa': (_url, init) => {
        const { password, ...rest } = JSON.parse(init.body as string)
        const pw = password === undefined ? {} : { has_password: password !== null }
        return [200, { ...link, ...rest, ...pw }]
      },
    })
    renderAt('/app/dashboard')
    return fetchMock
  }
  const openEdit = async () => {
    await screen.findByText('sho.rt/aaa')
    await openMenu('aaa')
    await userEvent.click(screen.getByRole('menuitem', { name: 'Edit aaa' }))
    return screen.getByRole('dialog', { name: 'Edit aaa' })
  }
  const save = (dialog: HTMLElement) =>
    userEvent.click(within(dialog).getByRole('button', { name: 'Save' }))
  const closed = () => waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())

  it('sets a click limit and the row shows the uses badge', async () => {
    const fetchMock = setup(mkLink('aaa'))
    const dialog = await openEdit()
    const max = within(dialog).getByLabelText('Max clicks')
    expect(max).toHaveValue('')
    await userEvent.type(max, '5')
    await save(dialog)
    await closed()
    expect(bodyOf(fetchMock, 'PATCH /api/v1/links/aaa')).toEqual({ max_clicks: 5 })
    expect(within(linksRegion()).getByText('0/5 uses')).toBeInTheDocument()
  })

  it('emptying the field removes the limit with an explicit null', async () => {
    const fetchMock = setup(mkLink('aaa', { max_clicks: 5, uses: 3 }))
    const dialog = await openEdit()
    const max = within(dialog).getByLabelText('Max clicks')
    expect(max).toHaveValue('5')
    expect(dialog).toHaveTextContent('Used 3 times so far') // never reset: the dialog says so
    await userEvent.clear(max)
    await save(dialog)
    await closed()
    expect(bodyOf(fetchMock, 'PATCH /api/v1/links/aaa')).toEqual({ max_clicks: null })
    expect(within(linksRegion()).queryByText(/uses/)).not.toBeInTheDocument()
  })

  it('does not send an unchanged limit', async () => {
    const fetchMock = setup(mkLink('aaa', { max_clicks: 5, uses: 1 }))
    const dialog = await openEdit()
    const url = within(dialog).getByLabelText('Destination URL')
    await userEvent.clear(url)
    await userEvent.type(url, 'https://new.example/')
    await save(dialog)
    await closed()
    expect(bodyOf(fetchMock, 'PATCH /api/v1/links/aaa')).toEqual({ url: 'https://new.example/' })
  })

  it.each(['0', '2.5', 'many', '1000001'])('rejects max clicks %j without calling the API', async (value) => {
    const fetchMock = setup(mkLink('aaa'))
    const dialog = await openEdit()
    await userEvent.type(within(dialog).getByLabelText('Max clicks'), value)
    await save(dialog)
    expect(within(dialog).getByRole('alert')).toHaveTextContent('Max clicks must be a whole number')
    expect(callsTo(fetchMock, 'PATCH /api/v1/links/aaa')).toHaveLength(0)
  })

  it('sets a password on a link without one', async () => {
    const fetchMock = setup(mkLink('aaa'))
    const dialog = await openEdit()
    expect(within(dialog).queryByLabelText('Password')).not.toBeInTheDocument() // no keep/remove
    const pw = within(dialog).getByLabelText('Set password')
    expect(pw).toHaveAttribute('type', 'password')
    expect(pw).toHaveAttribute('autocomplete', 'new-password')
    await userEvent.type(pw, 'letmein1')
    await save(dialog)
    await closed()
    expect(bodyOf(fetchMock, 'PATCH /api/v1/links/aaa')).toEqual({ password: 'letmein1' })
    expect(within(linksRegion()).getByRole('img', { name: 'Password protected' })).toBeInTheDocument()
  })

  it('rejects a 7-character password', async () => {
    const fetchMock = setup(mkLink('aaa'))
    const dialog = await openEdit()
    await userEvent.type(within(dialog).getByLabelText('Set password'), 'letmein')
    await save(dialog)
    expect(within(dialog).getByRole('alert')).toHaveTextContent('Password must be 8–128 characters.')
    expect(callsTo(fetchMock, 'PATCH /api/v1/links/aaa')).toHaveLength(0)
  })

  it('rejects a short password', async () => {
    const fetchMock = setup(mkLink('aaa'))
    const dialog = await openEdit()
    await userEvent.type(within(dialog).getByLabelText('Set password'), 'abc')
    await save(dialog)
    expect(within(dialog).getByRole('alert')).toHaveTextContent('Password must be 8–128 characters.')
    expect(callsTo(fetchMock, 'PATCH /api/v1/links/aaa')).toHaveLength(0)
  })

  it('keeps an existing password unless asked', async () => {
    const fetchMock = setup(mkLink('aaa', { has_password: true }))
    const dialog = await openEdit()
    expect(within(dialog).getByLabelText('Password')).toHaveDisplayValue('Keep current password')
    expect(within(dialog).queryByLabelText('New password')).not.toBeInTheDocument()
    await save(dialog)
    await closed() // nothing changed: closes without a request
    expect(callsTo(fetchMock, 'PATCH /api/v1/links/aaa')).toHaveLength(0)
  })

  it('edits another field of a link with a password and keeps it, with no password sent', async () => {
    // Old links may have a 4-7 character password: it is never re-validated unless changed.
    const fetchMock = setup(mkLink('aaa', { has_password: true }))
    const dialog = await openEdit()
    expect(within(dialog).getByLabelText('Password')).toHaveDisplayValue('Keep current password')
    await userEvent.type(within(dialog).getByLabelText('Max clicks'), '5')
    await save(dialog)
    await closed()
    expect(bodyOf(fetchMock, 'PATCH /api/v1/links/aaa')).toEqual({ max_clicks: 5 })
  })

  it('changes an existing password', async () => {
    const fetchMock = setup(mkLink('aaa', { has_password: true }))
    const dialog = await openEdit()
    await userEvent.selectOptions(within(dialog).getByLabelText('Password'), 'Change password')
    const pw = within(dialog).getByLabelText('New password')
    expect(pw).toHaveAttribute('autocomplete', 'new-password')
    await save(dialog) // still empty: refused
    expect(within(dialog).getByRole('alert')).toHaveTextContent('Password must be 8–128 characters.')
    await userEvent.type(pw, 'brand new')
    await save(dialog)
    await closed()
    expect(bodyOf(fetchMock, 'PATCH /api/v1/links/aaa')).toEqual({ password: 'brand new' })
  })

  it('removes an existing password with an explicit null', async () => {
    const fetchMock = setup(mkLink('aaa', { has_password: true }))
    expect(await screen.findByRole('img', { name: 'Password protected' })).toBeInTheDocument()
    const dialog = await openEdit()
    await userEvent.selectOptions(within(dialog).getByLabelText('Password'), 'Remove password')
    expect(within(dialog).queryByLabelText('New password')).not.toBeInTheDocument()
    await save(dialog)
    await closed()
    expect(bodyOf(fetchMock, 'PATCH /api/v1/links/aaa')).toEqual({ password: null })
    expect(screen.queryByRole('img', { name: 'Password protected' })).not.toBeInTheDocument()
  })
})
