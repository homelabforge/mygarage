/**
 * Whether the service worker in charge of this page keeps account data (#332).
 *
 * This release's worker keeps none. An older one (the release before, or an
 * older build with the same version number) still answers API requests from
 * its cache on a network blip, so until the worker in charge says otherwise,
 * signing someone else in has to clear what it kept first. It's asked, not
 * judged by version: local builds share one.
 */

const ASK_TIMEOUT_MS = 1_000

// Only a yes is remembered. A worker that was slow to start gets asked again.
const confirmed = new WeakSet<object>()

function controllerNow(): ServiceWorker | null {
  try {
    return navigator.serviceWorker?.controller ?? null
  } catch {
    // Service workers are off in this browser, so nothing serves from a cache.
    return null
  }
}

function ask(worker: ServiceWorker): Promise<boolean> {
  return new Promise((resolve) => {
    let channel: MessageChannel
    try {
      channel = new MessageChannel()
    } catch {
      resolve(false)
      return
    }
    const timer = setTimeout(() => {
      channel.port1.close()
      resolve(false)
    }, ASK_TIMEOUT_MS)
    channel.port1.onmessage = (event: MessageEvent): void => {
      clearTimeout(timer)
      channel.port1.close()
      const answer: unknown = event.data
      resolve(typeof answer === 'object' && answer !== null && (answer as { accountData?: unknown }).accountData === false)
    }
    try {
      worker.postMessage({ type: 'MYGARAGE_CAPABILITIES' }, [channel.port2])
    } catch {
      clearTimeout(timer)
      channel.port1.close()
      resolve(false)
    }
  })
}

/**
 * True when no worker is in charge of this page, or the one that is says it
 * keeps no account data. False when it says otherwise, says nothing within a
 * second, or can't be asked. Never throws.
 */
export async function controllerKeepsNoAccountData(): Promise<boolean> {
  const worker = controllerNow()
  if (worker === null) return true
  if (confirmed.has(worker)) return true
  const keepsNone = await ask(worker)
  if (keepsNone) confirmed.add(worker)
  return keepsNone
}
