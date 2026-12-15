// Account security calls: email verification, password reset and change, two-factor auth.
// The anonymous ones (verify, forgot, reset) pass `redirectOn401: false` so a bad token never
// bounces the visitor to the login page.
import { json } from './api'
import type { BasicUser } from './api'

const AUTH = '/api/v1/auth'
const post = <T>(path: string, body?: unknown, redirectOn401 = true) =>
  json<T>('POST', `${AUTH}${path}`, body, { redirectOn401 })

export const verifyEmail = (token: string) =>
  post<{ verified: boolean }>('/verify-email', { token }, false)

export const resendVerification = () => post<Record<string, never>>('/resend-verification')

export const forgotPassword = (email: string) =>
  post<Record<string, never>>('/forgot-password', { email }, false)

export const resetPassword = (token: string, password: string) =>
  post<null>('/reset-password', { token, password }, false)

export const changePassword = (current_password: string, new_password: string) =>
  post<BasicUser>('/change-password', { current_password, new_password })

/** Signs out every other browser and device; this one gets a fresh cookie in the response. */
export const revokeAllSessions = () => post<null>('/sessions/revoke-all')

export interface TotpSetup {
  secret: string
  otpauth_uri: string
  /** An inline SVG image (data: URI) of the QR code. */
  qr_data_uri: string
}

export const totpSetup = () => post<TotpSetup>('/2fa/setup')

/** Confirms the first code; returns the recovery codes, which are never shown again. */
export const totpEnable = (code: string) =>
  post<{ recovery_codes: string[] }>('/2fa/enable', { code })

export const totpDisable = (password: string, code: string) =>
  post<null>('/2fa/disable', { password, code })
