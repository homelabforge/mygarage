import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import type { CSSProperties, ReactElement } from 'react'

import { formatAtPrecision } from '@/utils/unitFormat'
import type { TankTone } from '@/utils/sensorReadings'

import {
  BODY,
  OUTLINE_STROKE,
  STATUS_FIT_START,
  STATUS_LINE_HEIGHT,
  bodyMiddle,
  levelBaseline,
  nextStatusFit,
  statusBox,
  type Box,
  type StatusFit,
  type TankShape,
} from './tankGeometry'

export type { TankShape } from './tankGeometry'

/**
 * A tank filled to its level, in one of two pictures:
 *
 * - `bottle`, an upright propane bottle: collar and valve on top, a domed
 *   body, a foot ring.
 * - `holding`, a squat rounded box for water: a fill inlet on top and a drain
 *   valve underneath.
 *
 * Both share one viewBox, so a card doesn't move with the picture. The fill
 * is the body's own shape clipped to the level, so it follows the corners
 * instead of squaring them off.
 *
 * Drawn from theme tokens, so it reads in both themes.
 */

interface Props {
  /** Percent, 0 to 100. Null before the first reading. */
  level: number | null
  /** The fill's colour, from the tank's own alert lines. */
  tone: TankTone
  /** Which picture. The bottle unless told otherwise. */
  shape?: TankShape
  /** A word under the level ("Low") once a line is crossed. Wraps when it's long, shrinks when one word is too wide. */
  status?: string | null
  /** What a screen reader hears, e.g. "Level 72%". */
  label: string
  className?: string
}

const FILL_CLASS: Record<TankTone, string> = {
  // `--color-primary` is `var(--accent)`, so this follows the accent setting.
  accent: 'fill-primary',
  warning: 'fill-warning',
  danger: 'fill-danger',
  muted: 'fill-text-faint',
}

/** The bottle's collar with its two hand holes, and the valve under it. */
function BottleTop(): ReactElement {
  return (
    <>
      <rect x="26" y="4" width="48" height="26" rx="8" className="fill-surface-2 stroke-text-faint" strokeWidth="2" />
      <rect x="34" y="10" width="12" height="11" rx="4" className="fill-surface stroke-text-faint" strokeWidth="1.5" />
      <rect x="54" y="10" width="12" height="11" rx="4" className="fill-surface stroke-text-faint" strokeWidth="1.5" />
      <rect x="44" y="26" width="12" height="10" rx="2" className="fill-text-faint" />
    </>
  )
}

/** The bottle's foot ring. */
function BottleFoot(): ReactElement {
  return <rect x="22" y="150" width="56" height="16" rx="3" className="fill-surface-2 stroke-text-faint" strokeWidth="2" />
}

/**
 * The holding tank's fill inlet on top, off centre the way most are plumbed,
 * and its drain underneath: a short pipe, the valve and its handle. Drawn
 * before the body, which then covers where the pipes meet it.
 */
function HoldingFittings(): ReactElement {
  return (
    <>
      <rect x="58" y="30" width="14" height="18" className="fill-surface-2 stroke-text-faint" strokeWidth="2" />
      <rect x="53" y="24" width="24" height="8" rx="2" className="fill-text-faint" />
      <rect x="44" y="122" width="12" height="18" className="fill-surface-2 stroke-text-faint" strokeWidth="2" />
      <rect x="36" y="140" width="28" height="14" rx="3" className="fill-surface-2 stroke-text-faint" strokeWidth="2" />
      <rect x="64" y="144" width="20" height="6" rx="2" className="fill-text-faint" />
      <rect x="45" y="154" width="10" height="10" className="fill-surface-2 stroke-text-faint" strokeWidth="2" />
    </>
  )
}

/**
 * The status's look at a fit. Size and spacing only: WebKit draws a
 * foreignObject's HTML in the wrong place under transform, position, opacity
 * or overflow, so none of those go here.
 */
function statusStyle(fit: StatusFit): CSSProperties {
  return {
    fontSize: fit.fontSize,
    lineHeight: STATUS_LINE_HEIGHT,
    letterSpacing: fit.letterSpacing,
    textAlign: 'center',
    whiteSpace: 'normal',
    overflowWrap: fit.breakAnywhere ? 'anywhere' : 'normal',
  }
}

