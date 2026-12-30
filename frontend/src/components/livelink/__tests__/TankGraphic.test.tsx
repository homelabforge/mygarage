import { describe, it, expect, vi } from 'vitest'
import { act, render, screen } from '@testing-library/react'

import TankGraphic from '../TankGraphic'
import { statusBox } from '../tankGeometry'

/** The fill is the only rect clipped to the body. */
const fillOf = (container: HTMLElement): SVGRectElement | null =>
  container.querySelector('rect[clip-path]')

/** The body the fill is clipped to. */
const bodyOf = (container: HTMLElement): SVGRectElement | null => container.querySelector('clipPath rect')

const sizeOf = (rect: Element): { width: number; height: number } => ({
  width: Number(rect.getAttribute('width')),
  height: Number(rect.getAttribute('height')),
})

/** The body's height in the viewBox; the fill is a share of it. */
const BODY_HEIGHT = 116

/**
 * Lays every status out `text` wide in a `box`-wide box, one line high, at any
 * size. jsdom measures nothing, so this is the only way the fit ever moves.
 */
function measureAs(text: number, box = 71): () => void {
  const spies = [
    vi.spyOn(HTMLElement.prototype, 'scrollWidth', 'get').mockReturnValue(text),
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(box),
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(12),
  ]
  return () => spies.forEach((spy) => spy.mockRestore())
}

/** A FontFaceSet stand-in whose `ready` the test settles, counting reads. */
function fakeFonts(): { fonts: EventTarget; land: () => void; readyReads: () => number } {
  let reads = 0
  let land: () => void = () => {}
  let ready = new Promise<void>((resolve) => (land = resolve))
  const fonts = new EventTarget()
  Object.defineProperty(fonts, 'ready', {
    get: () => {
      reads += 1
      return ready
    },
  })
  Object.defineProperty(document, 'fonts', { configurable: true, value: fonts })
  return {
    fonts,
    land: () => {
      land()
      ready = new Promise<void>((resolve) => (land = resolve))
    },
    readyReads: () => reads,
  }
}

const CRITICAL = 'Критический'

