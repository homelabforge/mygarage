import { describe, it, expect } from 'vitest'

import {
  BODY,
  OUTLINE_STROKE,
  STATUS_FIT_START,
  STATUS_FONT_FLOOR,
  STATUS_PAD,
  levelBaseline,
  nextStatusFit,
  statusBox,
  type StatusFit,
  type TankShape,
} from '../tankGeometry'

const SHAPES: TankShape[] = ['bottle', 'holding']

/** How far in from the outline's centre line the status must stay. */
const CLEARANCE = OUTLINE_STROKE / 2 + STATUS_PAD

/**
 * Whether a point is inside the shape's body shrunk by `inset` on every side.
 * Worked out here on its own, not with the module's maths: a rounded rect
 * shrunk by d keeps its corner centres and loses d off each radius.
 */
function insideBody(shape: TankShape, x: number, y: number, inset: number): boolean {
  const { x: left, y: top, width, height, rx } = BODY[shape]
  const right = left + width
  const bottom = top + height
  if (x < left + inset || x > right - inset || y < top + inset || y > bottom - inset) return false
  const cx = Math.min(Math.max(x, left + rx), right - rx)
  const cy = Math.min(Math.max(y, top + rx), bottom - rx)
  return Math.hypot(x - cx, y - cy) <= rx - inset + 1e-9
}

/** Points down both sides of a box, corners included. */
function sides({ x, y, width, height }: { x: number; y: number; width: number; height: number }): [number, number][] {
  const points: [number, number][] = []
  for (let step = 0; step <= 100; step += 1) {
    const at = y + (height * step) / 100
    points.push([x, at], [x + width, at])
  }
  return points
}

describe('statusBox', () => {
  it.each(SHAPES)('keeps the %s status inside the outline, clear of the stroke', (shape) => {
    const box = statusBox(shape)

    const outside = sides(box).filter(([x, y]) => !insideBody(shape, x, y, CLEARANCE))
    expect(outside).toEqual([])
  })

  it.each(SHAPES)('centres the %s status under the level', (shape) => {
    const box = statusBox(shape)

    expect(box.x + box.width / 2).toBeCloseTo(50, 1)
    // Below the level's baseline, so the two never overlap.
    expect(box.y).toBeGreaterThan(levelBaseline(shape))
  })

  it.each(SHAPES)('gives the %s status a whole-unit width', (shape) => {
    // The browser measures in whole units: a 75.8 box read as 76 and let a
    // word that wide through, to be clipped at 75.8.
    expect(Number.isInteger(statusBox(shape).width)).toBe(true)
  })

  it.each(SHAPES)('leaves the %s status room for two lines a word wide', (shape) => {
    // "Critical", "Hoch", "Alter / Messwert" sit at full size in this. Narrower
    // and every language would be shrinking.
    const box = statusBox(shape)

    expect(box.width).toBeGreaterThanOrEqual(70)
    expect(box.height).toBeGreaterThanOrEqual(24)
  })
})

describe('nextStatusFit', () => {
  const box = { boxWidth: 71, boxHeight: 24 }
  const fitsOneLine = { ...box, textWidth: 60, textHeight: 12 }
  const tooWide = { ...box, textWidth: 90, textHeight: 12 }

  /**
   * A stand-in for the browser: one word whose width follows the font and
   * the spacing between its letters, on one line. Steps until the function
   * says stop and returns where it stopped.
   */
  function settle(letters: number, emWidth: number): StatusFit {
    let fit = STATUS_FIT_START
    for (let step = 0; step < 50; step += 1) {
      const textWidth = Math.ceil(letters * (emWidth * fit.fontSize + fit.letterSpacing))
      const next = nextStatusFit(fit, { ...box, textWidth, textHeight: 12 })
      if (!next) return fit
      fit = next
    }
    throw new Error('never settled')
  }

  it('leaves a status that fits alone', () => {
    expect(nextStatusFit(STATUS_FIT_START, fitsOneLine)).toBeNull()
    // Two full lines fill the box exactly, and that fits too.
    expect(nextStatusFit(STATUS_FIT_START, { ...box, textWidth: 71, textHeight: 24 })).toBeNull()
  })

  it('drops the letter-spacing before it touches the size', () => {
    expect(nextStatusFit(STATUS_FIT_START, tooWide)).toEqual({ ...STATUS_FIT_START, letterSpacing: 0 })
  })

  it('then steps the size down by half a unit', () => {
    const unspaced = { ...STATUS_FIT_START, letterSpacing: 0 }

    expect(nextStatusFit(unspaced, tooWide)).toEqual({ ...unspaced, fontSize: STATUS_FIT_START.fontSize - 0.5 })
  })

  it('shrinks a box too short for its lines too', () => {
    // Three lines in a two-line box.
    const tooTall = { ...box, textWidth: 60, textHeight: 36 }

    expect(nextStatusFit(STATUS_FIT_START, tooTall)).toEqual({ ...STATUS_FIT_START, letterSpacing: 0 })
  })

  it('never goes under the floor, and breaks the word there as a last resort', () => {
    const atFloor = { fontSize: STATUS_FONT_FLOOR, letterSpacing: 0, breakAnywhere: false }
    const justAbove = { ...atFloor, fontSize: STATUS_FONT_FLOOR + 0.25 }

    expect(nextStatusFit(justAbove, tooWide)).toEqual(atFloor)
    expect(nextStatusFit(atFloor, tooWide)).toEqual({ ...atFloor, breakAnywhere: true })
    // Nothing left to give.
    expect(nextStatusFit({ ...atFloor, breakAnywhere: true }, tooWide)).toBeNull()
  })

  it('shrinks "КРИТИЧЕСКИЙ" until it fits the bottle, unspaced', () => {
    // 11 capitals at about 0.7 em: 96 wide as it starts, 85 without the spacing.
    const fit = settle(11, 0.7)

    expect(fit.letterSpacing).toBe(0)
    expect(fit.fontSize).toBeLessThan(STATUS_FIT_START.fontSize)
    expect(fit.fontSize).toBeGreaterThanOrEqual(STATUS_FONT_FLOOR)
    expect(fit.breakAnywhere).toBe(false)
    expect(Math.ceil(11 * 0.7 * fit.fontSize)).toBeLessThanOrEqual(box.boxWidth)
  })

  it('keeps a word that only needed its spacing back at full size', () => {
    // 64 wide unspaced, 73 spaced: just over the box.
    const fit = settle(9, 0.65)

    expect(fit).toEqual({ ...STATUS_FIT_START, letterSpacing: 0 })
  })

  it('breaks a word that is still too wide at the floor', () => {
    const fit = settle(30, 0.7)

    expect(fit).toEqual({ fontSize: STATUS_FONT_FLOOR, letterSpacing: 0, breakAnywhere: true })
  })
})
