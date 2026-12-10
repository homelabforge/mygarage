import { useLayoutEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Plus, Trash2 } from 'lucide-react'
import { unitLabel, type SupplyUnit } from '../utils/supplyUnits'
import type { SupplyUsedEntry } from '../types/serviceVisit'
import type { Supply } from '../types/supplies'
import { NumberInput, Select } from './ui'
import { readTypedNumber, toInputText } from '../utils/decimalInput'

interface SupplyUsedPickerProps {
  value: SupplyUsedEntry[]
  onChange: (next: SupplyUsedEntry[]) => void
  // The visit's vehicle VIN. Scopes the ADDABLE options to shared + this-vehicle
  // supplies (an existing hydrated row for any other supply still resolves its
  // name from the full `supplies` list below).
  vin: string
  // Full (active + archived, UNFILTERED by vin) list, resolved once by ServiceVisitForm and
  // threaded down, NOT fetched here. A second independent useSupplies() call
  // in this component would race the parent's: a usage added against a supply
  // the parent's own lookup hasn't resolved yet would silently vanish from the
  // submit payload (mapSuppliesUsedForSubmit can't convert what it can't find).
  supplies: Supply[]
  // ServiceVisitForm's pinned unit per supply. Labels read the same map submit
  // converts with, so they can't disagree.
  unitsBySupplyId: Map<number, SupplyUnit>
  disabled?: boolean
}

/** A row's quantity box. The row holds the number; this holds what was typed. */
function QuantityInput({
  quantity,
  onChange,
  disabled,
  'aria-label': ariaLabel,
}: {
  quantity: number
  onChange: (quantity: number) => void
  disabled: boolean
  'aria-label': string
}) {
  const [text, setText] = useState(() => toInputText(quantity))
  // The number this text stands for. Rows are keyed by position, so when one
  // above is removed (or an edit hydrates) the number changes under this box.
  const [shown, setShown] = useState(quantity)
  if (!Object.is(shown, quantity)) {
    setShown(quantity)
    setText(Number.isNaN(quantity) ? '' : toInputText(quantity))
  }
  return (
    <NumberInput
      value={text}
      onChange={(e) => {
        // Blank stays 0, as before; text that isn't a number is NaN, which the form refuses.
        const next = readTypedNumber(e.target.value) ?? 0
        setText(e.target.value)
        setShown(next)
        onChange(next)
      }}
      disabled={disabled}
      aria-label={ariaLabel}
      parsedOnChange
    />
  )
}

/**
 * Consume-picker for a service line item: which supplies (fluids, filters,
 * parts) were used, and how much, each in its supply's display unit. The
 * caller (LineItemEditor -> ServiceVisitForm) owns display<->canonical
 * conversion; this component only ever reads/writes display-unit quantities.
 */
export default function SupplyUsedPicker({
  value,
  onChange,
  vin,
  supplies,
  unitsBySupplyId,
  disabled = false,
}: SupplyUsedPickerProps) {
  const { t } = useTranslation('forms')
  const suppliesById = new Map(supplies.map((s) => [s.id, s]))
  const usedSupplyIds = new Set(value.map((row) => row.supply_id))
  // Only ACTIVE supplies can be picked for a NEW usage row. An archived supply
  // already in use (via edit-hydration) stays selectable in its own row below
  // (see rowOptions) so past usage isn't orphaned, but it's never offered as
  // a fresh choice.
  // Addable = ACTIVE and shared (vin null) or pinned to THIS vehicle, and not
  // already used. (The full `supplies` list is vin-unfiltered so existing rows
  // resolve names; but a supply pinned to another vehicle must never be OFFERED,
  // since the backend would reject it, so scope the addable set here.)
  const addableSupplies = supplies.filter(
    (s) => s.is_active && (s.vin == null || s.vin === vin) && !usedSupplyIds.has(s.id),
  )

  const handleAddRow = () => {
    const firstAvailable = addableSupplies[0]
    if (!firstAvailable) return
    onChange([...value, { supply_id: firstAvailable.id, quantity: 0 }])
  }

  const handleSupplyChange = (rowIndex: number, supplyId: number) => {
    onChange(value.map((row, i) => (i === rowIndex ? { ...row, supply_id: supplyId } : row)))
  }

  // A mark switch can re-read two rows before a re-render brings the new value,
  // so each change builds on the last one instead of on this render's rows.
  const latest = useRef(value)
  useLayoutEffect(() => {
    latest.current = value
  })
  const handleQuantityChange = (rowIndex: number, quantity: number) => {
    latest.current = latest.current.map((row, i) => (i === rowIndex ? { ...row, quantity } : row))
    onChange(latest.current)
  }

  const handleRemoveRow = (rowIndex: number) => {
    onChange(value.filter((_, i) => i !== rowIndex))
  }

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <label className="block text-sm font-medium text-garage-text">{t('service.suppliesUsed')}</label>
        <button
          type="button"
          onClick={handleAddRow}
          disabled={disabled || addableSupplies.length === 0}
          className="flex items-center gap-1 text-sm text-(--accent-fg) hover:text-(--accent-fg)/80 disabled:opacity-50 disabled:cursor-not-allowed"
        >
          <Plus className="w-3.5 h-3.5" />
          {t('service.suppliesAddRow')}
        </button>
      </div>

      {value.length === 0 ? (
        <p className="text-xs text-garage-text-muted">{t('service.suppliesNone')}</p>
      ) : (
        <div className="space-y-2">
          {value.map((row, rowIndex) => {
            const supply = suppliesById.get(row.supply_id)
            const supplyName = supply?.name ?? `#${row.supply_id}`
            const quantityUnit = unitLabel(unitsBySupplyId.get(row.supply_id) ?? 'count')
            // Row's own select keeps its current supply as an option even if it's
            // archived (not in addableSupplies) or, defensively, also picked by
            // another row (shouldn't happen via handleAddRow, but a hydrated or
            // hand-edited value could carry a duplicate).
            const rowOptions = supplies.filter((s) => s.id === row.supply_id || (s.is_active && !usedSupplyIds.has(s.id)))

            return (
              <div key={rowIndex} className="flex items-center gap-2">
                <div className="flex-1">
                  <Select
                    value={row.supply_id}
                    onChange={(e) => handleSupplyChange(rowIndex, Number(e.target.value))}
                    disabled={disabled}
                    aria-label={t('service.suppliesUsed')}
                    options={[
                      ...(supply == null ? [{ value: String(row.supply_id), label: supplyName }] : []),
                      ...rowOptions.map((s) => ({ value: String(s.id), label: s.name })),
                    ]}
                  />
                </div>
                <div className="w-28 flex items-center gap-1">
                  <QuantityInput
                    quantity={row.quantity}
                    onChange={(quantity) => handleQuantityChange(rowIndex, quantity)}
                    disabled={disabled}
                    aria-label={t('service.suppliesQuantityOf', { supply: supplyName })}
                  />
                  {quantityUnit && <span className="text-xs text-garage-text-muted flex-shrink-0">{quantityUnit}</span>}
                </div>
                <button
                  type="button"
                  onClick={() => handleRemoveRow(rowIndex)}
                  disabled={disabled}
                  aria-label={t('service.suppliesRemoveNamed', { supply: supplyName })}
                  title={t('service.suppliesRemoveNamed', { supply: supplyName })}
                  className="p-1 text-danger hover:bg-danger/10 rounded disabled:opacity-50"
                >
                  <Trash2 className="w-4 h-4" />
                </button>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
