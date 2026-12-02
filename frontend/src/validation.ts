const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/

export const PASSWORD_MIN = 8
export const PASSWORD_MAX = 128

export interface FieldErrors {
  email?: string
  password?: string
  confirm?: string
}

export function validateEmail(email: string): string | undefined {
  if (!email.trim()) return 'Email is required.'
  if (!EMAIL_RE.test(email.trim())) return 'Enter a valid email address.'
}

export function validateLogin(email: string, password: string): FieldErrors {
  const errors: FieldErrors = {}
  const e = validateEmail(email)
  if (e) errors.email = e
  if (!password) errors.password = 'Password is required.'
  return errors
}

export function validateRegister(email: string, password: string, confirm: string): FieldErrors {
  const errors: FieldErrors = {}
  const e = validateEmail(email)
  if (e) errors.email = e
  if (password.length < PASSWORD_MIN || password.length > PASSWORD_MAX) {
    errors.password = `Password must be ${PASSWORD_MIN}–${PASSWORD_MAX} characters.`
  }
  if (confirm !== password) errors.confirm = 'Passwords do not match.'
  return errors
}
