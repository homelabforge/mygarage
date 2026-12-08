/**
 * "Quick Entry first on mobile" with sign-in off. There's no account to hold
 * it, so each browser keeps its own, off until someone turns it on. Storage
 * throws in a private window or with site data blocked, so every access is
 * guarded.
 */

const KEY = 'mygarage:quick-entry-first'

export function deviceQuickEntryFirst(): boolean {
  try {
    return localStorage.getItem(KEY) === '1'
  } catch {
    return false
  }
}

/** False when the browser wouldn't keep it, so the toggle can say so. */
export function rememberDeviceQuickEntryFirst(enabled: boolean): boolean {
  try {
    localStorage.setItem(KEY, enabled ? '1' : '0')
    return true
  } catch {
    return false
  }
}

/**
 * The sessionStorage flag that says this session already went to Quick Entry,
 * so Dashboard works after. Per account, or this browser's with sign-in off.
 */
export function quickEntryRedirectKey(userId: number | null | undefined): string {
  return userId == null ? 'qe_redirected:device' : `qe_redirected:${userId}`
}
