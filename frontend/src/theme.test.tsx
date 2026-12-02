import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ThemeSwitch } from './components/ThemeSwitch'
import { Modal } from './components/LinkActions'

afterEach(() => {
  document.documentElement.removeAttribute('data-theme')
  vi.restoreAllMocks()
})

describe('theme switch', () => {
  it('renders a labelled radio group defaulting to System', () => {
    render(<ThemeSwitch />)
    expect(screen.getByRole('group', { name: 'Theme' })).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'System' })).toBeChecked()
    expect(screen.getByRole('radio', { name: 'Light' })).not.toBeChecked()
    expect(screen.getByRole('radio', { name: 'Dark' })).not.toBeChecked()
  })

  it('Dark sets data-theme and stores it; System removes both', async () => {
    render(<ThemeSwitch />)
    await userEvent.click(screen.getByRole('radio', { name: 'Dark' }))
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')
    expect(localStorage.getItem('shrt-theme')).toBe('dark')
    await userEvent.click(screen.getByRole('radio', { name: 'Light' }))
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
    await userEvent.click(screen.getByRole('radio', { name: 'System' }))
    expect(document.documentElement.hasAttribute('data-theme')).toBe(false)
    expect(localStorage.getItem('shrt-theme')).toBeNull()
  })

  it('restores the stored choice on load', () => {
    localStorage.setItem('shrt-theme', 'dark')
    render(<ThemeSwitch />)
    expect(screen.getByRole('radio', { name: 'Dark' })).toBeChecked()
  })

  it('does not crash when storage throws', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked') })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked') })
    render(<ThemeSwitch />)
    expect(screen.getByRole('radio', { name: 'System' })).toBeChecked()
    await userEvent.click(screen.getByRole('radio', { name: 'Dark' }))
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')
  })
})

describe('Modal', () => {
  it('renders in a body-level backdrop with the wrapping classes and a long URL', () => {
    const long = 'sho.rt/' + 'a'.repeat(200)
    render(<Modal label="Delete x" onClose={() => undefined}><h3>Delete {long}?</h3></Modal>)
    const dialog = screen.getByRole('dialog', { name: 'Delete x' })
    expect(dialog).toHaveClass('modal')
    expect(dialog.parentElement).toHaveClass('modal-backdrop')
    expect(dialog.parentElement?.parentElement).toBe(document.body)
    expect(screen.getByRole('heading').textContent).toContain(long)
  })
})
