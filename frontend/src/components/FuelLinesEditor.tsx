/**
 * Fuel lines on a fill-up (#344): 2 or 3 pumps on one stop, for a flex fuel
 * vehicle filling some gasoline and some E85.
 *
 * `useFuelLines` owns the field array and each line's canonical origins, so an
 * untouched gallon line sends back its stored litres. `FuelLinesEditor` draws the
 * lines and the read-only sums that stand in for the top boxes in lines mode, and on a
 * car that isn't flex any more, the stored lines and the way back to one fuel.
 * `PumpedBlendHint` is the blend that went in at the pump, shown by the tank box.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Plus, X } from 'lucide-react'
import {
  useFieldArray,
  useWatch,
  type Control,
  type FieldErrors,
  type UseFormGetValues,
  type UseFormRegister,
  type UseFormSetValue,
  type UseFormSubscribe,
} from 'react-hook-form'
import { FUEL_LINE_TYPES, type FuelRecordFormData } from '../schemas/fuel'
import type { FuelLineIn, FuelLineOut } from '../types/fuel'
import type { UnitSet } from '../types/units'
import {
  canonicalFromPriceField,
  priceBoxDigits,
  readNumber,
  seedPriceField,
  toLitersWirePrecision,
  type PriceFieldOrigin,
} from '../utils/decimalSafe'
import { canonicalFromUnitField, seedUnitField, type QuantityFormat, type UnitFieldOrigin } from '../utils/unitFormat'
import { lineGross, netFromGross, pricePerLitre, pumpTotal, sumCents, sumLitres } from '../utils/fuelLineMoney'
import { scaled } from '../utils/exactDecimal'
import { paddedDigits } from '../utils/decimalInput'
import { useCurrencyPreference } from '../hooks/useCurrencyPreference'
import { useCurrencyDigits } from '../hooks/useCurrencyDigits'
import { useOnUserEdit } from '../hooks/useOnUserEdit'
import CurrencyInput from './common/CurrencyInput'
import { Button, Field, IconButton, NumberInput, Select, registerDecimal } from './ui'

/** A line as the form holds it. */
export type FuelLineValues = NonNullable<FuelRecordFormData['lines']>[number]

/** Where a line's volume and price were seeded from. */
export interface FuelLineOrigins {
  liters: UnitFieldOrigin
  price: PriceFieldOrigin
}

/** The server takes 2 or 3 lines. */
export const MAX_FUEL_LINES = 3

/**
 * Explicit blanks. RHF fills a box holding undefined from the form's first defaults at that
 * path, which after a remove or a collapse belong to another fuel. The form is typed by the
 * schema's output, where both read as nothing, hence the casts.
 */
export const NO_PICK = '' as unknown as undefined
export const NO_NUMBER = null as unknown as undefined

export const EMPTY_FUEL_LINE: FuelLineValues = {
  fuel_type: NO_PICK,
  ethanol_pct: NO_NUMBER,
  liters: NO_NUMBER,
  price_per_unit: NO_NUMBER,
  cost: NO_NUMBER,
}

export const EMPTY_LINE_ORIGINS: FuelLineOrigins = {
  liters: { canonical: null, display: '' },
  price: { canonical: null, display: '', basis: null },
}

// The nine boxes a line edit can total from.
const LINE_AMOUNTS = [0, 1, 2].flatMap((index) =>
  (['liters', 'price_per_unit', 'cost'] as const).map((name) => `lines.${index}.${name}` as const)
)

export const isLineFuel = (fuel: unknown): fuel is FuelLineIn['fuel_type'] =>
  (FUEL_LINE_TYPES as readonly unknown[]).includes(fuel)

/** A line's litres as the save sends them, read back through its origin. */
function lineLitres(line: FuelLineValues | undefined, origin: FuelLineOrigins | undefined, volume: QuantityFormat): number | null {
  return origin ? toLitersWirePrecision(canonicalFromUnitField(readNumber(line?.liters), origin.liters, volume)) : null
}

/**
 * The blend that went in at the pump: each fuel's ethanol weighted by its litres, half up
 * to a whole percent (R22). Only with 2 or more fuels that all give litres above 0 and a
 * whole-number ethanol figure from 0 to 100.
 */
export function pumpedBlendPct(parts: ReadonlyArray<{ liters: number | null; ethanol: unknown }>): number | undefined {
  if (parts.length < 2) return undefined
  let weighted = 0n
  let total = 0n
  for (const { liters, ethanol } of parts) {
    const millilitres = liters === null ? 0n : scaled(liters, 3)
    // No figure reads as NaN, which isInteger refuses like a fraction. A line takes 0 to 100.
    const pct = readNumber(ethanol) ?? Number.NaN
    if (millilitres <= 0n || !Number.isInteger(pct) || pct < 0 || pct > 100) return undefined
    weighted += millilitres * BigInt(pct)
    total += millilitres
  }
  // Integer division rounded half up.
  return Number((weighted * 2n + total) / (total * 2n))
}

