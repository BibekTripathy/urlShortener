import { useState } from 'react'
import { Link, Navigate } from 'react-router'
import { ApiError } from '../api'
import { useAuth } from '../useAuth'
import { AuthForm } from '../components/AuthForm'
import { validateRegister } from '../validation'

export default function Register() {
  const { user, register } = useAuth()
  // Set before the API call so the redirect below carries it (see Login).
  const [flash, setFlash] = useState<string | undefined>()

  if (user) return <Navigate to="/app/dashboard" replace state={{ flash }} />

  const onSubmit = async (email: string, password: string) => {
    try {
      setFlash(`Account created. Welcome, ${email.toLowerCase()}!`)
      await register({ email, password })
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        throw new Error('An account with this email already exists.')
      }
      throw e
    }
  }

  return (
    <AuthForm title="Create account" submitLabel="Create account" busyLabel="Creating account…"
      withConfirm validate={validateRegister} onSubmit={onSubmit}
      footer={<>Already registered? <Link to="/app/login">Log in</Link></>} />
  )
}
