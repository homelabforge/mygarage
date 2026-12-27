import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useForm, type Resolver } from 'react-hook-form'
import { zodResolver } from '@hookform/resolvers/zod'
import { Save } from 'lucide-react'
import FormModalWrapper from './FormModalWrapper'
import type { FuelRecord, FuelRecordCreate, FuelRecordUpdate } from '../types/fuel'
import type { UnitSet } from '../types/units'
import { makePropaneRecordSchema, type PropaneRecordFormData } from '../schemas/propane'
import { useCreatePropaneRecord, useUpdatePropaneRecord } from '../hooks/queries/usePropaneRecords'
import { useUnitPreference } from '../hooks/useUnitPreference'
import { useUnitFormat } from '../hooks/useUnitFormat'
import { UnitFormatter } from '../utils/units'
import { canonicalFromUnitField, formatAtPrecision, seedUnitField, type UnitFieldOrigin } from '../utils/unitFormat'
import {
  canonicalFromPriceField,
  LITERS_WIRE_DECIMALS,
  priceBoxDigits,
  readNumber,
  seedPriceField,
  toLitersWirePrecision,
  type PriceFieldOrigin,
} from '../utils/decimalSafe'
import { useCurrencyDigits } from '../hooks/useCurrencyDigits'
import { useOnUserEdit } from '../hooks/useOnUserEdit'
import { formatDateForInput } from '../utils/dateUtils'
import CurrencyInput from './common/CurrencyInput'
import { Button, Field, Input, NumberInput, Select, Textarea, registerDecimal } from './ui'
import { applyServerErrors, editableAt } from '../utils/apiFormErrors'
import { actionErrorMessage } from '../utils/httpErrorHandler'
import { withUnitSession } from '../contexts/UnitSession'

// Propane density: 1 kg ≈ 1.968 L (1 gal ≈ 1.923 kg, 1 gal = 3.785411784 L).
const KG_TO_LITERS = 1.968

// Tank sizes in kg (canonical). The nominal display size differs per MASS unit
// (a 9.07 kg tank is sold as "20 lb"), so it is carried here keyed by the token
// the client resolved, not chosen by a system collapsed from its volume: a
// `{volume: 'L', mass: 'lb'}` account was offered "9 kg" bottles. `Record` over
// the token means a mass unit added later cannot compile without its own
// nominal name. The unit suffix and the "portable"/"RV" qualifier are resolved
// at render time via the mass adapter and t() — never baked into a translation.
const TANK_SIZES: readonly {
  kg: number
  nominal: Record<UnitSet['mass'], number>
  kind: 'portable' | 'rv'
}[] = [
  { kg: 9.07,   nominal: { kg: 9,   lb: 20  }, kind: 'portable' },
  { kg: 14.97,  nominal: { kg: 15,  lb: 33  }, kind: 'portable' },
  { kg: 45.36,  nominal: { kg: 45,  lb: 100 }, kind: 'rv' },
  { kg: 190.51, nominal: { kg: 190, lb: 420 }, kind: 'rv' },
]

/**
 * The volume and price EXAMPLES each volume token gets, as ONE physical fill.
 *
 * ★ Keyed by the resolved token rather than selected by a binary system, which
 * is the whole correction: `system` is D8-collapsed from volume, so `gal_uk`
 * and `gal_us` both read 'imperial' and a UK account was shown a US-gallon
 * example beside a field labelled with ITS gallon. `Record` over the token
 * means a volume unit added later cannot compile without its own example.
 *
 * All three describe the same 39.75 L at $0.766/L, each to within a thousandth:
 * 39.75 / 3.785411784 = 10.5008 US gallons at 0.766 x 3.785411784 = $2.8996, and
 * 39.75 / 4.54609 = 8.7438 imperial gallons at 0.766 x 4.54609 = $3.4823. They
 * are placeholders, not converted quantities (ruling R5's exempt class), which
 * is why they are written out rather than computed: there is no canonical value
 * behind an example.
 */