/**
 * The status under the level. HTML, not an SVG `<text>`, so it wraps. Its box
 * is the inside of the outline where it sits (`statusBox`): the old one was
 * the whole picture's width, so "Критический" ran past the bottle's sides.
 * A long status wraps at its spaces; a word still too wide for the box is
 * measured after layout and steps down (`nextStatusFit`) before paint.
 *
 * It starts over when a web font lands: until then the widths were the
 * fallback's. The parent keys it on the words, so new words start over too.
 */
function StatusText({ box, text }: { box: Box; text: string }): ReactElement {
  const ref = useRef<HTMLDivElement>(null)
  const [fit, setFit] = useState<StatusFit>(STATUS_FIT_START)

  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    const next = nextStatusFit(fit, {
      textWidth: el.scrollWidth,
      boxWidth: el.clientWidth,
      textHeight: el.offsetHeight,
      boxHeight: box.height,
    })
    if (next) setFit(next)
  }, [fit, box.height])

  useEffect(() => {
    // jsdom has no FontFaceSet.
    const fonts = document.fonts as FontFaceSet | undefined
    if (!fonts) return
    let live = true
    // A copy, so it re-renders even when the fit is still the start.
    const restart = (): void => {
      if (live) setFit({ ...STATUS_FIT_START })
    }
    // On ready, not loadingdone: WebKit never fires that for a CSS @font-face.
    // Once now for a font that landed before this mounted, then after every load.
    const afterLoad = (): void => {
      void fonts.ready.then(restart)
    }
    afterLoad()
    fonts.addEventListener('loading', afterLoad)
    return () => {
      live = false
      fonts.removeEventListener('loading', afterLoad)
    }
  }, [])

  return (
    <foreignObject {...box} aria-hidden="true">
      <div ref={ref} className="text-text font-semibold uppercase" style={statusStyle(fit)}>
        {text}
      </div>
    </foreignObject>
  )
}

export default function TankGraphic({
  level,
  tone,
  shape = 'bottle',
  status,
  label,
  className,
}: Props): ReactElement {
  const clipId = `tank-${useId().replace(/:/g, '')}`
  const body = BODY[shape]
  const holding = shape === 'holding'
  const clamped = level == null ? null : Math.min(100, Math.max(0, level))
  const fillHeight = clamped == null ? 0 : (body.height * clamped) / 100
  const middle = bodyMiddle(shape)

  return (
    <svg viewBox="0 0 100 170" role="img" aria-label={label} className={className}>
      <defs>
        <clipPath id={clipId}>
          <rect {...body} />
        </clipPath>
      </defs>

      {holding ? <HoldingFittings /> : <BottleTop />}

      {/* Body, fill, outline: in that order so the outline stays crisp. */}
      <rect {...body} className="fill-surface-2" />
      {clamped != null ? (
        <rect
          x={body.x}
          y={body.y + body.height - fillHeight}
          width={body.width}
          height={fillHeight}
          clipPath={`url(#${clipId})`}
          className={FILL_CLASS[tone]}
          opacity="0.85"
        />
      ) : null}
      {holding ? null : (
        // The bottle's weld seam.
        <line
          x1={body.x}
          x2={body.x + body.width}
          y1={middle}
          y2={middle}
          className="stroke-text-faint"
          strokeWidth="1"
          strokeDasharray="3 3"
          opacity="0.5"
        />
      )}
      <rect {...body} fill="none" className="stroke-text-mute" strokeWidth={OUTLINE_STROKE} />

      {holding ? null : <BottleFoot />}

      <text
        x="50"
        y={levelBaseline(shape)}
        textAnchor="middle"
        className="fill-text font-mono font-bold"
        fontSize="20"
        aria-hidden="true"
      >
        {clamped == null ? '--' : `${formatAtPrecision(clamped, 0)}%`}
      </text>
      {status ? <StatusText key={`${shape}:${status}`} box={statusBox(shape)} text={status} /> : null}
    </svg>
  )
}
