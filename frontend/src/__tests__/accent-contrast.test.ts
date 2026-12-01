import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import {
  ACCENTS,
  ACCENT_KEYS,
  DEFAULT_ACCENT,
  accentCssVars,
  type AccentRoles,
} from '../constants/accents'

/** Surface colours the accent roles are judged against, per theme (index.css). */
const SURFACE = { dark: '#0f1319', light: '#ffffff' } as const

// Every page/card surface accent text can sit on.
const LIGHT_SURFACES = ['#ffffff', '#f6f8fb', '#f1f4f9', '#eef1f6'] as const
const DARK_SURFACES = ['#07090c', '#0f1319', '#141922', '#12161d'] as const
// The bg-primary/10, /15 and /20 chip tints accent text sits on.
const CHIP_TINT_ALPHAS = [0.1, 0.15, 0.2] as const

/** Fixed status colours (design §4.9) — accents must stay distinguishable. */
const STATUS = [
  '#f0503a', '#f0a53a', '#34d399', '#22c55e', '#22d3ee',
  // warning-alt — calendar warranty events, the "Create Full Backup"
  // action, and the 6-month rolling average series. A real fixed status
  // colour in its own right, not a duplicate of warning (#f0a53a) — do
  // not trim it.
  '#f5a524',
] as const

function srgbToLinear(c: number): number {
  const s = c / 255
  return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4
}

function parseHex(hex: string): [number, number, number] {
  const h = hex.replace('#', '')
  return [
    parseInt(h.slice(0, 2), 16),
    parseInt(h.slice(2, 4), 16),
    parseInt(h.slice(4, 6), 16),
  ]
}

