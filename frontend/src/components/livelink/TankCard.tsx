import { useId } from 'react'
import type { ReactElement } from 'react'
import type { TFunction } from 'i18next'
import { useTranslation } from 'react-i18next'

import { Mono } from '@/components/ui'
import type { LiveSensor, TankContents, TelemetryLatestValue } from '@/types/livelink'
import { timeAgo } from '@/utils/dateUtils'
import { parseAPITimestampMs } from '@/utils/parseAPITimestamp'
import {
  formatSensorReading,
  levelIsOld,
  readingTone,
  sensorReadingName,
  tankContent,
  tankLevelTone,
  type TankTone,
} from '@/utils/sensorReadings'
import { getParamDisplayName } from '@/utils/telemetryUnits'
import type { UnitFormat } from '@/utils/unitFormat'
import TankGraphic, { type TankShape } from './TankGraphic'

/**
 * One tank on the Live tab: the tank filled to its level, and the sensor's
 * other readings beside it under short names ("Sensor heard", not "Tank 1
 * sensor heard": the card already says which tank). A propane bottle is drawn
 * as one; water, fresh or waste, as a holding tank.
 *
 * The show-on-dashboard switches from Settings still apply. A hidden reading
 * leaves the list; a hidden level takes the tank graphic with it. The colours
 * follow the tank's own alert lines, also set in Settings, and past no line
 * the tank is the user's accent.
 *
 * A crossed line is also said in words, on the tank and to a screen reader.
 * The amber and red accents fill a normal tank in nearly the alert's own
 * colour, so colour alone cannot carry it. A level that hasn't been measured
 * since (`levelIsOld`) says so instead, and is drawn grey unless it's past a
 * line: then it keeps the line's colour, and its label names the line, so a
 * tank that crossed Critical and then lost its echo can't go quiet.
 */

/** Which picture each contents gets. Keyed by the generated union, so a new value fails tsc here. */
const TANK_SHAPE: Record<TankContents, TankShape> = {
  propane: 'bottle',
  fresh_water: 'holding',
  grey_water: 'holding',
  black_water: 'holding',
}

/** The word for a crossed line ("Low"), or null past none. */
function bandWord(band: TelemetryLatestValue['alert_band'], t: TFunction): string | null {
  switch (band) {
    case 'critical':
    case 'critical_high':
      return t('livelink.tankCritical')
    case 'low':
      return t('livelink.tankLow')
    case 'high':
      return t('livelink.tankHigh')
    default:
      return null
  }
}

/**
 * The word on the tank once a line is crossed, and what a screen reader hears.
 * Literal keys, one call each, so the i18n gate can see every one.
 */
function describeLevel(
  fill: TelemetryLatestValue | undefined,
  fillAt: number | undefined,
  old: boolean,
  t: TFunction,
): { status: string | null; label: string } {
  if (!fill) return { status: null, label: t('livelink.tankLevelUnknown') }
  const level = Math.round(fill.value)
  const band = bandWord(fill.alert_band, t)
  if (old) {
    // "Old" beats the band's word on the tank, but the label says both, since
    // colour alone can't carry an alert. Two sentences, so no language has to
    // fit the band into the age's phrase.
    const age = fillAt !== undefined ? timeAgo(fillAt) : ''
    const label = t('livelink.tankLevelOld', { level, age })
    return { status: t('livelink.tankOld'), label: band ? `${band}. ${label}` : label }
  }
  switch (fill.alert_band) {
    case 'critical':
    case 'critical_high':
      return { status: band, label: t('livelink.tankLevelCritical', { level }) }
    case 'low':
      return { status: band, label: t('livelink.tankLevelLow', { level }) }
    case 'high':
      return { status: band, label: t('livelink.tankLevelHigh', { level }) }
    default:
      return { status: null, label: t('livelink.tankLevel', { level }) }
  }
}