/**
 * A stored record's lines as the form seeds them, each with its own origins: the
 * litres in the display unit and the price per display volume.
 */
export function seedFuelLines(
  lines: readonly FuelLineOut[] | undefined,
  units: UnitSet,
  volume: QuantityFormat
): { values: FuelLineValues[]; origins: FuelLineOrigins[] } {
  const origins = (lines ?? []).map((line) => ({
    liters: seedUnitField(readNumber(line.liters), volume),
    price: seedPriceField(line.price_per_unit, units, 'per_volume'),
  }))
  const values = (lines ?? []).map((line, index) => ({
    fuel_type: isLineFuel(line.fuel_type) ? line.fuel_type : undefined,
    ethanol_pct: line.ethanol_pct ?? undefined,
    liters: readNumber(origins[index].liters.display),
    price_per_unit: readNumber(origins[index].price.display),
    cost: readNumber(line.cost),
  }))
  return { values, origins }
}

/**
 * Whether the lines differ from the ones seeded: one added or removed, or a value that
 * isn't the seeded one, which is what RHF's dirty check means. Read off the values, since
 * subscribing to RHF's dirty state re-renders the form after its async re-check.
 */
export function fuelLinesChanged(lines: readonly FuelLineValues[], seeded: readonly FuelLineValues[]): boolean {
  const keys = Object.keys(EMPTY_FUEL_LINE) as Array<keyof FuelLineValues>
  return lines.length !== seeded.length || lines.some((line, index) => keys.some((key) => line[key] !== seeded[index][key]))
}

interface FuelLinesArgs {
  control: Control<FuelRecordFormData>
  subscribe: UseFormSubscribe<FuelRecordFormData>
  setValue: UseFormSetValue<FuelRecordFormData>
  /** The stored lines' origins, in the order the form seeded them. */
  seeded: readonly FuelLineOrigins[]
  units: UnitSet
  volume: QuantityFormat
}

export interface FuelLines {
  fields: ReturnType<typeof useFieldArray<FuelRecordFormData, 'lines'>>['fields']
  /** Each line's origins, by index. */
  origins: readonly FuelLineOrigins[]
  appendLines: (values: FuelLineValues[], origins: FuelLineOrigins[]) => void
  removeLine: (index: number) => void
  clearLines: () => void
  /** The lines as the API takes them, read back through their origins. */
  wire: (lines: readonly FuelLineValues[] | undefined) => FuelLineIn[]
}

/** The field array behind the lines, with origins keyed by its ids and each line's auto total. */
export function useFuelLines({ control, subscribe, setValue, seeded, units, volume }: FuelLinesArgs): FuelLines {
  const { fields, append, remove } = useFieldArray({ control, name: 'lines' })
  // The first render's ids are the seeded lines.
  const [known, setKnown] = useState<ReadonlyMap<string, FuelLineOrigins>>(
    () => new Map(fields.map((field, index) => [field.id, seeded[index] ?? EMPTY_LINE_ORIGINS]))
  )
  // Appended lines only get their ids on the next render, so their origins wait here till then.
  const [pending, setPending] = useState<readonly FuelLineOrigins[]>([])
  const origins = useMemo(() => {
    let next = 0
    return fields.map((field) => known.get(field.id) ?? pending[next++] ?? EMPTY_LINE_ORIGINS)
  }, [fields, known, pending])
  useEffect(() => {
    if (pending.length === 0 && fields.every((field) => known.has(field.id))) return
    setKnown(new Map(fields.map((field, index) => [field.id, origins[index]])))
    setPending([])
  }, [fields, known, pending, origins])

  // Lines whose total the user typed this session, which then stays put. Clearing it hands the
  // line back to the auto total.
  const typedTotals = useRef(new Set<string>())
  useOnUserEdit(subscribe, LINE_AMOUNTS, (values, name) => {
    const [, at, box] = name.split('.')
    const index = Number(at)
    const id = fields[index]?.id
    if (id === undefined) return
    const line = values.lines?.[index]
    if (box === 'cost') {
      if (readNumber(line?.cost) === undefined) typedTotals.current.delete(id)
      else typedTotals.current.add(id)
      return
    }
    if (typedTotals.current.has(id)) return
    const litres = readNumber(line?.liters)
    const price = readNumber(line?.price_per_unit)
    if (litres === undefined || price === undefined) return
    setValue(`lines.${index}.cost`, pumpTotal(litres, price))
  })

  return {
    fields,
    origins,
    appendLines: (values, added) => {
      setPending((prev) => [...prev, ...added])
      append(values)
    },
    removeLine: (index) => remove(index),
    clearLines: () => remove(),
    wire: (lines) =>
      (lines ?? []).map((line, index) => ({
        // The schema has already refused a line with no fuel or volume.
        fuel_type: line.fuel_type as FuelLineIn['fuel_type'],
        ethanol_pct: line.ethanol_pct ?? null,
        liters: toLitersWirePrecision(canonicalFromUnitField(readNumber(line.liters), origins[index].liters, volume)) as number,
        price_per_unit: canonicalFromPriceField(readNumber(line.price_per_unit), origins[index].price, units, 'per_volume'),
        // A line with no total goes out at the one the summary shows, not left to the server's
        // canonical litres times a 4dp price, which can land a cent off.
        cost: lineGross(line) ?? null,
      })),
  }
}