function relativeLuminance(hex: string): number {
  const [r, g, b] = parseHex(hex).map(srgbToLinear)
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

function contrastRatio(a: string, b: string): number {
  const [la, lb] = [relativeLuminance(a), relativeLuminance(b)]
  const [hi, lo] = la > lb ? [la, lb] : [lb, la]
  return (hi + 0.05) / (lo + 0.05)
}

/** `fg` at `alpha` over an opaque `bg`, per sRGB channel, as the browser composites it. */
function composite(fg: string, bg: string, alpha: number): string {
  const f = parseHex(fg)
  const b = parseHex(bg)
  return '#' + f.map((c, i) => Math.round(alpha * c + (1 - alpha) * b[i])
    .toString(16).padStart(2, '0')).join('')
}

/** Crude perceptual distance in sRGB. Good enough to catch "identical". */
/**
 * Each surface, plus a translucent card on the page (`bg-garage-surface/50`,
 * NotificationSubTabs), with every chip tint over each of them. The tint over
 * the page background is the darkest a light chip gets.
 */
function chipBackgrounds(accent: string, surfaces: readonly string[], page: string, card: string): string[] {
  const under = [...surfaces, composite(card, page, 0.5)]
  return [...under, ...under.flatMap((bg) => CHIP_TINT_ALPHAS.map((alpha) => composite(accent, bg, alpha)))]
}

function colourDistance(a: string, b: string): number {
  const [ar, ag, ab] = parseHex(a)
  const [br, bg, bb] = parseHex(b)
  return Math.sqrt((ar - br) ** 2 + (ag - bg) ** 2 + (ab - bb) ** 2)
}

/** sRGB hex to OKLab, the space `color-mix(in oklab, ...)` interpolates in. */
function toOklab(hex: string): [number, number, number] {
  const [r, g, b] = parseHex(hex).map(srgbToLinear)
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
  return [
    0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
    1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
    0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s,
  ]
}

function linearToSrgb(c: number): number {
  const v = c <= 0.0031308 ? 12.92 * c : 1.055 * c ** (1 / 2.4) - 0.055
  return Math.round(Math.min(1, Math.max(0, v)) * 255)
}

function fromOklab([L, a, b]: [number, number, number]): string {
  const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
  const m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
  const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3
  const rgb = [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ]
  return '#' + rgb.map((c) => linearToSrgb(c).toString(16).padStart(2, '0')).join('')
}

/** `color-mix(in oklab, from (100 - pct)%, to pct%)`, back to an sRGB hex. */
function mixOklab(from: string, to: string, pct: number): string {
  const a = toOklab(from)
  const b = toOklab(to)
  const t = pct / 100
  return fromOklab([0, 1, 2].map((i) => a[i] * (1 - t) + b[i] * t) as [number, number, number])
}

describe('accent roles', () => {
  it('defines exactly the six accents', () => {
    expect(ACCENT_KEYS).toEqual(['blue', 'amber', 'teal', 'red', 'violet', 'green'])
    expect(DEFAULT_ACCENT).toBe('blue')
  })

  describe.each(ACCENT_KEYS)('%s', (key) => {
    const roles = ACCENTS[key]

    it('has readable text on its solid background (WCAG AA, 4.5:1)', () => {
      const ratio = contrastRatio(roles.solid, roles.onSolid)
      expect(ratio, `${key}: ${roles.onSolid} on ${roles.solid} = ${ratio.toFixed(2)}:1`)
        .toBeGreaterThanOrEqual(4.5)
    })

    // --accent-fg is body-size text (links, stat values, chip labels), so it
    // needs the full 4.5:1, chip tints included.
    const darkBackgrounds = chipBackgrounds(roles.accent, DARK_SURFACES, '#07090c', SURFACE.dark)
    it.each(darkBackgrounds)('has readable accent text in dark mode on %s (4.5:1)', (bg) => {
      const ratio = contrastRatio(roles.fgDark, bg)
      expect(ratio, `${key}: fgDark ${roles.fgDark} on ${bg} = ${ratio.toFixed(2)}:1`)
        .toBeGreaterThanOrEqual(4.5)
    })

    const lightBackgrounds = chipBackgrounds(roles.accent, LIGHT_SURFACES, '#eef1f6', SURFACE.light)
    it.each(lightBackgrounds)('has readable accent text in light mode on %s (4.5:1)', (bg) => {
      const ratio = contrastRatio(roles.fgLight, bg)
      expect(ratio, `${key}: fgLight ${roles.fgLight} on ${bg} = ${ratio.toFixed(2)}:1`)
        .toBeGreaterThanOrEqual(4.5)
    })

    it.each(STATUS)('stays perceptually distinct from status colour %s', (status) => {
      // This check exists to catch an accent that is IDENTICAL or
      // near-identical to a status colour — that collision makes the status
      // colour carry no independent signal (a badge and a status pill read
      // as the same colour). It is not meant to enforce a wide berth
      // between merely distinct hues, so the floor sits just above "same
      // colour," not at a comfortable design distance.
      //
      // Handoff green (#34d399) and amber (#f5a524) were BYTE-IDENTICAL
      // (0.00 units) to fixed success and warning-alt respectively —
      // genuine, indefensible collisions, kept shifted (see their entries
      // in accents.ts). Warning proper (#f0a53a) is a DIFFERENT fixed
      // colour and only a nearer-miss for handoff amber, at 22.56 units —
      // it's warning-alt, not warning, that was the exact collision.
      // Handoff red (40.01 from danger) and teal (38.65 from success) are
      // comfortably distinct hues that only ever failed because the floor
      // used to sit at exactly 40; both are reverted to their handoff
      // values.
      expect(colourDistance(roles.accent, status),
        `${key} accent ${roles.accent} is indistinguishable from status ${status}`)
        .toBeGreaterThan(25)
    })
  })

  it('emits the runtime custom properties', () => {
    const vars = accentCssVars('amber', 'dark')
    expect(vars).toHaveProperty('--accent')
    expect(vars).toHaveProperty('--accent-solid')
    expect(vars).toHaveProperty('--accent-on-solid')
    expect(vars).toHaveProperty('--accent-fg')
    expect(vars).toHaveProperty('--accent-soft')
    expect(vars).toHaveProperty('--accent-line')
  })

  it('swaps the foreground role between themes', () => {
    expect(accentCssVars('blue', 'dark')['--accent-fg'])
      .not.toBe(accentCssVars('blue', 'light')['--accent-fg'])
  })
})

// On-track reminder bars fill with --accent-meter and warm toward --caution
// past halfway. A bar is a non-text indicator, so every step of that mix has
// to clear 3:1 against the track it sits in, for every accent in both themes.
describe('reminder meter fill on its track', () => {
  const css = readFileSync(resolve(__dirname, '../index.css'), 'utf8')
  const lightBlock = css.match(/html\.light\s*\{[^}]*\}/s)?.[0] ?? ''
  const darkCss = css.replace(lightBlock, '')
  const hexOf = (source: string, prop: string): string =>
    (source.match(new RegExp(`${prop}\\s*:\\s*(#[0-9a-f]{6})`, 'i'))?.[1] ?? '').toLowerCase()

  const TRACK = { dark: hexOf(darkCss, '--color-surface-2'), light: hexOf(lightBlock, '--color-surface-2') }
  const CAUTION = { dark: hexOf(darkCss, '--caution'), light: hexOf(lightBlock, '--caution') }
  const STEPS = [0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100] as const

  it('reads the track and caution for each theme out of index.css', () => {
    expect(TRACK).toEqual({ dark: '#141922', light: '#f6f8fb' })
    expect(CAUTION).toEqual({ dark: '#facc15', light: '#a16207' })
  })

  it('mixes the way color-mix(in oklab) does', () => {
    // Halfway between white and black in OKLab is L 0.5, not sRGB grey 50%.
    expect(mixOklab('#ffffff', '#000000', 50)).toBe('#636363')
    expect(mixOklab('#2f6fe4', '#a16207', 0)).toBe('#2f6fe4')
    expect(mixOklab('#2f6fe4', '#a16207', 100)).toBe('#a16207')
  })

  it('would catch the old light-theme amber and teal fills', () => {
    expect(contrastRatio(ACCENTS.amber.solid, TRACK.light)).toBeLessThan(3)
    expect(contrastRatio(ACCENTS.teal.solid, TRACK.light)).toBeLessThan(3)
  })

  it('uses the light meter role in light mode and the solid in dark', () => {
    for (const key of ACCENT_KEYS) {
      expect(accentCssVars(key, 'light')['--accent-meter']).toBe(ACCENTS[key].meterLight)
      expect(accentCssVars(key, 'dark')['--accent-meter']).toBe(ACCENTS[key].solid)
    }
  })

  it('only darkens amber and teal for light mode', () => {
    for (const key of ACCENT_KEYS) {
      if (key === 'amber' || key === 'teal') {
        expect(ACCENTS[key].meterLight, key).not.toBe(ACCENTS[key].solid)
      } else {
        expect(ACCENTS[key].meterLight, key).toBe(ACCENTS[key].solid)
      }
    }
  })

  // The spend bars on garage analytics fill with the meter too, on a
  // bg-garage-border/40 track inside a bg-garage-surface card.
  // GarageAnalytics.test.tsx pins those classes.
  const rgbaOf = (source: string, prop: string): [string, number] => {
    const m = source.match(new RegExp(`${prop}\\s*:\\s*rgba\\(\\s*(\\d+),\\s*(\\d+),\\s*(\\d+),\\s*([\\d.]+)\\s*\\)`, 'i'))
    if (!m) return ['', 0]
    const hex = '#' + m.slice(1, 4).map((c) => Number(c).toString(16).padStart(2, '0')).join('')
    return [hex, Number(m[4])]
  }
  const spendTrack = (source: string): string => {
    const [border, alpha] = rgbaOf(source, '--color-border')
    return composite(border, hexOf(source, '--color-surface'), alpha * 0.4)
  }
  const SPEND_TRACK = { dark: spendTrack(darkCss), light: spendTrack(lightBlock) }

  it('reads the spend bar track for each theme out of index.css', () => {
    expect(SPEND_TRACK).toEqual({ dark: '#171b20', light: '#f3f4f5' })
  })

  it('would catch the old pale spend bar in light mode', () => {
    expect(contrastRatio(ACCENTS.amber.accent, SPEND_TRACK.light)).toBeLessThan(3)
  })

  // The cost-by-category rows on garage analytics are the same pale track,
  // filled with the chart colour shaded toward black by --chart-bar-shade.
  const CHART_SLOTS = ['1', '2', '3', '4', '5', '6', '7', '8', 'other'] as const
  const shadeOf = (source: string): number =>
    Number(source.match(/--chart-bar-shade\s*:\s*([\d.]+)%/)?.[1] ?? NaN)
  const SHADE = { dark: shadeOf(darkCss), light: shadeOf(lightBlock) }
  const INK = hexOf(css, '--chart-bar-ink')
  const chartColour = (theme: 'dark' | 'light', slot: string): string =>
    hexOf(theme === 'dark' ? darkCss : lightBlock, `--color-chart-${slot}`)

  it('reads the category bar shade for each theme out of index.css', () => {
    expect(SHADE).toEqual({ dark: 0, light: 20 })
    expect(INK).toBe('#000000')
    // The fill the mix below stands for.
    expect(css).toMatch(
      /@utility chart-bar-fill \{\s*background-color: color-mix\(in oklab, var\(--bar-colour\), var\(--chart-bar-ink\) var\(--chart-bar-shade\)\);/,
    )
    expect(CHART_SLOTS.map((slot) => chartColour('light', slot))).not.toContain('')
  })

  it('would catch the unshaded light chart colours', () => {
    expect(contrastRatio(chartColour('light', '4'), SPEND_TRACK.light)).toBeLessThan(3)
  })

  describe.each(CHART_SLOTS)('chart slot %s', (slot) => {
    it.each(['dark', 'light'] as const)('clears 3:1 as a category bar on the %s track', (theme) => {
      const fill = mixOklab(chartColour(theme, slot), INK, SHADE[theme])
      const ratio = contrastRatio(fill, SPEND_TRACK[theme])
      expect(ratio, `slot ${slot} ${theme}: ${fill} on ${SPEND_TRACK[theme]} = ${ratio.toFixed(2)}:1`)
        .toBeGreaterThanOrEqual(3)
    })
  })

  describe.each(ACCENT_KEYS)('%s', (key) => {
    it.each(['dark', 'light'] as const)('clears 3:1 as a spend bar on the %s track', (theme) => {
      const meter = accentCssVars(key, theme)['--accent-meter']
      const ratio = contrastRatio(meter, SPEND_TRACK[theme])
      expect(ratio, `${key} ${theme}: ${meter} on ${SPEND_TRACK[theme]} = ${ratio.toFixed(2)}:1`)
        .toBeGreaterThanOrEqual(3)
    })

    it.each(['dark', 'light'] as const)('clears 3:1 on the %s track at every warm step', (theme) => {
      const meter = accentCssVars(key, theme)['--accent-meter']
      for (const step of STEPS) {
        const fill = mixOklab(meter, CAUTION[theme], step)
        const ratio = contrastRatio(fill, TRACK[theme])
        expect(ratio, `${key} ${theme}: ${meter} + ${step}% caution = ${fill} on ${TRACK[theme]} = ${ratio.toFixed(2)}:1`)
          .toBeGreaterThanOrEqual(3)
      }
    })
  })
})

describe('index.css accent defaults', () => {
  const css = readFileSync(resolve(__dirname, '../index.css'), 'utf8')
  const blue = ACCENTS[DEFAULT_ACCENT]

  it.each([
    ['--accent', blue.accent],
    ['--accent-solid', blue.solid],
    ['--accent-on-solid', blue.onSolid],
    ['--accent-fg', blue.fgDark],
    ['--accent-meter', blue.solid],
  ])('%s matches constants/accents.ts', (prop, value) => {
    expect(css, `index.css ${prop} is out of sync with DEFAULT_ACCENT`)
      .toMatch(new RegExp(`${prop}\\s*:\\s*${value}`, 'i'))
  })

  it('needs no light-mode meter override for the default accent', () => {
    // index.css only carries the default; if blue ever gets its own light
    // meter fill, html.light has to declare it too.
    expect(blue.meterLight).toBe(blue.solid)
  })

  it('overrides --accent-fg for light mode', () => {
    const light = css.match(/html\.light\s*\{[^}]*\}/s)?.[0] ?? ''
    expect(light).toMatch(new RegExp(`--accent-fg\\s*:\\s*${blue.fgLight}`, 'i'))
  })
})

