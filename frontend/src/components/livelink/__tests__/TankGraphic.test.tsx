import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'

import TankGraphic from '../TankGraphic'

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
    // picture wraps at its spaces, so any word fits.
    const { container } = render(<TankGraphic level={40} tone="warning" status={status} label="Level 40%" />)

    const word = screen.getByText(status)
    expect(word.closest('text')).toBeNull()
    expect(word.closest('foreignObject')).not.toBeNull()
    expect(word).toHaveStyle({ whiteSpace: 'normal', overflowWrap: 'anywhere' })
    // The level is still the only SVG text.
    expect(container.querySelectorAll('text')).toHaveLength(1)
    // As wide as the picture, so a short status stays on one line.
    expect(Number(word.closest('foreignObject')!.getAttribute('width'))).toBeGreaterThanOrEqual(96)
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
