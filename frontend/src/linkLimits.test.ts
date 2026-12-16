import { describe, expect, it } from 'vitest'
import { passwordProblem } from './linkLimits'

describe('passwordProblem', () => {
  const message = 'Password must be 8–128 characters.'

  it.each(['', 'abc', 'abcdefg', 'x'.repeat(129), '🔑'.repeat(7)])('rejects %j', (pw) => {
    expect(passwordProblem(pw)).toBe(message)
  })

  it.each(['abcdefgh', 'x'.repeat(128), '🔑'.repeat(8), '        ', ' abcdef '])('accepts %j', (pw) => {
    expect(passwordProblem(pw)).toBeNull()
  })
})