/** The tank's colour. An old level goes grey only while it's past no line. */
function levelTone(fill: TelemetryLatestValue | undefined, old: boolean): TankTone {
  const tone = tankLevelTone(fill?.alert_band)
  return old && tone === 'accent' ? 'muted' : tone
}

interface Props {
  sensor: LiveSensor
  /** The vehicle's latest values, by param_key. */
  values: ReadonlyMap<string, TelemetryLatestValue>
  unitFormat: UnitFormat
}

export default function TankCard({ sensor, values, unitFormat }: Props): ReactElement {
  const { t } = useTranslation('vehicles')
  const headingId = useId()
  // Each reading's server time, parsed once for the age line, the level's age
  // and the old-level check. The fill and stale keys are among the readings.
  const times = new Map<string, number>()
  for (const reading of sensor.readings ?? []) {
    const ms = parseAPITimestampMs(values.get(reading.param_key)?.timestamp)
    if (ms !== null) times.set(reading.param_key, ms)
  }
  const newest = times.size > 0 ? Math.max(...times.values()) : null
  const fill = sensor.fill_key ? values.get(sensor.fill_key) : undefined
  const fillAt = sensor.fill_key ? times.get(sensor.fill_key) : undefined
  const old = levelIsOld(
    fillAt,
    sensor.stale_key ? values.get(sensor.stale_key) : undefined,
    sensor.stale_key ? times.get(sensor.stale_key) : undefined,
  )
  const { drawsTank, rows } = tankContent(sensor, values)
  const { status, label } = describeLevel(fill, fillAt, old, t)
  // No contents, or one this build doesn't know, gets the bottle.
  const shape = sensor.tank_contents ? TANK_SHAPE[sensor.tank_contents] : undefined

  return (
    <section
      aria-labelledby={headingId}
      className={`rounded-card border border-border bg-surface p-4 ${sensor.online ? '' : 'opacity-70'}`}
    >
      <header className="mb-3 flex items-center justify-between gap-3">
        <h3 id={headingId} className="truncate text-base font-semibold text-text">
          {sensor.label}
        </h3>
        <span className="flex shrink-0 items-center gap-1.5 text-xs text-text-mute">
          <span
            aria-hidden="true"
            className={`h-2 w-2 rounded-full ${sensor.online ? 'bg-success' : 'bg-danger'}`}
          />
          {sensor.online ? t('livelink.statusConnected') : t('livelink.statusDeviceOffline')}
        </span>
      </header>

      <div className="flex items-center gap-5">
        {drawsTank ? (
          // About 30% bigger from sm up. A phone keeps the small one, or the readings beside it truncate.
          <TankGraphic
            level={fill?.value ?? null}
            tone={levelTone(fill, old)}
            shape={shape}
            status={status}
            label={label}
            className="h-40 w-24 shrink-0 sm:h-52 sm:w-32"
          />
        ) : null}

        {rows.length > 0 ? (
          <dl className="grid flex-1 grid-cols-[1fr_auto] items-baseline gap-x-4 gap-y-2 text-sm">
            {rows.map(({ reading, value }) => {
              const shown = formatSensorReading(
                value.value,
                value.param_key,
                value.unit ?? null,
                reading,
                unitFormat,
                t,
              )
              const name = getParamDisplayName(value.param_key, value.display_name ?? null)
              return (
                <div key={reading.param_key} className="contents">
                  <dt className="truncate text-text-mute">{sensorReadingName(name, sensor.label)}</dt>
                  <dd className="text-right">
                    <Mono size="sm" tabular tone={readingTone(value.alert_band)}>
                      {shown.text}
                      {shown.unit ? <span className="ml-1 text-text-mute">{shown.unit}</span> : null}
                    </Mono>
                  </dd>
                </div>
              )
            })}
          </dl>
        ) : null}
      </div>

      {newest !== null ? (
        <p className="mt-3 text-xs text-text-mute">
          {t('livelink.lastReading', { age: timeAgo(newest) })}
        </p>
      ) : null}
    </section>
  )
}
