import { useState, type ReactNode } from 'react'
import { getStoredTheme, setTheme, type Theme } from '../theme'

const ICON = { width: 18, height: 18, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor',
  strokeWidth: 2, strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': true } as const

const OPTIONS: { value: Theme; label: string; title: string; icon: ReactNode }[] = [
  { value: 'system', label: 'System', title: 'System theme', icon: (
    <svg {...ICON}><rect x="3" y="4" width="18" height="12" rx="2" /><path d="M8 20h8M12 16v4" /></svg>) },
  { value: 'light', label: 'Light', title: 'Light theme', icon: (
    <svg {...ICON}><circle cx="12" cy="12" r="4" />
      <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" /></svg>) },
  { value: 'dark', label: 'Dark', title: 'Dark theme', icon: (
    <svg {...ICON}><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z" /></svg>) },
]

export function ThemeSwitch() {
  const [theme, setState] = useState<Theme>(getStoredTheme)
  const choose = (t: Theme) => { setState(t); setTheme(t) }
  return (
    <fieldset className="theme-switch">
      <legend className="sr-only">Theme</legend>
      {OPTIONS.map((o) => (
        <span className="theme-opt" key={o.value}>
          <input type="radio" id={`theme-${o.value}`} name="theme" value={o.value}
            checked={theme === o.value} onChange={() => choose(o.value)} />
          <label htmlFor={`theme-${o.value}`} title={o.title}>
            {o.icon}
            <span className="sr-only">{o.label}</span>
          </label>
        </span>
      ))}
    </fieldset>
  )
}