interface AddFuelLineButtonProps {
  blocked: boolean
  disabled?: boolean
  onAdd: () => void
}

/** "Add another fuel", and why it can't be pressed when it can't. */
export function AddFuelLineButton({ blocked, disabled = false, onAdd }: AddFuelLineButtonProps) {
  const { t } = useTranslation('forms')
  return (
    <div className="space-y-1">
      <Button
        size="sm"
        variant="secondary"
        icon={Plus}
        onClick={onAdd}
        disabled={disabled || blocked}
        aria-describedby={blocked ? 'fuel-add-line-blocked' : undefined}
      >
        {t('fuel.addFuelLine')}
      </Button>
      {blocked && (
        <p id="fuel-add-line-blocked" className="text-xs text-text-mute">
          {t('fuel.addFuelLineBlocked')}
        </p>
      )}
    </div>
  )
}

interface LiveSummary {
  lines: FuelLineValues[]
  rebate: number | undefined
}

/**
 * The lines and rebate as the form holds them right now. useWatch draws from the copy a key
 * carries, and a line's auto total goes in while that key is still going round, so the
 * summary ran a key behind. Reading the form each time can't.
 */
function useLiveSummary(
  subscribe: UseFormSubscribe<FuelRecordFormData>,
  getValues: UseFormGetValues<FuelRecordFormData>
): LiveSummary {
  const read = useCallback(
    (): LiveSummary => ({
      // Copied, since RHF changes the lines it holds in place.
      lines: (getValues('lines') ?? []).map((line) => ({ ...line })),
      rebate: readNumber(getValues('rebate')),
    }),
    [getValues]
  )
  const [live, setLive] = useState(read)
  useLayoutEffect(
    () => subscribe({ name: ['lines', 'rebate'], formState: { values: true }, callback: () => setLive(read()) }),
    [subscribe, read]
  )
  return live
}

interface FuelLinesEditorProps {
  lines: FuelLines
  subscribe: UseFormSubscribe<FuelRecordFormData>
  getValues: UseFormGetValues<FuelRecordFormData>
  register: UseFormRegister<FuelRecordFormData>
  errors: FieldErrors<FuelRecordFormData>['lines']
  units: UnitSet
  volume: QuantityFormat
  /** The volume unit's short label, as the form's own volume box shows it. */
  volumeUnit: string
  /** Lines are edited only on a flex fuel vehicle; anywhere else they're shown as stored. */
  editable: boolean
  /**
   * Set once the vehicle has said it isn't flex any more: the lines show as stored, and the
   * fill-up can be made one of the line fuels, or null for not sure.
   */
  convert?: { fuels: readonly FuelLineIn['fuel_type'][]; onConvert: (fuel: FuelLineIn['fuel_type'] | null) => void }
  addBlocked: boolean
  onAdd: () => void
  onRemove: (index: number) => void
  disabled?: boolean
}