describe('TankGraphic', () => {
  it('fills to the level, from the bottom', () => {
    const { container } = render(<TankGraphic level={72} tone="accent" label="Level 72%" />)

    const fill = fillOf(container)!
    expect(Number(fill.getAttribute('height'))).toBeCloseTo(BODY_HEIGHT * 0.72)
    expect(screen.getByText('72%')).toBeInTheDocument()
    expect(screen.getByRole('img', { name: 'Level 72%' })).toBeInTheDocument()
  })

  it.each([
    // `primary` is the accent's utility: `--color-primary` is `var(--accent)`.
    ['accent', 'fill-primary'],
    ['warning', 'fill-warning'],
    ['danger', 'fill-danger'],
    // An old level: the fill steps back, so it doesn't read as live.
    ['muted', 'fill-text-faint'],
  ] as const)('fills in the %s colour it is given', (tone, fill) => {
    const { container } = render(<TankGraphic level={50} tone={tone} label="level" />)

    expect(fillOf(container)).toHaveClass(fill)
  })

  it('writes the word it is given under the level, and nothing without one', () => {
    const low = render(<TankGraphic level={18} tone="warning" status="Low" label="Level 18%, low" />)
    expect(screen.getByText('Low')).toBeInTheDocument()
    low.unmount()

    const { container } = render(<TankGraphic level={60} tone="accent" label="Level 60%" />)
    // The level is the only text: no empty second line.
    expect(container.querySelectorAll('text')).toHaveLength(1)
  })

  it.each([
    ['ru', 'Устаревшее показание'],
    ['uk', 'Застаріле показання'],
    ['it', 'Lettura vecchia'],
    ['de', 'Alter Messwert'],
    ['en', 'Old reading'],
  ])('wraps a long status (%s) inside the tank instead of one fixed SVG line', (_lang, status) => {
    // An SVG <text> never wraps, and the svg clips it: the shipped de, it,
    // uk and ru words for an old reading ran off both sides. HTML in the
    // picture wraps at its spaces.
    const { container } = render(<TankGraphic level={40} tone="warning" status={status} label="Level 40%" />)

    const word = screen.getByText(status)
    expect(word.closest('text')).toBeNull()
    expect(word.closest('foreignObject')).not.toBeNull()
    // Between words only: a word too wide shrinks instead (jsdom can't measure, so it starts here).
    expect(word).toHaveStyle({ whiteSpace: 'normal', overflowWrap: 'normal', fontSize: '11px' })
    // The level is still the only SVG text.
    expect(container.querySelectorAll('text')).toHaveLength(1)
  })

  it.each(['bottle', 'holding'] as const)('puts the %s status in the box inside its outline', (shape) => {
    // The old box was the whole picture's width, so "Критический" ran past the bottle's sides.
    render(<TankGraphic shape={shape} level={8} tone="danger" status="Критический" label="Level 8%" />)

    const box = screen.getByText('Критический').closest('foreignObject')!
    const expected = statusBox(shape)
    expect(box).toHaveAttribute('x', String(expected.x))
    expect(box).toHaveAttribute('y', String(expected.y))
    expect(box).toHaveAttribute('width', String(expected.width))
    expect(box).toHaveAttribute('height', String(expected.height))
    // Hidden: the role="img" label already says it.
    expect(box).toHaveAttribute('aria-hidden', 'true')
  })

  it('measures the status again once a web font lands, on ready rather than loadingdone', async () => {
    // WebKit fires `loading` for a CSS @font-face but never `loadingdone`, so a
    // fit measured on the fallback font stayed too wide on the iPad.
    const fonts = Object.assign(new EventTarget(), { ready: Promise.resolve() as Promise<unknown> })
    Object.defineProperty(document, 'fonts', { configurable: true, value: fonts })
    let measured = 0
    const scrollWidth = vi.spyOn(Element.prototype, 'scrollWidth', 'get').mockImplementation(() => {
      measured += 1
      return 0
    })
    try {
      render(<TankGraphic level={8} tone="danger" status="Критический" label="Level 8%" />)
      await act(async () => {})
      const before = measured

      let landed!: () => void
      fonts.ready = new Promise((resolve) => {
        landed = () => resolve(fonts)
      })
      act(() => {
        fonts.dispatchEvent(new Event('loading'))
      })
      // Nothing while it's still loading.
      expect(measured).toBe(before)

      await act(async () => landed())
      expect(measured).toBeGreaterThan(before)
    } finally {
      scrollWidth.mockRestore()
      Reflect.deleteProperty(document, 'fonts')
    }
  })

  it('shrinks a word too wide for its box down to the floor, then breaks it there', () => {
    // 90 wide in a 71 box at every size: spacing, then size, then the break.
    const restore = measureAs(90)
    try {
      render(<TankGraphic level={8} tone="danger" status={CRITICAL} label="Level 8%" />)

      expect(screen.getByText(CRITICAL)).toHaveStyle({ fontSize: '7px', overflowWrap: 'anywhere' })
    } finally {
      restore()
    }
  })

  it('starts a new status over at full size', () => {
    // Without a fresh start a short word would keep the long one's floor.
    let restore = measureAs(90)
    try {
      const { rerender } = render(<TankGraphic level={8} tone="danger" status={CRITICAL} label="Level 8%" />)
      expect(screen.getByText(CRITICAL)).toHaveStyle({ fontSize: '7px' })
      restore()
      restore = measureAs(60)

      rerender(<TankGraphic level={8} tone="danger" status="Низкий" label="Level 8%" />)

      expect(screen.getByText('Низкий')).toHaveStyle({ fontSize: '11px', letterSpacing: '1px', overflowWrap: 'normal' })
    } finally {
      restore()
    }
  })

  it('starts over when a font that was loading as it mounted lands', async () => {
    // The `loading` came before the mount, so only the check on mount waits for it.
    const { land } = fakeFonts()
    let restore = measureAs(90)
    try {
      render(<TankGraphic level={8} tone="danger" status={CRITICAL} label="Level 8%" />)
      expect(screen.getByText(CRITICAL)).toHaveStyle({ fontSize: '7px' })
      restore()
      restore = measureAs(60)

      await act(async () => land())

      expect(screen.getByText(CRITICAL)).toHaveStyle({ fontSize: '11px', overflowWrap: 'normal' })
    } finally {
      restore()
      Reflect.deleteProperty(document, 'fonts')
    }
  })

  it('stops listening for fonts once it unmounts', async () => {
    const { fonts, land, readyReads } = fakeFonts()
    let measured = 0
    const scrollWidth = vi.spyOn(HTMLElement.prototype, 'scrollWidth', 'get').mockImplementation(() => {
      measured += 1
      return 0
    })
    try {
      const { unmount } = render(<TankGraphic level={8} tone="danger" status={CRITICAL} label="Level 8%" />)
      unmount()
      const reads = readyReads()
      const measures = measured

      await act(async () => land())
      act(() => {
        fonts.dispatchEvent(new Event('loading'))
      })
      await act(async () => land())

      expect(readyReads()).toBe(reads)
      expect(measured).toBe(measures)
    } finally {
      scrollWidth.mockRestore()
      Reflect.deleteProperty(document, 'fonts')
    }
  })

  it('draws an empty tank before the first reading', () => {
    const { container } = render(<TankGraphic level={null} tone="accent" label="Level not reported yet" />)

    expect(fillOf(container)).toBeNull()
    expect(screen.getByText('--')).toBeInTheDocument()
  })

  it('never draws past full or below empty', () => {
    const over = render(<TankGraphic level={104} tone="accent" label="level" />)
    expect(Number(fillOf(over.container)!.getAttribute('height'))).toBeCloseTo(BODY_HEIGHT)
    over.unmount()

    const under = render(<TankGraphic level={-3} tone="danger" label="level" />)
    expect(Number(fillOf(under.container)!.getAttribute('height'))).toBe(0)
  })

  it('draws an upright bottle unless told otherwise (guard)', () => {
    // Guard: passes on main, where every tank is the bottle. Its pair is the holding test below.
    const { container } = render(<TankGraphic level={50} tone="accent" label="level" />)

    const body = sizeOf(bodyOf(container)!)
    expect(body.height).toBeGreaterThan(body.width)
  })

  it('draws a holding tank as a squat box, filled to the level of its own body', () => {
    const { container } = render(<TankGraphic shape="holding" level={50} tone="warning" label="Level 50%" />)

    const body = sizeOf(bodyOf(container)!)
    expect(body.width).toBeGreaterThan(body.height)
    expect(Number(fillOf(container)!.getAttribute('height'))).toBeCloseTo(body.height * 0.5)
    expect(fillOf(container)).toHaveClass('fill-warning')
    // The bottle's viewBox, so the card around it doesn't move.
    expect(container.querySelector('svg')).toHaveAttribute('viewBox', '0 0 100 170')
    expect(screen.getByText('50%')).toBeInTheDocument()
  })

  it('never fills a holding tank past its own top', () => {
    const { container } = render(<TankGraphic shape="holding" level={130} tone="danger" label="level" />)

    const body = sizeOf(bodyOf(container)!)
    expect(body.width).toBeGreaterThan(body.height)
    expect(Number(fillOf(container)!.getAttribute('height'))).toBeCloseTo(body.height)
  })
})
