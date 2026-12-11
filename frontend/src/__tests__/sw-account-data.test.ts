import { describe, it, expect, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { runInNewContext } from 'node:vm'

// #332: the worker keeps no account data. The server answers for whoever owns
// the browser's cookie, not whoever a tab shows, so a cached answer could reach
// the next person on a network blip. These run the real public/sw.js in a fake
// worker scope with named caches, and fire install, activate, fetch and message
// events at it.
const SW_SOURCE = readFileSync(resolve(__dirname, '../../public/sw.js'), 'utf-8')
const ORIGIN = 'https://garage.example'

type Handler = (event: unknown) => void
type Url = string | { url: string }
const urlOf = (request: Url): string => (typeof request === 'string' ? request : request.url)

class FakeCache {
  entries = new Map<string, Response>()
  constructor(urls: string[] = []) {
    for (const url of urls) this.entries.set(url, new Response('"cached"', { status: 200 }))
  }
  put(request: Url, response: Response): Promise<void> {
    this.entries.set(urlOf(request), response)
    return Promise.resolve()
  }
  addAll(urls: string[]): Promise<void> {
    for (const url of urls) this.entries.set(url, new Response('', { status: 200 }))
    return Promise.resolve()
  }
  match(request: Url): Promise<Response | undefined> {
    return Promise.resolve(this.entries.get(urlOf(request))?.clone())
  }
  keys(): Promise<{ url: string }[]> {
    return Promise.resolve([...this.entries.keys()].map((url) => ({ url })))
  }
  delete(request: Url): Promise<boolean> {
    return Promise.resolve(this.entries.delete(urlOf(request)))
  }
  urls(): string[] {
    return [...this.entries.keys()]
  }
}

interface Worker {
  handlers: Record<string, Handler>
  byName: Map<string, FakeCache>
  fetched: string[]
}

function loadWorker(
  { scope = '/', offline = false, seed = {} }: { scope?: string; offline?: boolean; seed?: Record<string, string[]> } = {}
): Worker {
  const handlers: Record<string, Handler> = {}
  const byName = new Map<string, FakeCache>(Object.entries(seed).map(([name, urls]) => [name, new FakeCache(urls)]))
  const fetched: string[] = []
  const self = {
    location: { href: `${ORIGIN}${scope}sw.js?v=test`, origin: ORIGIN },
    addEventListener: (type: string, fn: Handler): void => {
      handlers[type] = fn
    },
    skipWaiting: (): void => {},
    clients: { claim: (): void => {} },
  }
  runInNewContext(SW_SOURCE, {
    self,
    URL,
    Response,
    console,
    setTimeout,
    fetch: (request: Url): Promise<Response> => {
      fetched.push(urlOf(request))
      return offline ? Promise.reject(new TypeError('Failed to fetch')) : Promise.resolve(new Response('{}', { status: 200 }))
    },
    caches: {
      keys: (): Promise<string[]> => Promise.resolve([...byName.keys()]),
      open: (name: string): Promise<FakeCache> => {
        if (!byName.has(name)) byName.set(name, new FakeCache())
        return Promise.resolve(byName.get(name)!)
      },
      delete: (name: string): Promise<boolean> => Promise.resolve(byName.delete(name)),
      match: async (request: Url): Promise<Response | undefined> => {
        for (const cache of byName.values()) {
          const hit = await cache.match(request)
          if (hit) return hit
        }
        return undefined
      },
    },
  })
  return { handlers, byName, fetched }
}

// Fires a lifecycle event and waits for everything it handed to waitUntil.
async function lifecycle(worker: Worker, type: 'install' | 'activate'): Promise<void> {
  const waits: Promise<unknown>[] = []
  worker.handlers[type]({ waitUntil: (p: Promise<unknown>): void => void waits.push(p) })
  await Promise.all(waits)
}

async function get(worker: Worker, url: string): Promise<Response | undefined> {
  let answer: Promise<unknown> = Promise.resolve()
  worker.handlers.fetch({
    request: { url, method: 'GET', mode: 'cors', destination: '' },
    respondWith: (p: Promise<unknown>): void => {
      answer = p
    },
  })
  const response = (await answer) as Response | undefined
  // A put would hang off caches.open's then, a couple of ticks behind.
  await new Promise((done) => setTimeout(done, 0))
  return response
}

const holding = (worker: Worker, url: string): string[] =>
  [...worker.byName.entries()].filter(([, cache]) => cache.urls().includes(url)).map(([name]) => name)

describe('sw.js keeps no account data (#332)', () => {
  it('keeps no copy of an ordinary API answer', async () => {
    const worker = loadWorker()
    const response = await get(worker, `${ORIGIN}/api/vehicles`)

    expect(response?.status).toBe(200)
    // red (983fdd2b)
    expect(holding(worker, `${ORIGIN}/api/vehicles`)).toEqual([])
  })

  it('offline, answers no API request from a cache, even one an older worker left', async () => {
    const worker = loadWorker({ offline: true, seed: { 'mygarage-runtime-test': [`${ORIGIN}/api/vehicles`] } })
    const response = await get(worker, `${ORIGIN}/api/vehicles`)

    // red (983fdd2b)
    expect(response?.status).toBe(503)
  })

  it('does the same under a sub-path', async () => {
    const url = `${ORIGIN}/mygarage/api/dashboard`
    const online = loadWorker({ scope: '/mygarage/' })
    await get(online, url)
    const offline = loadWorker({ scope: '/mygarage/', offline: true, seed: { 'mygarage-runtime-test': [url] } })

    // red (983fdd2b)
    expect(holding(online, url)).toEqual([])
    expect((await get(offline, url))?.status).toBe(503)
  })

  it('fetches no API URL at install', async () => {
    const worker = loadWorker()
    await lifecycle(worker, 'install')

    // red (983fdd2b): it pre-fetched the vehicle list and dashboard with whatever cookie was there.
    expect(worker.fetched.filter((url) => url.includes('/api/'))).toEqual([])
  })

  it('drops account answers an older build of this version left, and keeps the rest of that cache', async () => {
    const worker = loadWorker({
      seed: {
        'mygarage-runtime-test': [
          `${ORIGIN}/api/vehicles`,
          `${ORIGIN}/api/dashboard?x=1`,
          `${ORIGIN}/assets/index-abc.js`,
          `${ORIGIN}/locales/de/common.json?v=1`,
        ],
      },
    })
    await lifecycle(worker, 'activate')

    // red (983fdd2b)
    expect(worker.byName.get('mygarage-runtime-test')!.urls()).toEqual([
      `${ORIGIN}/assets/index-abc.js`,
      `${ORIGIN}/locales/de/common.json?v=1`,
    ])
  })

  // Codex R1-H3: an app that moved between / and /mygarage/ on the same
  // version shares the cache names, so the old prefix's answers sit in the
  // new worker's runtime cache.
  it('under a sub-path, drops the API answers an earlier root install left too', async () => {
    const worker = loadWorker({
      scope: '/mygarage/',
      seed: { 'mygarage-runtime-test': [`${ORIGIN}/api/vehicles`, `${ORIGIN}/mygarage/assets/index-abc.js`] },
    })
    await lifecycle(worker, 'activate')

    // red (76355656)
    expect(worker.byName.get('mygarage-runtime-test')!.urls()).toEqual([`${ORIGIN}/mygarage/assets/index-abc.js`])
  })

  it('under a sub-path, answers an API URL outside it from the network, never a cache', async () => {
    const url = `${ORIGIN}/api/vehicles`
    const online = loadWorker({ scope: '/mygarage/' })
    await get(online, url)
    const offline = loadWorker({ scope: '/mygarage/', offline: true, seed: { 'mygarage-runtime-test': [url] } })

    // red (76355656): the static branch cached it, and served it back offline.
    expect(holding(online, url)).toEqual([])
    expect((await get(offline, url))?.status).toBe(503)
  })

  // Fable D-1: the other direction, a /mygarage/ install moved back to /.
  it('at the root, drops the API answers an earlier sub-path install left', async () => {
    const worker = loadWorker({
      seed: { 'mygarage-runtime-test': [`${ORIGIN}/mygarage/api/vehicles`, `${ORIGIN}/assets/index-abc.js`] },
    })
    await lifecycle(worker, 'activate')

    // red (5fe87848)
    expect(worker.byName.get('mygarage-runtime-test')!.urls()).toEqual([`${ORIGIN}/assets/index-abc.js`])
  })

  // Codex confirm R1-M1: an app mounted at /api/ keeps its own assets there.
  it('mounted at /api/, keeps its assets cached and still drops the API answers', async () => {
    const worker = loadWorker({
      scope: '/api/',
      seed: {
        'mygarage-runtime-test': [
          `${ORIGIN}/api/assets/index-abc.js`,
          `${ORIGIN}/api/locales/de/common.json`,
          `${ORIGIN}/api/api/vehicles`,
        ],
      },
    })
    await lifecycle(worker, 'activate')

    // red (3d73705f): every path under /api/ read as account data.
    expect(worker.byName.get('mygarage-runtime-test')!.urls()).toEqual([
      `${ORIGIN}/api/assets/index-abc.js`,
      `${ORIGIN}/api/locales/de/common.json`,
    ])
    const offline = loadWorker({ scope: '/api/', offline: true, seed: { 'mygarage-static-test': [`${ORIGIN}/api/assets/index-abc.js`] } })
    expect((await get(offline, `${ORIGIN}/api/assets/index-abc.js`))?.status).toBe(200)
  })

  // Preservation: 983fdd2b already does this.
  it('still deletes older versions and keeps the current two caches at activate', async () => {
    const worker = loadWorker({
      seed: {
        'mygarage-static-old': [`${ORIGIN}/manifest.json`],
        'mygarage-runtime-old': [`${ORIGIN}/api/vehicles`],
        'mygarage-static-test': [`${ORIGIN}/manifest.json`],
        'mygarage-runtime-test': [`${ORIGIN}/assets/index-abc.js`],
      },
    })
    await lifecycle(worker, 'activate')

    expect([...worker.byName.keys()].sort()).toEqual(['mygarage-runtime-test', 'mygarage-static-test'])
  })

  it('tells the page it keeps no account data', () => {
    const worker = loadWorker()
    const answers: unknown[] = []
    worker.handlers.message({
      origin: ORIGIN,
      data: { type: 'MYGARAGE_CAPABILITIES' },
      ports: [{ postMessage: (message: unknown): void => void answers.push(message) }],
    })

    // red (983fdd2b)
    expect(answers).toEqual([{ accountData: false }])
  })

  it("doesn't answer another origin", () => {
    const worker = loadWorker()
    const answers: unknown[] = []
    // The worker says why it refused; keep that out of the test output.
    const warned = vi.spyOn(console, 'warn').mockImplementation(() => {})
    try {
      worker.handlers.message({
        origin: 'https://elsewhere.example',
        data: { type: 'MYGARAGE_CAPABILITIES' },
        ports: [{ postMessage: (message: unknown): void => void answers.push(message) }],
      })
      expect(warned).toHaveBeenCalledWith(expect.stringContaining('Rejected postMessage'), 'https://elsewhere.example')
    } finally {
      warned.mockRestore()
    }

    expect(answers).toEqual([])
  })
})
