import { useState, type FormEvent } from 'react'
import {
  changePassword, revokeAllSessions, totpDisable, totpEnable, totpSetup, type TotpSetup,
} from '../../api-account'
import { saveBlob } from '../../download'
import { PASSWORD_MAX, PASSWORD_MIN } from '../../validation'
import { useAuth } from '../../useAuth'
import { CopyButton } from '../CopyButton'
import './SecuritySection.css'
import { errorText } from '../../errorText'

export default function SecuritySection() {
  return (
    <section aria-labelledby="security-heading" className="security">
      <h2 id="security-heading">Security</h2>
      <ChangePassword />
      <TwoFactor />
      <LogOutEverywhere />
    </section>
  )
}

function ChangePassword() {
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [confirm, setConfirm] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState(false)
  const [busy, setBusy] = useState(false)

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setDone(false)
    setError(null)
    if (!current) return setError('Enter your current password.')
    if (next.length < PASSWORD_MIN || next.length > PASSWORD_MAX) {
      return setError(`New password must be ${PASSWORD_MIN}–${PASSWORD_MAX} characters.`)
    }
    if (next !== confirm) return setError('Passwords do not match.')
    setBusy(true)
    try {
      await changePassword(current, next)
      setDone(true)
      setCurrent(''); setNext(''); setConfirm('')
    } catch (err) {
      setError(errorText(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="card stack" onSubmit={submit} noValidate aria-labelledby="pw-heading">
      <h3 id="pw-heading">Change password</h3>
      <label>
        Current password
        <input type="password" autoComplete="current-password" value={current}
          onChange={(e) => setCurrent(e.target.value)} />
      </label>
      <label>
        New password
        <input type="password" autoComplete="new-password" value={next}
          onChange={(e) => setNext(e.target.value)} />
      </label>
      <label>
        Confirm new password
        <input type="password" autoComplete="new-password" value={confirm}
          onChange={(e) => setConfirm(e.target.value)} />
      </label>
      <p className="hint">Changing it logs you out everywhere else.</p>
      <div className="row"><button type="submit" disabled={busy}>{busy ? 'Saving…' : 'Change password'}</button></div>
      {error && <p role="alert" className="error">{error}</p>}
      {done && <p role="status" className="notice">Password changed. Other devices were logged out.</p>}
    </form>
  )
}

function LogOutEverywhere() {
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState(false)
  const [busy, setBusy] = useState(false)

  const submit = async () => {
    setDone(false)
    setError(null)
    setBusy(true)
    try {
      await revokeAllSessions()
      setDone(true)
    } catch (err) {
      setError(errorText(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="card stack" role="group" aria-labelledby="logout-all-heading">
      <h3 id="logout-all-heading">Log out everywhere</h3>
      <p className="hint">
        Signs out every other browser session. You stay signed in here. API keys are not revoked:
        delete them in <a href="#api-keys-heading">API keys</a> below.
      </p>
      <div className="row">
        <button type="button" className="danger" onClick={submit} disabled={busy}>
          {busy ? 'Logging out…' : 'Log out everywhere'}
        </button>
      </div>
      {error && <p role="alert" className="error">{error}</p>}
      {done && <p role="status" className="notice">Other browser sessions were logged out. API keys still work.</p>}
    </div>
  )
}

type Step =
  | { name: 'idle' }
  | { name: 'scan'; setup: TotpSetup }
  | { name: 'codes'; codes: string[] }
  | { name: 'disable' }

function TwoFactor() {
  const { user, refresh } = useAuth()
  const [step, setStep] = useState<Step>({ name: 'idle' })
  const [code, setCode] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  if (!user) return null

  // Every step shares busy / error handling: run one API call, show its failure inline.
  const run = async (action: () => Promise<void>) => {
    setError(null)
    setBusy(true)
    try {
      await action()
    } catch (err) {
      setError(errorText(err))
    } finally {
      setBusy(false)
    }
  }

  const start = () => run(async () => {
    setCode('')
    setStep({ name: 'scan', setup: await totpSetup() })
  })

  const enable = (e: FormEvent) => {
    e.preventDefault()
    return run(async () => {
      const { recovery_codes } = await totpEnable(code.trim())
      setCode('')
      setStep({ name: 'codes', codes: recovery_codes })
      await refresh()
    })
  }

  const disable = (e: FormEvent) => {
    e.preventDefault()
    return run(async () => {
      await totpDisable(password, code.trim())
      setPassword(''); setCode('')
      setStep({ name: 'idle' })
      await refresh()
    })
  }

  return (
    <div className="card stack" role="group" aria-labelledby="tfa-heading">
      <h3 id="tfa-heading">Two-factor authentication</h3>

      {step.name === 'codes' ? (
        <RecoveryCodes codes={step.codes} onDone={() => setStep({ name: 'idle' })} />
      ) : step.name === 'scan' ? (
        <form className="stack" onSubmit={enable} noValidate>
          <p className="hint">
            Scan this QR code with an authenticator app (1Password, Authy, Google Authenticator, …),
            then enter the 6-digit code it shows.
          </p>
          <img className="qr" src={step.setup.qr_data_uri} width={180} height={180}
            alt="QR code for your authenticator app" />
          <p className="hint">
            Cannot scan? Enter this key by hand: <code>{step.setup.secret}</code>
          </p>
          <label>
            Code
            <input value={code} onChange={(e) => setCode(e.target.value)} inputMode="numeric"
              autoComplete="one-time-code" maxLength={6} />
          </label>
          <div className="row">
            <button type="submit" disabled={busy}>{busy ? 'Checking…' : 'Turn on'}</button>
            <button type="button" className="ghost" onClick={() => setStep({ name: 'idle' })}>Cancel</button>
          </div>
        </form>
      ) : user.totp_enabled ? (
        step.name === 'disable' ? (
          <form className="stack" onSubmit={disable} noValidate>
            <p className="hint">Enter your password and a current code (or a recovery code).</p>
            <label>
              Password
              <input type="password" autoComplete="current-password" value={password}
                onChange={(e) => setPassword(e.target.value)} />
            </label>
            <label>
              Code
              <input value={code} onChange={(e) => setCode(e.target.value)} autoComplete="one-time-code" />
            </label>
            <div className="row">
              <button type="submit" className="danger" disabled={busy}>{busy ? 'Turning off…' : 'Turn off'}</button>
              <button type="button" className="ghost" onClick={() => { setStep({ name: 'idle' }); setError(null) }}>Cancel</button>
            </div>
          </form>
        ) : (
          <>
            <p role="status">Two-factor authentication is <strong>on</strong>.</p>
            <div className="row">
              <button type="button" className="ghost" onClick={() => setStep({ name: 'disable' })}>Turn off…</button>
            </div>
          </>
        )
      ) : (
        <>
          <p className="hint">
            Add a second step to log in: a code from an authenticator app on your phone.
          </p>
          <div className="row"><button type="button" onClick={start} disabled={busy}>Set up</button></div>
        </>
      )}
      {error && <p role="alert" className="error">{error}</p>}
    </div>
  )
}

function RecoveryCodes({ codes, onDone }: { codes: string[]; onDone: () => void }) {
  const text = codes.join('\n')
  return (
    <div className="stack">
      <p role="status" className="notice">Two-factor authentication is on.</p>
      <p>
        Save these recovery codes now. Each works once if you lose your phone, and they are
        <strong> not shown again</strong>.
      </p>
      <ul className="recovery" aria-label="Recovery codes">
        {codes.map((c) => <li key={c}><code>{c}</code></li>)}
      </ul>
      <div className="row">
        <CopyButton text={text} />
        <button type="button" className="ghost"
          onClick={() => saveBlob(new Blob([`${text}\n`], { type: 'text/plain' }), 'recovery-codes.txt')}>
          Download
        </button>
        <button type="button" onClick={onDone}>I have saved them</button>
      </div>
    </div>
  )
}
