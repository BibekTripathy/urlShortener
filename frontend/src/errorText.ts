/** A message to show for a caught value: an Error's own message, else the fallback. */
export function errorText(err: unknown, fallback = 'Something went wrong'): string {
  return err instanceof Error ? err.message : fallback
}
