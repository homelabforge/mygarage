/**
 * Where things sit in TankGraphic's picture, in viewBox units (0 0 100 170),
 * and how its status word shrinks to fit. Pure numbers, so they're testable
 * without a layout engine.
 */

export type TankShape = 'bottle' | 'holding'

export interface Box {
  x: number
  y: number
  width: number
  height: number
}

interface Body extends Box {
  /** Corner radius; the rect's `ry` follows it. */
  rx: number
}

/** Each picture's body, as a `<rect>` takes it. */
export const BODY: Readonly<Record<TankShape, Body>> = {
  bottle: { x: 10, y: 34, width: 80, height: 116, rx: 30 },
  holding: { x: 6, y: 46, width: 88, height: 80, rx: 16 },
}

/** The body outline's stroke width. */
export const OUTLINE_STROKE = 2.5

/** Clear space between the status and the inside of the outline. */
export const STATUS_PAD = 2

/** The status's size and spacing before anything shrinks. */
const STATUS_FONT = 11
const STATUS_LETTER_SPACING = 1
/** A line at the starting size. */
const STATUS_LINE = 12
/** As a ratio, so the lines shrink with the font. */
export const STATUS_LINE_HEIGHT = STATUS_LINE / STATUS_FONT
/** Lines the box holds at the starting size. Every shipped status is one or two words. */
const STATUS_LINES = 2

/** How small a word gets before it breaks instead, and how fast it gets there. */
export const STATUS_FONT_FLOOR = 7
const STATUS_FONT_STEP = 0.5

/**
 * How far up the level and status move from their places by the middle. The
 * holding tank is short, so its status would reach into the bottom corners:
 * 4 up buys it about 11 units of width. The bottle's status dips 8 units into
 * its corners too, but they're big, so that costs it only about 2.5 units of
 * width and it stays put.
 */
const LIFT: Record<TankShape, number> = { bottle: 0, holding: 4 }

/** The middle of the body, where the bottle's seam runs. */
export function bodyMiddle(shape: TankShape): number {
  const body = BODY[shape]
  return body.y + body.height / 2
}

/** The level's ("72%") baseline. */
export function levelBaseline(shape: TankShape): number {
  return bodyMiddle(shape) + 6 - LIFT[shape]
}

/**
 * How far in from the body's side the status can start at height y and still
 * keep `clearance` from the outline's centre line. That's the body shrunk by
 * the clearance: the same corner centres, the radius less the clearance. The
 * straight sides give the clearance itself; in a corner, more.
 */
function bodyInset(body: Body, y: number, clearance: number): number {
  const radius = body.rx - clearance
  const dy = Math.max(body.y + body.rx - y, y - (body.y + body.height - body.rx), 0)
  if (dy >= radius) return body.width / 2
  return body.rx - Math.sqrt(radius * radius - dy * dy)
}

/**
 * The box the status goes in: two lines under the level, as wide as the
 * inside of the outline allows at the narrower end of those lines, with the
 * padding all round. The inset only grows into a corner, so one end or the
 * other is the narrowest.
 *
 * The width is floored to a whole unit and the box centred on the body. The
 * browser measures widths in whole units, so a 75.8 box read as 76 and let a
 * word clip at its edge.
 */
export function statusBox(shape: TankShape): Box {
  const body = BODY[shape]
  const y = bodyMiddle(shape) + 12 - LIFT[shape]
  const height = STATUS_LINES * STATUS_LINE
  const clearance = OUTLINE_STROKE / 2 + STATUS_PAD
  const inset = Math.max(bodyInset(body, y, clearance), bodyInset(body, y + height, clearance))
  const width = Math.floor(body.width - 2 * inset)
  return { x: body.x + (body.width - width) / 2, y, width, height }
}

/** The status's current size. */
export interface StatusFit {
  /** In viewBox units. */
  fontSize: number
  letterSpacing: number
  /** The last resort at the floor: break inside the word rather than run past the outline. */
  breakAnywhere: boolean
}

export const STATUS_FIT_START: StatusFit = {
  fontSize: STATUS_FONT,
  letterSpacing: STATUS_LETTER_SPACING,
  breakAnywhere: false,
}

/** What the browser laid out, in the status's own units. */
export interface StatusMeasure {
  /** The widest line, a word too long for the box included (`scrollWidth`). */
  textWidth: number
  /** The box's width (`clientWidth`). */
  boxWidth: number
  /**
   * The lines' height as laid out (`offsetHeight`). Not `scrollHeight`: that
   * counts the glyphs poking past their 12-unit lines, so two lines read 25.
   */
  textHeight: number
  /** The box's height. */
  boxHeight: number
}

/**
 * The next step down for a status that doesn't fit its box, or null once it
 * fits or there's nothing left to give. The letter-spacing goes first, then
 * the size in half steps to the floor, then the word breaks.
 */
export function nextStatusFit(fit: StatusFit, measured: StatusMeasure): StatusFit | null {
  const fits = measured.textWidth <= measured.boxWidth && measured.textHeight <= measured.boxHeight
  if (fits) return null
  if (fit.letterSpacing > 0) return { ...fit, letterSpacing: 0 }
  if (fit.fontSize > STATUS_FONT_FLOOR) {
    return { ...fit, fontSize: Math.max(STATUS_FONT_FLOOR, fit.fontSize - STATUS_FONT_STEP) }
  }
  if (!fit.breakAnywhere) return { ...fit, breakAnywhere: true }
  return null
}
