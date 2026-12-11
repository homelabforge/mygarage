import { useEffect, useState } from 'react'
import { withBase } from '../utils/basePath'

const RETRY_DELAYS_MS = [2_000, 5_000, 10_000]
const RETRY_EVERY_MS = 30_000
const ANSWER_WITHIN_MS = 8_000

/**
 * Whether the server answers right now. "Online" only means a network, and a
 * reload the server can't answer lands on the service worker's offline page, a
 * dead end in an installed app. So this asks /api/health (the worker never
 * answers /api from a cache) at mount and on every 'online' event, one request
 * at a time, and keeps asking, less often each time, until it answers. Going
 * offline makes it false again until the next answer.
 */
export function useServerReachable(): boolean {
  const [reachable, setReachable] = useState(false)

  useEffect(() => {
    let stopped = false
    let asking = false
    let tries = 0
    let timer: ReturnType<typeof setTimeout> | undefined
    let request: AbortController | undefined

    const ask = async (): Promise<void> => {
      timer = undefined
      if (stopped || asking || !navigator.onLine) return
      asking = true
      const controller = new AbortController()
      request = controller
      const giveUp = setTimeout(() => controller.abort(), ANSWER_WITHIN_MS)
      let answered = false
      try {
        answered = (await fetch(withBase('/api/health'), { cache: 'no-store', signal: controller.signal })).ok
      } catch {
        // No answer, or none in time: not reachable yet.
      } finally {
        clearTimeout(giveUp)
        asking = false
        request = undefined
      }
      // Offline again since asking: the next 'online' event asks afresh.
      if (stopped || !navigator.onLine) return
      if (answered) {
        setReachable(true)
        return
      }
      timer = setTimeout(() => void ask(), RETRY_DELAYS_MS[tries] ?? RETRY_EVERY_MS)
      tries += 1
    }

    const onOnline = (): void => {
      clearTimeout(timer)
      tries = 0
      void ask()
    }
    const onOffline = (): void => {
      clearTimeout(timer)
      request?.abort()
      setReachable(false)
    }

    window.addEventListener('online', onOnline)
    window.addEventListener('offline', onOffline)
    // Already online (opened again after reconnecting, or a reconnect before
    // this ran): ask now.
    void ask()
    return () => {
      stopped = true
      clearTimeout(timer)
      request?.abort()
      window.removeEventListener('online', onOnline)
      window.removeEventListener('offline', onOffline)
    }
  }, [])

  return reachable
}