/** The lines and their sums, which stand in for the top volume, price and total. */
export default function FuelLinesEditor({
  lines,
  subscribe,
  getValues,
  register,
  errors,
  units,
  volume,
  volumeUnit,
  editable,
  convert,
  addBlocked,
  onAdd,
  onRemove,
  disabled = false,
}: FuelLinesEditorProps) {
  const { t } = useTranslation('forms')
  const { formatCurrency } = useCurrencyPreference()
  const moneyDigits = useCurrencyDigits()
  const [askingFuel, setAskingFuel] = useState(false)
  const { lines: live, rebate } = useLiveSummary(subscribe, getValues)
  const priceLabel = `${t('fuel.pricePer')} ${volumeUnit}`

  // Litres as the save sends them, and the price the server works out from them (R6).
  const litres = sumLitres(
    live.flatMap((line, index) => {
      const wire = lineLitres(line, lines.origins[index], volume)
      return wire === null ? [] : [wire]
    })
  )
  const gross = sumCents(live.flatMap((line) => lineGross(line) ?? []))
  const perLitre = pricePerLitre(gross, litres)
  const shownPrice = perLitre === undefined ? undefined : readNumber(seedPriceField(perLitre, units, 'per_volume').display)
  // A line's price box pads to this, and the price figures read like it: their own places, padded up to this, never rounded.
  const priceDigits = priceBoxDigits('per_volume', moneyDigits)
  const formatPrice = (price: number | undefined): string =>
    formatCurrency(price, { fractionDigits: price === undefined ? undefined : paddedDigits(price, priceDigits), zeroIsValid: true })
  const lineFuelLabel = (fuel: unknown): string | null =>
    fuel === 'e85' ? t('fuel.fuelTypes.e85') : fuel === 'gasoline' ? t('fuel.fuelTypes.gasoline') : null

  return (
    <div className="space-y-3">
      <div>
        <dl className="grid grid-cols-3 gap-4 rounded-lg bg-surface-2 p-3">
          <div>
            <dt className="text-xs text-text-mute">{t('fuel.volume')}</dt>
            <dd id="fuel-lines-volume" className="text-sm font-medium text-text">{volume.formatPrimary(litres)}</dd>
          </div>
          <div>
            <dt className="text-xs text-text-mute">{t('common:totalCost')}</dt>
            <dd id="fuel-lines-total" className="text-sm font-medium text-text">
              {formatCurrency(netFromGross(gross, rebate), { zeroIsValid: true })}
            </dd>
          </div>
          <div>
            <dt className="text-xs text-text-mute">{priceLabel}</dt>
            <dd id="fuel-lines-price" className="text-sm font-medium text-text">
              {formatPrice(shownPrice)}
            </dd>
          </div>
        </dl>
        <p className="mt-1 text-xs text-text-mute">{t('fuel.fuelLinesSumHint')}</p>
      </div>

      {convert && (
        <div className="space-y-2">
          <p className="text-sm text-text-mute">{t('fuel.fuelLinesLocked')}</p>
          <Button size="sm" variant="secondary" aria-expanded={askingFuel} disabled={disabled} onClick={() => setAskingFuel((open) => !open)}>
            {t('fuel.convertToSingleFuel')}
          </Button>
          {askingFuel && (
            <div role="group" aria-labelledby="fuel-convert-question" className="space-y-2 rounded-lg border border-border p-3">
              <p id="fuel-convert-question" className="text-sm font-medium text-text">{t('fuel.convertFuelQuestion')}</p>
              <div className="flex flex-wrap gap-2">
                {convert.fuels.map((fuel) => (
                  <Button key={fuel} size="sm" variant="secondary" disabled={disabled} onClick={() => convert.onConvert(fuel)}>
                    {lineFuelLabel(fuel)}
                  </Button>
                ))}
                <Button size="sm" variant="ghost" disabled={disabled} onClick={() => convert.onConvert(null)}>
                  {t('fuel.convertFuelUnknown')}
                </Button>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Locked lines are the stored fill-up, so they read as text with nothing to type in. */}
      {convert ? lines.fields.map((field, index) => {
        const line = live[index]
        return (
          <div key={field.id} id={`fuel-line-${index}`} className="rounded-lg border border-border p-3">
            <span className="text-sm font-medium text-text">{t('fuel.fuelLineTitle', { number: index + 1 })}</span>
            <dl className="mt-2 grid grid-cols-2 gap-x-4 gap-y-2 sm:grid-cols-3">
              <div>
                <dt className="text-xs text-text-mute">{t('fuel.fuelLineFuel')}</dt>
                <dd className="text-sm text-text">{lineFuelLabel(line?.fuel_type)}</dd>
              </div>
              {line?.ethanol_pct != null && (
                <div>
                  <dt className="text-xs text-text-mute">{t('fuel.fuelLinePumpEthanol')}</dt>
                  <dd className="text-sm text-text">{line.ethanol_pct}</dd>
                </div>
              )}
              <div>
                <dt className="text-xs text-text-mute">{t('fuel.volume')}</dt>
                <dd className="text-sm text-text">{volume.formatPrimary(lineLitres(line, lines.origins[index], volume))}</dd>
              </div>
              <div>
                <dt className="text-xs text-text-mute">{priceLabel}</dt>
                <dd className="text-sm text-text">
                  {formatPrice(readNumber(line?.price_per_unit))}
                </dd>
              </div>
              <div>
                <dt className="text-xs text-text-mute">{t('common:totalCost')}</dt>
                <dd className="text-sm text-text">{formatCurrency(readNumber(line?.cost), { zeroIsValid: true })}</dd>
              </div>
            </dl>
          </div>
        )
      }) : lines.fields.map((field, index) => {
        const rowErrors = errors?.[index]
        const id = (name: string): string => `fuel-line-${index}-${name}`
        return (
          <div key={field.id} className="rounded-lg border border-border p-3">
            <div className="mb-2 flex items-center justify-between">
              <span className="text-sm font-medium text-text">{t('fuel.fuelLineTitle', { number: index + 1 })}</span>
              {editable && (
                <IconButton
                  icon={X}
                  label={t('fuel.removeFuelLine', { number: index + 1 })}
                  variant="ghost"
                  size="sm"
                  disabled={disabled}
                  onClick={() => onRemove(index)}
                />
              )}
            </div>
            <div className="grid grid-cols-2 gap-x-4 sm:grid-cols-3">
              <Field id={id('fuel_type')} label={t('fuel.fuelLineFuel')} error={rowErrors?.fuel_type}>
                <Select
                  id={id('fuel_type')}
                  {...register(`lines.${index}.fuel_type`)}
                  placeholder={t('fuel.fuelLinePlaceholder')}
                  options={[
                    { value: 'gasoline', label: t('fuel.fuelTypes.gasoline') },
                    { value: 'e85', label: t('fuel.fuelTypes.e85') },
                  ]}
                  invalid={!!rowErrors?.fuel_type}
                  disabled={disabled || !editable}
                />
              </Field>
              <Field
                id={id('ethanol_pct')}
                label={t('fuel.fuelLinePumpEthanol')}
                hint={t('fuel.fuelLinePumpEthanolHint')}
                error={rowErrors?.ethanol_pct}
              >
                <NumberInput
                  id={id('ethanol_pct')}
                  {...registerDecimal(register, `lines.${index}.ethanol_pct`)}
                  invalid={!!rowErrors?.ethanol_pct}
                  readOnly={!editable}
                  disabled={disabled}
                />
              </Field>
              <Field id={id('liters')} label={t('fuel.volume')} unit={volumeUnit} error={rowErrors?.liters}>
                <NumberInput
                  id={id('liters')}
                  {...registerDecimal(register, `lines.${index}.liters`)}
                  invalid={!!rowErrors?.liters}
                  readOnly={!editable}
                  disabled={disabled}
                />
              </Field>
              <Field id={id('price_per_unit')} label={priceLabel} error={rowErrors?.price_per_unit}>
                <CurrencyInput
                  id={id('price_per_unit')}
                  {...registerDecimal(register, `lines.${index}.price_per_unit`, { minFractionDigits: priceDigits })}
                  invalid={!!rowErrors?.price_per_unit}
                  readOnly={!editable}
                  disabled={disabled}
                />
              </Field>
              <Field id={id('cost')} label={t('common:totalCost')} error={rowErrors?.cost}>
                <CurrencyInput
                  id={id('cost')}
                  {...registerDecimal(register, `lines.${index}.cost`, { minFractionDigits: moneyDigits })}
                  invalid={!!rowErrors?.cost}
                  readOnly={!editable}
                  disabled={disabled}
                />
              </Field>
            </div>
          </div>
        )
      })}

      {editable && lines.fields.length < MAX_FUEL_LINES && (
        <AddFuelLineButton blocked={addBlocked} disabled={disabled} onAdd={onAdd} />
      )}
    </div>
  )
}

interface PumpedBlendHintProps {
  lines: FuelLines
  control: Control<FuelRecordFormData>
  volume: QuantityFormat
}

/**
 * What went in at the pump, under the tank box. Nothing writes it into the box: the
 * tank still held older fuel, so its blend can differ.
 */
export function PumpedBlendHint({ lines, control, volume }: PumpedBlendHintProps) {
  const { t } = useTranslation('forms')
  const live = useWatch({ control, name: 'lines' }) ?? []
  const pct = pumpedBlendPct(
    live.map((line, index) => ({ liters: lineLitres(line, lines.origins[index], volume), ethanol: line?.ethanol_pct }))
  )
  if (pct === undefined) return null
  return (
    <div>
      <p className="text-sm text-text">{t('fuel.pumpedBlend', { pct })}</p>
      <p className="text-xs text-text-mute">{t('fuel.pumpedBlendHint')}</p>
    </div>
  )
}
