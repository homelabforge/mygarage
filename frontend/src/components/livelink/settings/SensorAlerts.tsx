import { useId, useState } from 'react'
import type { ReactElement } from 'react'
import type { TFunction } from 'i18next'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'

import { Button, NumberInput } from '@/components/ui'
import { getActiveDecimalMark } from '@/constants/i18n'
import { livelinkService } from '@/services/livelinkService'
import type { DeviceReading, LiveLinkParameterUpdate } from '@/types/livelink'
import { parseDecimalInput, toInputText } from '@/utils/decimalInput'
import { getActionErrorMessage, parseApiError } from '@/utils/httpErrorHandler'
import { sensorReadingName } from '@/utils/sensorReadings'
import { getParamDisplayName } from '@/utils/telemetryUnits'

/**
 * One preset sensor's alert lines, whichever the server offers per reading:
 * a supply tank's level (propane, fresh water) warns below Low and again
 * below Critical, a holding tank's (grey, black water) above High and again
 * above Critical, and the battery below Low. Set per sensor, so two tanks can
 * differ. A row only ever holds one pair, so its two "Critical"s never meet.
 *
 * The lines colour the Live tab's tank card, and the server sends one
 * notification each time a reading crosses one (it re-arms once the reading
 * is back clear). Only percent readings offer lines, so a field takes 0 to
 * 100 as typed. A blank field switches its line off.
 */

type Line = NonNullable<DeviceReading['alert_lines']>[number]

/** Where each line is stored, on the reading and on the parameter update. */
const FIELD = {
  low: 'warning_min',
  critical: 'critical_min',
  high: 'warning_max',
  critical_high: 'critical_max',
} as const satisfies Record<Line, keyof DeviceReading & keyof LiveLinkParameterUpdate>

/** A line's name beside its field. Literal keys, so the i18n gate sees each one. */
function lineName(line: Line, t: TFunction): string {
  switch (line) {
    case 'low':
      return t('integrations.alertLow')
    case 'high':
      return t('integrations.alertHigh')
    case 'critical':
    case 'critical_high':
      return t('integrations.alertCritical')
  }
}

/** Each critical line sits past its warning one: below Low, above High. */
// Mirrors `_check_alert_lines` in routes/livelink_admin.py, so the form says so before the save.
function orderProblem(parsed: ReadonlyArray<{ line: Line; value: number | null }>, t: TFunction): string | null {
  const value = (line: Line): number | null | undefined => parsed.find((p) => p.line === line)?.value
  const low = value('low')
  const critical = value('critical')
  if (low != null && critical != null && critical >= low) return t('integrations.alertCriticalBelowLow')
  const high = value('high')
  const criticalHigh = value('critical_high')
  if (high != null && criticalHigh != null && criticalHigh <= high) return t('integrations.alertCriticalAboveHigh')
  return null
}

interface Props {
  readings: DeviceReading[]
  /** Dropped from the front of each reading's name, as in the readings list. */
  sensorLabel?: string
  /** Called after a save, so the block reloads the readings. */
  onSaved: () => void
  /**
   * Called when a save answers 409: the tank's contents changed under it, so
   * the block reloads the readings and the fields come back to the server's.
   */
  onStale: () => void
}

/** What each field shows, keyed `${param_key}:${line}`. */
type Drafts = Record<string, string>

const draftKey = (paramKey: string, line: Line): string => `${paramKey}:${line}`

const linesOf = (reading: DeviceReading): Line[] => reading.alert_lines ?? []

function draftsFor(readings: DeviceReading[]): Drafts {
  const drafts: Drafts = {}
  for (const reading of readings) {
    for (const line of linesOf(reading)) {
      const value = reading[FIELD[line]]
      drafts[draftKey(reading.param_key, line)] = value == null ? '' : toInputText(value)
    }
  }
  return drafts
}

interface Parsed {
  line: Line
  value: number | null | 'invalid'
}

const isSettable = (p: Parsed): p is Parsed & { value: number | null } => p.value !== 'invalid'

/** A field's line: null when blank (off), 'invalid' when not a percentage. */
function parseLine(text: string): number | null | 'invalid' {
  const result = parseDecimalInput(text, getActiveDecimalMark())
  if (result.kind === 'empty') return null
  if (result.kind === 'invalid' || result.value < 0 || result.value > 100) return 'invalid'
  return result.value
}