const VOLUME_EXAMPLES: Readonly<Record<UnitSet['volume'], { volume: string; price: string }>> = {
  L: { volume: '39.750', price: '0.766' },
  gal_us: { volume: '10.500', price: '2.899' },
  gal_uk: { volume: '8.744', price: '3.482' },
}

interface PropaneRecordFormProps {
  vin: string
  record?: FuelRecord
  onClose: () => void
  onSuccess: () => void
}

function PropaneRecordForm({
  vin,
  record,
  onClose,
  onSuccess
}: PropaneRecordFormProps) {
  const { t } = useTranslation('forms')
  const isEdit = !!record
  const [error, setError] = useState<string | null>(null)
  const createMutation = useCreatePropaneRecord(vin)
  const updateMutation = useUpdatePropaneRecord(vin)
  // ★ `system` is GONE from this form. It survived for two `placeholder`
  // example hints, which ruling R5 exempts structurally from the units gate's
  // comparison leg and which R4 handed to this task with the entry-grid shift.
  // They were wrong for exactly the account the exemption hid: `system` is
  // D8-collapsed from volume, so `gal_uk` reads 'imperial' and a UK account was
  // shown a US-gallon example (10.500 gal, $2.899/gal) for a unit 20 percent
  // larger. The hints now come from the resolved volume token, which is the
  // same token the field beside them is labelled and entered in.
  const { units } = useUnitPreference()
  const u = useUnitFormat()
  const moneyDigits = useCurrencyDigits()

  /**
   * The canonical origin of the tank size, seeded once.
   *
   * The size used to be read and written on `useUnitPreference().system`, which
   * spec D8 collapses from VOLUME, so a `{volume: 'L', mass: 'lb'}` account was
   * offered kilogramme bottles and stored its pick as kilogrammes.
   *
   * The origin matters more here than the units do. `seedUnitField` writes
   * `toFixed(precision)` and mass carries two decimals, so 9.07 kg seeds as
   * '20.00' while the `<select>` can only hand back '20'. Converting that
   * spelling stores 9.07184, which is why `canonicalFromUnitField` compares the
   * quantity rather than the characters.
   */
  const [tankSizeOrigin] = useState<UnitFieldOrigin>(() =>
    seedUnitField(readNumber(record?.tank_size_kg), u.mass)
  )

  /** The volume field's canonical origin, in `units.volume`. */
  const [propaneLitersOrigin] = useState<UnitFieldOrigin>(() =>
    seedUnitField(readNumber(record?.propane_liters), u.volume)
  )

  /**
   * The price field's canonical origin, and the basis it was READ under.
   *
   * ★ THE BASIS IS LOAD BEARING HERE IN A WAY IT IS NOT ON THE DEF FORM. This
   * form seeds a legacy record on its STORED basis (a pre-fix bug wrote the
   * user's typed $/gal under `per_tank`, so showing it back means passing it
   * through unconverted) and always SUBMITS `per_volume`, which reinterprets
   * the same characters as a per-volume price. That reinterpretation is the
   * intended migration, and an origin that only remembered the number would
   * defeat it: an untouched save would hand back 2.899 and label it $/L.
   * `canonicalFromPriceField` sees the basis move and converts.
   */
  const [priceOrigin] = useState<PriceFieldOrigin>(() =>
    seedPriceField(record?.price_per_unit, units, record?.price_basis ?? 'per_volume')
  )

  /**
   * One tank's `<select>` value, in the client's mass unit.
   *
   * Normalised through `Number` because the control round-trips its value that
   * way: the option, the seeded default and the submitted value all have to be
   * the same spelling of the same quantity, and reading them all out of
   * `toInputValue` is what keeps them from drifting apart.
   */
  const tankOptionValue = (kg: number): string => String(Number(u.mass.toInputValue(kg)))

  // Extract vendor from notes if it was stored there
  const extractVendor = (notes?: string): string => {
    if (!notes) return ''
    const match = notes.match(/^Vendor: (.+?)(?:\n|$)/)
    return match ? match[1] : ''
  }

  // Zod bakes its messages in at construction, so the schema is rebuilt when
  // the language changes. Only the resolver depends on it — no fetch, no
  // reset() — so a rebuild can't discard what the user typed. `units` is in
  // there too: the price cap converts the typed price to $/L or $/kg first.
  const schema = useMemo(() => makePropaneRecordSchema(t, units), [t, units])

  const {
    register,
    handleSubmit,
    formState: { errors, isSubmitting },
    setValue,
    watch,
    subscribe,
    setError: setFieldError,
  } = useForm<PropaneRecordFormData>({
    resolver: zodResolver(schema) as Resolver<PropaneRecordFormData>,
    defaultValues: {
      date: formatDateForInput(record?.date),
      // Seeded in `units.volume`, and the submit reads it back through the
      // SAME origin (defect L1, then ruling R4's shift).
      propane_liters: readNumber(propaneLitersOrigin.display),
      // Read uses the record's stored basis so legacy records saved with
      // basis='per_tank' (pre-fix bug — the form labeled the field $/gal
      // or $/L but stored the user's typed value raw under per_tank) display
      // the same value the user typed. Records saved with the corrected
      // basis='per_volume' are converted from canonical $/L to $/gal for
      // imperial users.
      price_per_unit: readNumber(priceOrigin.display),
      cost: (() => {
        if (!record?.cost) return undefined
        const cost = typeof record.cost === 'string'
          ? parseFloat(record.cost)
          : record.cost
        return isNaN(cost) ? undefined : cost
      })(),
      vendor: extractVendor(record?.notes ?? undefined) || '',
      notes: record?.notes?.replace(/^Vendor: .+?(?:\n|$)/, '') || '',
      tank_size_kg: readNumber(tankSizeOrigin.display),
      tank_quantity: record?.tank_quantity ?? undefined,
    },
  })

  // Watched for the read-only auto-calculated volume hint under the tank row.
  const tankSizeDisplay = watch('tank_size_kg')
  const tankQuantity = watch('tank_quantity')

  // Volume from the tank row, then cost from the volume. Both run on user
  // edits only (see useOnUserEdit): a saved record's typed-over volume and
  // its receipt total must survive being reopened, and a partial refill of a
  // 33 lb bottle is exactly that. The chain still works on real input,
  // because the handler recomputes the cost from the volume it just wrote
  // rather than waiting to be re-entered through its own setValue.
  const displayVolumeForTank = (tankSize: number, quantity: number): number | null => {
    // tank_size_kg holds the user's displayed tank weight, in `units.mass`.
    const kg = u.mass.toCanonical(tankSize) ?? tankSize
    const totalLiters = kg * quantity * KG_TO_LITERS
    // The tank row writes straight into propane_liters, so it has to land in
    // the SAME unit AND at the same presentation that field is seeded with:
    // `toInputValue` is what an edit-mode seed writes, so an auto-calculated
    // volume and a stored one are spelled identically.
    const text = u.volume.toInputValue(totalLiters)
    return text === '' ? null : Number(text)
  }

  useOnUserEdit(
    subscribe,
    ['tank_size_kg', 'tank_quantity', 'propane_liters', 'price_per_unit'],
    (values, name) => {
      let volume = readNumber(values.propane_liters)

      if (name === 'tank_size_kg' || name === 'tank_quantity') {
        const tankSize = readNumber(values.tank_size_kg)
        const quantity = readNumber(values.tank_quantity)
        if (tankSize === undefined || quantity === undefined) return
        const display = displayVolumeForTank(tankSize, quantity)
        if (display === null) return
        volume = parseFloat(display.toFixed(3))
        setValue('propane_liters', volume)
      }

      const price = readNumber(values.price_per_unit)
      if (volume === undefined || price === undefined) return
      setValue('cost', parseFloat((volume * price).toFixed(2)))
    },
  )

  const onSubmit = async (data: PropaneRecordFormData) => {
    setError(null)

    try {
      // Construct notes with vendor prefix if vendor provided
      let finalNotes = data.notes || ''
      if (data.vendor && data.vendor.trim()) {
        finalNotes = `Vendor: ${data.vendor.trim()}\n${finalNotes}`.trim()
      }

      // What an empty field posts. The update route skips keys that aren't
      // sent, so on edit it must be null or a cleared field keeps its old
      // value; create leaves it out as before. The schema refuses one tank
      // field without the other, as the API does, so the pair arrives here
      // set together or cleared together.
      const cleared = isEdit ? null : undefined

      // We're using fuel_records table but ONLY propane_liters field
      const payload: FuelRecordCreate | FuelRecordUpdate = {
        vin,
        date: data.date,
        odometer_km: undefined,  // Never set for propane
        liters: undefined,  // Never set for propane
        // ★ Volume and price convert through ONE resolved set (defect L1).
        propane_liters:
          toLitersWirePrecision(
            canonicalFromUnitField(
              readNumber(data.propane_liters),
              propaneLitersOrigin,
              u.volume
            )
          ) ?? cleared,
        // Back through `units.mass`, and an untouched selection returns the
        // canonical value it was seeded from rather than a re-conversion.
        tank_size_kg:
          canonicalFromUnitField(
            readNumber(data.tank_size_kg),
            tankSizeOrigin,
            u.mass
          ) ?? cleared,
        tank_quantity: data.tank_quantity ?? cleared,
        // Form's price field is per-volume math (cost = volume × price), so
        // store with basis='per_volume' and convert imperial $/gal entries
        // to canonical $/L. Earlier code saved basis='per_tank' with raw
        // values, which was inconsistent with the form's own math and the
        // rest of the app's metric-canonical storage convention.
        price_per_unit:
          canonicalFromPriceField(
            readNumber(data.price_per_unit),
            priceOrigin,
            units,
            'per_volume'
          ) ?? cleared,
        price_basis: 'per_volume',
        cost: data.cost ?? cleared,
        fuel_type_used: 'propane_lpg',  // Always propane
        is_full_tank: false,  // Not relevant for propane
        missed_fillup: false,
        is_hauling: false,
        notes: finalNotes || cleared,
      }

      if (isEdit && record) {
        await updateMutation.mutateAsync({ id: record.id, ...payload })
      } else {
        await createMutation.mutateAsync(payload as FuelRecordCreate)
      }

      onSuccess()
      onClose()
    } catch (err) {
      // attached.length === 0 catches a non-422 failure (network drop, 500):
      // it carries no field problems at all, so `unhandled` alone would stay
      // empty and this banner would never show.
      const { parsed, attached, unhandled } = applyServerErrors<PropaneRecordFormData>(setFieldError, err, [
        'date',
        'tank_size_kg',
        'tank_quantity',
        'propane_liters',
        'price_per_unit',
        'cost',
        'vendor',
        'notes',
      ], { tank_size_kg: u.mass, propane_liters: editableAt(u.volume, LITERS_WIRE_DECIMALS) })
      if (attached.length === 0 || unhandled.length > 0) {
        setError(actionErrorMessage(parsed, t('propane.saveAction')))
      }
    }
  }

  return (
    <FormModalWrapper
      title={isEdit ? t('propane.editTitle') : t('propane.createTitle')}
      onClose={onClose}
      width="md"
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={isSubmitting}>
            {t('common:cancel')}
          </Button>
          <Button type="submit" form="propane-record-form" variant="primary" icon={Save} loading={isSubmitting}>
            {isSubmitting ? t('common:saving') : isEdit ? t('common:update') : t('common:create')}
          </Button>
        </>
      }
    >
        <form id="propane-record-form" onSubmit={handleSubmit(onSubmit)} className="space-y-4">
          {error && (
            <div className="bg-danger/10 border border-danger rounded-lg p-3">
              <p className="text-sm text-danger">{error}</p>
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <Field id="date" label={t('common:date')} required error={errors.date}>
              <Input type="date" id="date" {...register('date')} invalid={!!errors.date} disabled={isSubmitting} />
            </Field>
          </div>

          {/* Tank Information Section */}
          <div className="border-t border-border pt-4 mt-4">
            <h3 className="text-sm font-medium text-text mb-3">{t('propane.tankInfo')}</h3>

            <div className="grid grid-cols-2 gap-4">
              <Field id="tank_size_kg" label={t('propane.tankSize')} unit={u.mass.label} error={errors.tank_size_kg}>
                <Select
                  id="tank_size_kg"
                  {...register('tank_size_kg', { valueAsNumber: true })}
                  disabled={isSubmitting}
                  placeholder={t('propane.selectTankSize')}
                  options={TANK_SIZES.map((tank) => {
                    const label = t('propaneRecordForm.tankSizeOption', {
                      size: tank.nominal[units.mass],
                      unit: u.mass.label,
                      kind: t(tank.kind === 'rv' ? 'propaneRecordForm.tankKindRv' : 'propaneRecordForm.tankKindPortable'),
                    })
                    return { value: tankOptionValue(tank.kg), label }
                  })}
                />
              </Field>

              <Field id="tank_quantity" label={t('propane.numberOfTanks')} error={errors.tank_quantity}>
                <NumberInput id="tank_quantity" {...registerDecimal(register, 'tank_quantity')} invalid={!!errors.tank_quantity} disabled={isSubmitting} />
              </Field>
            </div>

            {(() => {
              // Parsed, not truthiness: the tank select is read as a number, so
              // an empty one is NaN, and `NaN && …` renders the text "NaN".
              const size = readNumber(tankSizeDisplay)
              const quantity = readNumber(tankQuantity)
              if (size === undefined || quantity === undefined || size <= 0 || quantity <= 0) return null
              // Same maths the auto-calc writes into the volume field, so the
              // hint can never quote a different number than the field gets.
              const display = displayVolumeForTank(size, quantity)
              return (
                <p className="text-xs text-text-mute mt-2">
                  {t('propaneRecordForm.autoCalculatedVolume', { value: display == null ? '' : formatAtPrecision(display, 2), unit: UnitFormatter.getVolumeUnit(units) })}
                </p>
              )
            })()}
          </div>

          <Field id="propane_liters" label={t('propaneRecordForm.propaneVolume')} unit={UnitFormatter.getVolumeUnit(units)} error={errors.propane_liters}>
            <NumberInput id="propane_liters" {...registerDecimal(register, 'propane_liters')} placeholder={VOLUME_EXAMPLES[units.volume].volume} invalid={!!errors.propane_liters} disabled={isSubmitting} />
          </Field>

          <div className="grid grid-cols-2 gap-4">
            <Field id="price_per_unit" label={`${t('fuel.pricePer')} ${UnitFormatter.getVolumeUnit(units)}`} error={errors.price_per_unit}>
              {/* Padded on the basis the price was read under: a legacy per tank price reads like money until it's saved per volume. */}
              <CurrencyInput id="price_per_unit" {...registerDecimal(register, 'price_per_unit', { minFractionDigits: priceBoxDigits(priceOrigin.basis, moneyDigits) })} placeholder={VOLUME_EXAMPLES[units.volume].price} invalid={!!errors.price_per_unit} disabled={isSubmitting} />
            </Field>
            <Field id="cost" label={t('common:totalCost')} error={errors.cost} hint={t('fuel.autoCalculatedHint')}>
              <CurrencyInput id="cost" {...registerDecimal(register, 'cost', { minFractionDigits: moneyDigits })} placeholder="30.44" invalid={!!errors.cost} disabled={isSubmitting} />
            </Field>
          </div>

          <Field id="vendor" label={t('propane.vendorLocation')} error={errors.vendor}>
            <Input type="text" id="vendor" {...register('vendor')} placeholder={t('propaneRecordForm.vendorPlaceholder')} invalid={!!errors.vendor} disabled={isSubmitting} />
          </Field>

          <Field id="notes" label={t('common:notes')} error={errors.notes}>
            <Textarea id="notes" rows={3} {...register('notes')} placeholder={t('common:additionalNotes')} invalid={!!errors.notes} disabled={isSubmitting} />
          </Field>
        </form>
    </FormModalWrapper>
  )
}

// Pins its units for as long as it is open (R4).
export default withUnitSession(PropaneRecordForm)
