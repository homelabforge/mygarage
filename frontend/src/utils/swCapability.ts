/**
 * Whether the service worker in charge of this page keeps account data (#332).
 *
 * This release's worker keeps none. An older one (the release before, or an
 * older build with the same version number) still answers API requests from
 * its cache on a network blip, so until the worker in charge says otherwise,
 * signing someone else in has to clear what it kept first. It's asked, not
 * judged by version: local builds share one. A page loaded past the worker
 * (a hard reload) has no controller, but the active worker still serves the
 * app's other tabs, so that's the one asked then.
 */

const ASK_TIMEOUT_MS = 1_000

// Only a yes is remembered. A worker that was slow to start gets asked again.
const confirmed = new WeakSet<object>()

// The worker that can hand out cached answers: this page's controller, or,
// for a page loaded past it (a hard reload), the registration's active one,
// which still serves the app's other tabs. Undefined when that can't be told.
async function workerInCharge(): Promise<ServiceWorker | null | undefined> {
  let container: ServiceWorkerContainer | undefined
  try {
    container = navigator.serviceWorker
  } catch {
    // Service workers are off in this browser, so nothing serves from a cache.
    return null
  }
  if (!container) return null
  if (container.controller) return container.controller
  let timer: ReturnType<typeof setTimeout> | undefined
  try {
    // Bounded like the ask: sign-in waits on this, and silence reads as unknown.
    const registration = await Promise.race([
      container.getRegistration(),
      new Promise<'late'>((resolve) => {
        timer = setTimeout(() => resolve('late'), ASK_TIMEOUT_MS)
      }),
    ])
    if (registration === 'late') return undefined
    return registration?.active ?? null
  } catch {
    return undefined
  } finally {
    clearTimeout(timer)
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
 * True when no worker is registered, or the one in charge says it keeps no
 * account data. False when it says otherwise, says nothing within a second,
 * can't be asked, or gets replaced while answering. Never throws.
 */
export async function controllerKeepsNoAccountData(): Promise<boolean> {
  const worker = await workerInCharge()
  if (worker === null) return true
  if (worker === undefined) return false
  if (confirmed.has(worker)) return true
  const keepsNone = await ask(worker)
  // Another worker took over while this one answered: the yes was about the old one.
  if ((await workerInCharge()) !== worker) return false
  if (keepsNone) confirmed.add(worker)
  return keepsNone
}
