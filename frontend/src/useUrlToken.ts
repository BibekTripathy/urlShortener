import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router'

/**
 * Reads `?token=` once, then removes it from the address bar.
 *
 * The emailed token is single-use and secret-ish: left in the URL it stays in browser history
 * and can leak through the Referer header of later navigations. The value is captured in state
 * first, so the page keeps working after the query string is gone. `replace` swaps the history
 * entry instead of adding one, so Back does not bring the token back either.
 */
export function useUrlToken(): string | null {
  const [params, setParams] = useSearchParams()
  const [token] = useState(() => params.get('token'))
  useEffect(() => {
    if (!params.has('token')) return
    const rest = new URLSearchParams(params)
    rest.delete('token')
    setParams(rest, { replace: true })
  }, [params, setParams])
  return token
}
