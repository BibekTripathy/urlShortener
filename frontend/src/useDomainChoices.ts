import { useEffect, useState } from 'react'
import { listDomains } from './api'

export interface DomainChoice { id: number; hostname: string }

/**
 * The domains a link can go on: the primary host first, then my verified custom domains
 * (unverified ones can't be used). The list is loaded once per `gate` value, and not at all
 * while `gate` is falsy (e.g. no signed-in user yet). If loading fails there is no picker:
 * links go on the primary host.
 */
export function useDomainChoices(gate: unknown = true) {
  const [domains, setDomains] = useState<DomainChoice[]>([])
  const [domainId, setDomainId] = useState<number | null>(null)

  useEffect(() => {
    if (!gate) return
    let live = true
    listDomains().then(
      (d) => {
        if (!live) return
        setDomains([d.primary, ...d.items.filter((x) => x.verified)])
        setDomainId(d.primary.id)
      },
      () => { /* no picker: links go on the primary host */ },
    )
    return () => { live = false }
  }, [gate])

  const primaryId = domains[0]?.id
  /** What to send as domain_id: undefined for the primary host (the API default). */
  const chosenDomainId = domainId !== null && domainId !== primaryId ? domainId : undefined
  return { domains, domainId, setDomainId, primaryId, chosenDomainId }
}
