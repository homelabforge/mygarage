/**
 * A react-i18next mock that reads the shipped en bundles, interpolation and
 * all. The global mock in setup.ts hands back bare keys, so every row's
 * "Delete {{name}}" comes out the same string and a name test can't tell the
 * rows apart. Use it from a test file like this:
 *
 *   vi.mock('react-i18next', async () => (await import('@/__tests__/i18nEn')).reactI18nextEn())
 *
 * A label test that must never pass on a raw key takes the strict one:
 *
 *   vi.mock('react-i18next', async () => (await import('@/__tests__/i18nEn')).reactI18nextEn({ strict: true }))
 */
import type { ReactNode } from 'react'
import { EN_RESOURCES } from '@/locales/enResources'
import { formatInterpolated } from '@/i18nNumberFormatter'

type Bundle = Record<string, unknown>

const BUNDLES: Record<string, Bundle> = EN_RESOURCES

function lookup(ns: string, path: string): string | undefined {
  let node: unknown = BUNDLES[ns]
  for (const part of path.split('.')) {
    if (node === null || typeof node !== 'object') return undefined
    node = (node as Bundle)[part]
  }
  return typeof node === 'string' ? node : undefined
}

type Options = Record<string, unknown>

interface EnMockOptions {
  /**
   * A key with no English string throws instead of coming back as the key, and
   * a `{{name}}` with no option of that name stays showing. So no assertion can
   * pass on a raw key or a misspelt option name.
   */
  strict?: boolean
}

/** Resolves like i18next does for en: `ns:` prefix, `_one`/`_other` on count, `{{x}}` and `{{x, number}}` filled in. */
export function enT(
  defaultNs = 'common',
  { strict = false }: EnMockOptions = {},
): (key: string, options?: Options) => string {
  return (key, options) => {
    const [ns, path] = key.includes(':') ? (key.split(':', 2) as [string, string]) : [defaultNs, key]
    const count = options?.count
    const plural =
      typeof count === 'number' ? lookup(ns, `${path}_${count === 1 ? 'one' : 'other'}`) : undefined
    const template = plural ?? lookup(ns, path)
    if (template === undefined) {
      if (strict) throw new Error(`no English string for ${key}`)
      return key
    }
    // `{{name}}` or `{{name, number}}`, values formatted the way the app's
    // numberFormatter does it, so a decimal gets the reader's mark here too.
    return template.replace(
      /\{\{\s*(\w+)\s*(?:,\s*(\w+)\s*)?\}\}/g,
      (whole: string, name: string, format: string | undefined) => {
        if (strict && !(options && name in options)) return whole
        const value = options?.[name]
        return value == null ? '' : String(formatInterpolated(value, format))
      },
    )
  }
}

/** The module shape for `vi.mock('react-i18next', ...)`. `t` keeps one identity per namespace. */
export function reactI18nextEn(mockOptions: EnMockOptions = {}): Record<string, unknown> {
  const cache = new Map<string, ReturnType<typeof enT>>()
  const i18n = { language: 'en', changeLanguage: () => Promise.resolve() }
  return {
    useTranslation: (ns?: string | string[]) => {
      const first = (Array.isArray(ns) ? ns[0] : ns) ?? 'common'
      let t = cache.get(first)
      if (!t) {
        t = enT(first, mockOptions)
        cache.set(first, t)
      }
      return { t, i18n }
    },
    Trans: ({ children }: { children: ReactNode }) => children,
    initReactI18next: { type: '3rdParty', init: () => {} },
  }
}
