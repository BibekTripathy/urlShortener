import { useState } from 'react'
import { getStoredTheme, setTheme, type Theme } from '../theme'

const OPTIONS: { value: Theme; label: string }[] = [
  { value: 'system', label: 'System' },
  { value: 'light', label: 'Light' },
  { value: 'dark', label: 'Dark' },
]

export function ThemeSwitch() {
  const [theme, setState] = useState<Theme>(getStoredTheme)
  const choose = (t: Theme) => { setState(t); setTheme(t) }
  return (
    <fieldset className="theme-switch">
      <legend className="sr-only">Theme</legend>
      {OPTIONS.map((o) => (
        <label key={o.value}>
          <input type="radio" name="theme" value={o.value} checked={theme === o.value}
            onChange={() => choose(o.value)} />
          <span>{o.label}</span>
        </label>
      ))}
    </fieldset>
  )
}
