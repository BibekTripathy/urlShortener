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
    expect(screen.getByRole('radio', { name: /system/i })).toBeChecked()
    expect(screen.getByRole('radio', { name: /light/i })).not.toBeChecked()
    expect(screen.getByRole('radio', { name: /dark/i })).not.toBeChecked()
  })

  it('shows icons with tooltips instead of visible text labels', () => {
    const { container } = render(<ThemeSwitch />)
    expect(container.querySelectorAll('svg[aria-hidden="true"]')).toHaveLength(3)
    for (const t of ['System theme', 'Light theme', 'Dark theme']) {
      expect(container.querySelector(`label[title="${t}"]`)).not.toBeNull()
    }
    container.querySelectorAll('label').forEach((l) => {
      const text = l.querySelector('.sr-only')
      expect(text).not.toBeNull()
      expect(l.textContent).toBe(text?.textContent)
    })
  })

  it('Dark sets data-theme and stores it; System removes both', async () => {
    render(<ThemeSwitch />)
    await userEvent.click(screen.getByRole('radio', { name: /dark/i }))
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')
    expect(localStorage.getItem('shrt-theme')).toBe('dark')
    await userEvent.click(screen.getByRole('radio', { name: /light/i }))
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
    await userEvent.click(screen.getByRole('radio', { name: /system/i }))
    expect(document.documentElement.hasAttribute('data-theme')).toBe(false)
    expect(localStorage.getItem('shrt-theme')).toBeNull()
  })

  it('restores the stored choice on load', () => {
    localStorage.setItem('shrt-theme', 'dark')
    render(<ThemeSwitch />)
    expect(screen.getByRole('radio', { name: /dark/i })).toBeChecked()
  })

  it('does not crash when storage throws', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked') })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked') })
    render(<ThemeSwitch />)
    expect(screen.getByRole('radio', { name: /system/i })).toBeChecked()
    await userEvent.click(screen.getByRole('radio', { name: /dark/i }))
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
