import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { runInNewContext } from 'node:vm'

// Every map went grey because the SW grabbed OSM tile loads and re-fetched
// them itself, and CSP connect-src 'self' blocks that fetch. These run the
// real public/sw.js in a fake worker scope and fire fetch events at it.
const SW_SOURCE = readFileSync(resolve(__dirname, '../../public/sw.js'), 'utf-8')
const ORIGIN = 'https://garage.example'

type FetchHandler = (event: unknown) => void

function loadFetchHandler(): FetchHandler {
  const handlers: Record<string, FetchHandler> = {}
  const self = {
    location: { href: `${ORIGIN}/sw.js?v=test`, origin: ORIGIN },
    addEventListener: (type: string, fn: FetchHandler): void => {
      handlers[type] = fn
    },
    skipWaiting: (): void => {},
    clients: { claim: (): void => {} },
  }
  const never = (): Promise<never> => new Promise(() => {})
  runInNewContext(SW_SOURCE, {
    self,
    URL,
    Response,
    console,
    setTimeout,
    fetch: never,
    caches: { match: never, open: never, keys: never },
  })
  return handlers.fetch
}

function fire(handler: FetchHandler, url: string, extra: Record<string, string> = {}): boolean {
  let responded = false
  handler({
    request: { url, method: 'GET', mode: 'no-cors', destination: 'image', ...extra },
    respondWith: (): void => {
      responded = true
    },
  })
  return responded
}

describe('sw.js fetch handler', () => {
  const handler = loadFetchHandler()

  it('leaves OSM tiles to the browser', () => {
    expect(fire(handler, 'https://tile.openstreetmap.org/13/1949/3321.png')).toBe(false)
  })

  it('leaves any other cross-origin load alone too', () => {
    expect(fire(handler, 'https://elsewhere.example/app.js', { destination: 'script' })).toBe(false)
  })

  it('still handles its own static assets', () => {
    expect(fire(handler, `${ORIGIN}/assets/index-abc123.js`, { destination: 'script' })).toBe(true)
  })

  it('still handles its own API calls', () => {
    expect(fire(handler, `${ORIGIN}/api/vehicles`, { destination: '' })).toBe(true)
  })
})

// A cached /auth/me is someone's identity, and a network blip used to hand it
// to whoever signed in next. These answer for real so the cache write can show.
describe('sw.js API caching', () => {
  /** `cached` is what's already in the cache, say from an older worker. */
  function loadWithNetwork(
    { scope = '/', offline = false, cached = [] }: { scope?: string; offline?: boolean; cached?: string[] } = {}
  ): { handler: FetchHandler; puts: string[] } {
    const handlers: Record<string, FetchHandler> = {}
    const puts: string[] = []
    const self = {
      location: { href: `${ORIGIN}${scope}sw.js?v=test`, origin: ORIGIN },
      addEventListener: (type: string, fn: FetchHandler): void => {
        handlers[type] = fn
      },
      skipWaiting: (): void => {},
      clients: { claim: (): void => {} },
    }
    const cache = {
      put: (request: { url: string }): Promise<void> => {
        puts.push(request.url)
        return Promise.resolve()
      },
    }
    runInNewContext(SW_SOURCE, {
      self,
      URL,
      Response,
      console,
      setTimeout,
      fetch: (): Promise<Response> =>
        offline ? Promise.reject(new TypeError('Failed to fetch')) : Promise.resolve(new Response('{}', { status: 200 })),
      caches: {
        match: (request: { url: string }): Promise<Response | undefined> =>
          Promise.resolve(cached.includes(request.url) ? new Response('"from the cache"', { status: 200 }) : undefined),
        open: () => Promise.resolve(cache),
      },
    })
    return { handler: handlers.fetch, puts }
  }

  async function get(handler: FetchHandler, url: string): Promise<Response | undefined> {
    let answer: Promise<unknown> = Promise.resolve()
    handler({
      request: { url, method: 'GET', mode: 'cors', destination: '' },
      respondWith: (p: Promise<unknown>): void => {
        answer = p
      },
    })
    const response = (await answer) as Response | undefined
    // The put hangs off caches.open's then, a couple of ticks behind.
    await new Promise((resolve) => setTimeout(resolve, 0))
    return response
  }

  it('never caches who is signed in', async () => {
    const { handler, puts } = loadWithNetwork()
    await get(handler, `${ORIGIN}/api/auth/me`)
    await get(handler, `${ORIGIN}/api/auth/oidc/config`)
    expect(puts).toEqual([])
  })

  it('never caches the remembered service descriptions', async () => {
    // A household's typing with no VIN in the URL, so it went to whoever was
    // signed in next on a network blip, a share taken away included (#320).
    const { handler, puts } = loadWithNetwork()
    await get(handler, `${ORIGIN}/api/service-descriptions`)
    await get(handler, `${ORIGIN}/api/service-descriptions/`)
    expect(puts).toEqual([])
  })

  // Reversed for #332: it used to cache the vehicles; now nothing under /api/ is kept.
  it('leaves them out under a sub-path too', async () => {
    const { handler, puts } = loadWithNetwork({ scope: '/mygarage/' })
    await get(handler, `${ORIGIN}/mygarage/api/service-descriptions`)
    await get(handler, `${ORIGIN}/mygarage/api/vehicles`)
    expect(puts).toEqual([])
  })

  it("offline, never hands out a copy of what it doesn't cache", async () => {
    // An older worker, from before these were left out, may have put them there.
    const urls = ['/api/service-descriptions', '/api/auth/me', '/api/vehicles'].map((path) => ORIGIN + path)
    const { handler } = loadWithNetwork({ offline: true, cached: urls })
    const answers = await Promise.all(urls.map(async (url) => (await get(handler, url))?.status))
    // Reversed for #332: the vehicles came back from the cache; now nothing does.
    expect(answers).toEqual([503, 503, 503])
  })

  // Reversed for #332: ordinary API answers were cached; account data now never is.
  it('keeps no copy of ordinary API answers either', async () => {
    const { handler, puts } = loadWithNetwork()
    await get(handler, `${ORIGIN}/api/vehicles`)
    expect(puts).toEqual([])
  })
})
