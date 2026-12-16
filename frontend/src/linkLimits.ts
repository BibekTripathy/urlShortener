// Same limits as the API (backend/app/schemas.py: LINK_PASSWORD_MIN/MAX, MAX_CLICKS_LIMIT),
// shared by the create and edit forms so a mistake shows at once, before a round trip.
// The server still validates everything.
const PW_MIN = 8
const PW_MAX = 128
const MAX_CLICKS = 1_000_000

/** null if the password is acceptable. Code points, like the server's len(): an emoji is one. */
export function passwordProblem(password: string): string | null {
  const n = Array.from(password).length
  return n < PW_MIN || n > PW_MAX ? `Password must be ${PW_MIN}–${PW_MAX} characters.` : null
}

/**
 * null if the (trimmed) max-clicks text is empty or a whole number in range. `tail` ends the
 * message: each form words the end differently.
 */
export function maxClicksProblem(raw: string, tail: string): string | null {
  if (raw && (!/^\d+$/.test(raw) || Number(raw) < 1 || Number(raw) > MAX_CLICKS)) {
    return `Max clicks must be a whole number from 1 to ${MAX_CLICKS.toLocaleString('en-US')}${tail}`
  }
  return null
}