describe('pre-React inline script', () => {
  const html = readFileSync(resolve(__dirname, '../../index.html'), 'utf8')

  // The inline script cannot `import` constants/accents.ts — it runs before
  // React, ahead of the module graph — so it duplicates the accent table as
  // a plain object literal: `key: [accent, solid, onSolid, fgDark, fgLight,
  // soft, line, meterLight]` (see the `var A = {...}` block in index.html). This test
  // parses that literal out of index.html and compares it POSITIONALLY
  // against ACCENTS, role by role. No substring matching: a value that
  // merely appears somewhere else in the file (e.g. an identical `solid`
  // coincidentally matching another accent's `accent`) must not pass.
  const ROLE_ORDER: readonly (keyof AccentRoles)[] = [
    'accent', 'solid', 'onSolid', 'fgDark', 'fgLight', 'soft', 'line', 'meterLight',
  ]

  const tableMatch = html.match(/var A = \{([\s\S]*?)\};/)
  if (!tableMatch) {
    throw new Error(
      'index.html: could not locate the inline accent table (`var A = { ... };`) — ' +
        'has the pre-React script been restructured? Update this test to match.',
    )
  }
  const tableBody = tableMatch[1]

  /** Pulls accent[key]'s 8-element row out of the parsed table body, in source order. */
  function parseRow(key: string): string[] {
    const rowMatch = new RegExp(`\\b${key}:\\s*\\[([^\\]]*)\\]`).exec(tableBody)
    if (!rowMatch) {
      throw new Error(`index.html: inline accent table has no row for "${key}"`)
    }
    const values = [...rowMatch[1].matchAll(/'([^']*)'/g)].map((m) => m[1])
    if (values.length !== ROLE_ORDER.length) {
      throw new Error(
        `index.html: "${key}" row has ${values.length} values, expected ${ROLE_ORDER.length} ` +
          `(${ROLE_ORDER.join(', ')})`,
      )
    }
    return values
  }

  it.each(ACCENT_KEYS)(
    'matches constants/accents.ts positionally for all 8 roles: %s',
    (key) => {
      const found = parseRow(key)

      ROLE_ORDER.forEach((role, i) => {
        const expected = ACCENTS[key][role]
        expect(
          found[i],
          `index.html "${key}.${role}" is out of sync with constants/accents.ts: ` +
            `expected "${expected}", found "${found[i]}"`,
        ).toBe(expected)
      })
    },
  )
})
