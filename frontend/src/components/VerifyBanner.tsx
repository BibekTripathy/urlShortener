import { useState } from 'react'
import { resendVerification } from '../api-account'
import { useAuth } from '../useAuth'
import './VerifyBanner.css'

// Shown only where verification is enforced (a real mail sender is configured): otherwise
// there would be no way to act on it. Shell mounts it above the page for logged-in users.
export default function VerifyBanner() {
  const { user } = useAuth()
  const [state, setState] = useState<'idle' | 'sending' | 'sent'>('idle')
  const [error, setError] = useState<string | null>(null)

  if (!user || !user.verification_required || user.email_verified) return null

  const resend = async () => {
    setError(null)
    setState('sending')
    try {
      await resendVerification()
      setState('sent')
    } catch (e) {
      setState('idle')
      setError(e instanceof Error ? e.message : 'Something went wrong')
    }
  }

  return (
    <div className="verify-banner" role="status">
      <p>
        {state === 'sent'
          ? `We sent a new link to ${user.email}.`
          : `Verify ${user.email} to create links, domains and API keys. Check your inbox for the link.`}
      </p>
      <button type="button" className="ghost" onClick={resend} disabled={state === 'sending' || state === 'sent'}>
        {state === 'sending' ? 'Sending…' : 'Resend email'}
      </button>
      {error && <p role="alert" className="error">{error}</p>}
    </div>
  )
}
