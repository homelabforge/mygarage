/**
 * The account id inside an access token, or null when it won't decode.
 *
 * Login signs `{"sub": str(user.id)}` (backend `routes/auth.py`), so the
 * subject says which account the cookie the POST just set belongs to. It's only
 * read to compare against who's on screen, never trusted for anything else.
 */
export function tokenAccount(token: unknown): number | null {
  if (typeof token !== 'string') return null
  const part = token.split('.')[1]
  if (!part) return null
  try {
    const base64 = part.replace(/-/g, '+').replace(/_/g, '/')
    const json = atob(base64.padEnd(Math.ceil(base64.length / 4) * 4, '='))
    const sub: unknown = (JSON.parse(json) as { sub?: unknown } | null)?.sub
    if (typeof sub !== 'string' && typeof sub !== 'number') return null
    const id = Number(sub)
    return Number.isSafeInteger(id) && String(sub).trim() !== '' ? id : null
  } catch {
    return null
  }
}