export default function SensorAlerts({ readings, sensorLabel, onSaved, onStale }: Props): ReactElement | null {
  const { t } = useTranslation('settings')
  const headingId = useId()
  const fieldIdPrefix = useId()
  const [drafts, setDrafts] = useState<Drafts>(() => draftsFor(readings))
  // Fields the user changed, or a Number format switch handed back in the new
  // notation (the same number). The rest hold the stored number, shown the
  // reader's way, and it's the stored number that's sent, never their text.
  const [edited, setEdited] = useState<ReadonlySet<string>>(() => new Set())
  const [saveError, setSaveError] = useState<string | null>(null)
  // A 409's message has to outlive the reload it asks for, which re-seeds.
  const [keepErrorOnReload, setKeepErrorOnReload] = useState(false)
  const [busy, setBusy] = useState(false)

  // New readings (after a save, a rename, a relink) show what the server
  // holds. React's "adjust state when a prop changes" pattern, not an effect:
  // it runs before the stale render.
  const [seen, setSeen] = useState(readings)
  if (readings !== seen) {
    setSeen(readings)
    setDrafts(draftsFor(readings))
    setEdited(new Set())
    if (keepErrorOnReload) setKeepErrorOnReload(false)
    else setSaveError(null)
  }

  const rows = readings.flatMap((reading) => {
    const lines = linesOf(reading)
    if (lines.length === 0) return []

    const parsed = lines.map((line) => {
      const key = draftKey(reading.param_key, line)
      return { line, value: edited.has(key) ? parseLine(drafts[key] ?? '') : (reading[FIELD[line]] ?? null) }
    })
    let problem: string | null
    // Sent on save: only a valid change.
    let update: LiveLinkParameterUpdate | null = null
    if (!parsed.every(isSettable)) {
      problem = t('integrations.alertRange')
    } else {
      problem = orderProblem(parsed, t)
      if (problem === null && parsed.some(({ line, value }) => value !== (reading[FIELD[line]] ?? null))) {
        update = {}
        for (const { line, value } of parsed) update[FIELD[line]] = value
      }
    }

    const name = sensorReadingName(getParamDisplayName(reading.param_key, reading.display_name ?? null), sensorLabel)
    return [{ reading, lines, name, problem, update }]
  })

  if (rows.length === 0) return null

  const blocked = rows.some((row) => row.problem !== null)
  const toSave = rows.flatMap(({ reading, update }) => (update ? [{ paramKey: reading.param_key, update }] : []))

  const save = async (): Promise<void> => {
    setBusy(true)
    setSaveError(null)
    try {
      await Promise.all(toSave.map(({ paramKey, update }) => livelinkService.updateParameter(paramKey, update)))
      toast.success(t('integrations.alertsSaved'))
      onSaved()
    } catch (error) {
      setSaveError(getActionErrorMessage(error, t('integrations.saveAlertsAction')))
      if (parseApiError(error).status === 409) {
        setKeepErrorOnReload(true)
        onStale()
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <section aria-labelledby={headingId} className="space-y-2 border-t border-border pt-2">
      <div>
        <h5 id={headingId} className="text-xs font-semibold text-text">
          {t('integrations.alertsHeading')}
        </h5>
        <p className="text-xs text-text-mute">{t('integrations.alertsHintCross')}</p>
      </div>

      {rows.map(({ reading, lines, name, problem }) => (
        <div key={reading.param_key} className="space-y-1">
          {/* Top-aligned so a read-as hint growing one field doesn't shift the row. */}
          <div className="flex flex-wrap items-start gap-x-4 gap-y-1">
            <span className="flex h-input-sm w-20 items-center text-sm text-text">{name}</span>
            {lines.map((line) => {
              const label = lineName(line, t)
              const key = draftKey(reading.param_key, line)
              const inputId = `${fieldIdPrefix}-${key}`
              return (
                <div key={line} className="flex items-start gap-1.5 text-xs text-text-mute">
                  {/* Paired by id, not wrapped, so NumberInput's hint stays out of the label. */}
                  <label htmlFor={inputId} className="flex h-input-sm items-center">
                    {label}
                  </label>
                  {/* The control (first child) gets the 5rem; the hint under it gets its own width. */}
                  <div className="flex shrink-0 flex-col [&>:first-child]:w-20">
                    <NumberInput
                      id={inputId}
                      size="sm"
                      aria-label={t('integrations.alertField', { reading: name, line: label })}
                      placeholder={t('integrations.alertOff')}
                      suffix={reading.unit ?? undefined}
                      invalid={problem !== null}
                      value={drafts[key] ?? ''}
                      disabled={busy}
                      onChange={(e) => {
                        const text = e.target.value
                        setDrafts((current) => ({ ...current, [key]: text }))
                        setEdited((current) => new Set(current).add(key))
                      }}
                    />
                  </div>
                </div>
              )
            })}
          </div>
          {problem ? (
            <p role="alert" className="text-xs text-danger">
              {problem}
            </p>
          ) : null}
        </div>
      ))}

      {saveError ? (
        <p role="alert" className="text-xs text-danger">
          {saveError}
        </p>
      ) : null}
      <div className="flex justify-end">
        <Button
          size="sm"
          variant="secondary"
          disabled={busy || blocked || toSave.length === 0}
          onClick={() => void save()}
        >
          {t('integrations.saveAlerts')}
        </Button>
      </div>
    </section>
  )
}
