import { useState, useMemo, useEffect, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Fuel, Plus, Edit, Trash2, TrendingUp, Search, Download, Upload, Truck, Gauge, ChevronLeft, ChevronRight, Paperclip } from 'lucide-react'
import { toast } from 'sonner'
import type { FuelRecord, TankEthanolReading } from '../types/fuel'
import type { Vehicle } from '../types/vehicle'
import { formatDateForDisplay } from '../utils/dateUtils'
import { formatCurrency, RATE_DIGITS } from '../utils/formatUtils'
import { useCurrencyPreference } from '../hooks/useCurrencyPreference'
import api from '../services/api'
import { useAccountUnitPreference, useUnitPreference } from '../hooks/useUnitPreference'
import { useUnitFormat } from '../hooks/useUnitFormat'
import { UnitFormatter } from '../utils/units'
import {
  costPerDistanceUnitLabel,
  formatCostPerDistance,
  formatFuelRate,
  fuelRateLabel,
} from '../utils/unitFormat'
import { formatPricePerUnit, storedPriceBasis } from '../utils/decimalSafe'
import { getUsageTracking } from '../utils/usageTracking'
import {
  useFuelRecords,
  useDeleteFuelRecord,
  useImportFuelCSV,
  useShowSavedFuelRecord,
  useTankEthanolSuggestions,
  useUpdateFuelRecord,
} from '../hooks/queries/useFuelRecords'
import { useCsvImportHandler } from '../hooks/useCsvImportHandler'
import { useDownloadExport } from '../hooks/useDownloadExport'
import { getActionErrorMessage } from '../utils/httpErrorHandler'
import { FUEL_IMPORT_KEYS } from '../utils/importSummary'
import { Button, IconButton, Card, Mono, DataTable, Badge, SearchField, EmptyState, Checkbox, Select, useConfirm } from './ui'
import type { DataTableColumn } from './ui'
import FuelImportOptionsDrawer, { type FuelImportOptions } from './FuelImportOptionsDrawer'

type ImportFormat = 'csv' | 'fuelio' | 'drivvo' | 'tesla' | 'external'

interface FuelRecordListProps {
  vin: string
  onAddClick: () => void
  onEditClick: (record: FuelRecord) => void
}

export default function FuelRecordList({ vin, onAddClick, onEditClick }: FuelRecordListProps) {
  const { t } = useTranslation('vehicles')
  const confirm = useConfirm()
  const [searchQuery, setSearchQuery] = useState('')
  const [includeHauling, setIncludeHauling] = useState(false)
  const [vehicleFuelType, setVehicleFuelType] = useState<string>('')
  // Off until the vehicle says flex, so a non-flex car never asks LiveLink for chips.
  const [isFlexFuel, setIsFlexFuel] = useState(false)
  // Task 13 — which usage dimension(s) this vehicle tracks, driving mileage
  // vs. fuel-rate column + stat visibility below. Defaults mirror
  // getUsageTracking's own distance-primary default so the table doesn't
  // flash the wrong columns before the vehicle fetch resolves.
  const [vehicleUsageUnit, setVehicleUsageUnit] = useState<string>('distance')
  const [vehicleSecondaryUsageEnabled, setVehicleSecondaryUsageEnabled] = useState<boolean>(false)
  const [importFormat, setImportFormat] = useState<ImportFormat>('csv')
  // A third-party file waits here while the options drawer asks how to read it.
  const [pendingFile, setPendingFile] = useState<File | null>(null)
  // ★ No `system` here any more. The last two consumers were
  // `UnitFormatter.getCostPerDistanceLabel(system)` and its formatter, which
  // decided a DISTANCE on a binary collapsed from VOLUME; both now read
  // `units.distance` through `utils/unitFormat.ts`.
  const { showBoth, units } = useUnitPreference()
  // Rates with a distance underneath stay in the ACCOUNT's units (#172 D3),
  // like fuel economy: the vehicle's odometer unit covers its distances and
  // speeds, not its cost or DEF per distance. Label and number share this set.
  const { units: accountUnits } = useAccountUnitPreference()
  const u = useUnitFormat()
  const { currencyCode, locale } = useCurrencyPreference()

  // Phase 3.8 — paginate the fuel-records list. rc1 silently capped
  // at 100 with no indication; surfaced by issue #69. 50 per page is
  // a reasonable default — covers ~6 months for a typical commuter
  // and keeps initial render snappy.
  const PAGE_SIZE = 50
  const [page, setPage] = useState(0)

  const { data, isLoading, error } = useFuelRecords(vin, includeHauling, {
    skip: page * PAGE_SIZE,
    limit: PAGE_SIZE,
  })
  const deleteMutation = useDeleteFuelRecord(vin)
  const updateMutation = useUpdateFuelRecord(vin)
  const showSaved = useShowSavedFuelRecord(vin)
  // The rows whose chip save is still out. The mutation itself only tracks its latest call,
  // so a second tap would hand the first row its chip back mid-save.
  const [savingIds, setSavingIds] = useState<ReadonlySet<number>>(() => new Set())
  const importMutation = useImportFuelCSV(vin)
  const { fileInputRef, openPicker, clearPicker, post } = useCsvImportHandler({
    send: (formData, callbacks) => importMutation.mutate({ formData, format: importFormat }, callbacks),
    // Fuel's count line is one key with all three counts.
    summarize: (result) =>
      t('fuelList.importCompleted', {
        success: result.success_count,
        skipped: result.skipped_count,
        errors: result.error_count,
      }),
    listKeys: FUEL_IMPORT_KEYS,
    action: t('fuelList.importAction'),
  })

  const records = useMemo(() => data?.records ?? [], [data?.records])
  // The page's fill-ups with no tank figure, ascending so the ask's key holds still.
  const recordIds = useMemo(
    () => records.filter((r) => r.tank_ethanol_pct == null).map((r) => r.id).sort((a, b) => a - b),
    [records],
  )
  const suggestions = useTankEthanolSuggestions(vin, recordIds, isFlexFuel)
  const totalRecords = data?.total ?? records.length
  const totalPages = Math.max(1, Math.ceil(totalRecords / PAGE_SIZE))
  const canPrev = page > 0
  const canNext = page < totalPages - 1

  // Reset to page 0 when the includeHauling toggle changes (the
  // record set changes and the prior page may be empty/out of range).
  useEffect(() => {
    setPage(0)
  }, [includeHauling])
  const averageEconomy = data?.average_l_per_100km != null ? parseFloat(String(data.average_l_per_100km)) : null
  // Task 13 — hours-economy averages (canonical L/hr + currency/hr), null
  // for a pure-distance vehicle (no engine_hours-bearing fuel records).
  const averageFuelRate = data?.average_l_per_hr != null ? parseFloat(String(data.average_l_per_hr)) : null
  const averageCostPerHr = data?.average_cost_per_hr != null ? parseFloat(String(data.average_cost_per_hr)) : null

  // Which usage dimension(s) this vehicle tracks — drives mileage/economy
  // vs. fuel-rate column + stat visibility (a dual vehicle shows both).
  const { tracksDistance, tracksHours } = getUsageTracking({
    usage_unit: vehicleUsageUnit,
    secondary_usage_enabled: vehicleSecondaryUsageEnabled,
  })

  // Fetch vehicle data to determine fuel type
  useEffect(() => {
    const fetchVehicle = async () => {
      try {
        const response = await api.get(`/vehicles/${vin}`)
        const vehicleData: Vehicle = response.data
        setVehicleFuelType(vehicleData.fuel_type || '')
        setIsFlexFuel(vehicleData.is_flex_fuel === true)
        setVehicleUsageUnit(vehicleData.usage_unit || 'distance')
        setVehicleSecondaryUsageEnabled(!!vehicleData.secondary_usage_enabled)
      } catch {
        // Silent fail - non-critical for display
      }
    }
    fetchVehicle()
  }, [vin])

  // Filter records based on search query
  const filteredRecords = useMemo(() => {
    if (!searchQuery.trim()) return records

    const query = searchQuery.toLowerCase()
    return records.filter(
      (r) =>
        (r.notes && r.notes.toLowerCase().includes(query))
    )
  }, [records, searchQuery])

  // Export in the units the user actually reads. Storage is
  // metric-canonical, so without this an imperial account got a
  // metric file (#128). The backend stamps a `unit_system` column
  // so re-importing converts back correctly.
  //
  // `units` is deliberately NOT sent. It used to carry `system`, the
  // binary metric/imperial collapse of the account's volume unit, which
  // meant an account with mixed preferences (km with UK gallons, say)
  // asked for a clean preset and never received its own units. Omitting
  // the parameter tells the backend to export in the caller's resolved
  // unit set, which CSV schema v6 spells out per column
  // (`Odometer (km)`, `Volume (gal_uk)`).
  const { exporting, run: handleExportCSV } = useDownloadExport(
    `/export/vehicles/${vin}/fuel/csv`,
    'fuel_records.csv',
    t('fuelList.exportAction'),
  )

  const handleImportCSV = (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    if (!file) return

    // Our own CSV names its units in the headers. The others don't, so a
    // miles export would land as km unless somebody says otherwise.
    if (importFormat === 'csv') {
      post(file)
      return
    }
    setPendingFile(file)
  }

  const handleImportOptionsConfirm = (opts: FuelImportOptions): void => {
    if (!pendingFile) return
    post(pendingFile, { odometer_unit: opts.odometerUnit, decimal_separator: opts.decimalSeparator })
    setPendingFile(null)
  }

  // Clearing the input is what lets the same file be picked again.
  const handleImportOptionsClose = (): void => {
    setPendingFile(null)
    clearPicker()
  }

  const handleDelete = async (recordId: number): Promise<void> => {
    if (!(await confirm({ message: t('fuelList.confirmDelete'), confirmLabel: t('common:delete') }))) {
      return
    }

    deleteMutation.mutate(recordId, {
      onError: (err) => {
        toast.error(getActionErrorMessage(err, t('fuelList.deleteAction')))
      },
    })
  }

  // A tap is the consent: it saves this one figure and nothing else. Refused, the chip stays.
  // Each tap gets its own promise, since mutate's onError only fires for the latest call.
  // The row stays held until the list has the figure: an edit opened before then would seed
  // the old blank, and its next save would clear the figure again.
  const saveSuggestion = (recordId: number, pct: number): void => {
    setSavingIds((ids) => new Set(ids).add(recordId))
    updateMutation
      .mutateAsync({ id: recordId, tank_ethanol_pct: pct })
      .then((saved: unknown) => showSaved(recordId, saved))
      .catch((err: unknown) => {
        toast.error(getActionErrorMessage(err, t('fuelList.tankEthanolChipAction')))
      })
      .finally(() => {
        setSavingIds((ids) => {
          const next = new Set(ids)
          next.delete(recordId)
          return next
        })
      })
  }

  const formatDate = (dateString: string) => {
    return formatDateForDisplay(dateString)
  }

  // Conditional column visibility based on fuel_type
  const isPropane = vehicleFuelType?.toLowerCase().includes('propane')
  const showPropaneColumn = isPropane
  // #164 — only when some loaded record carries a rating, so vehicles that
  // never track octane keep their table width.
  const showOctaneColumn = records.some((r) => r.octane != null)
  // #211 — likewise for the EN 16942 pump label (E10, B7, XTL…).
  const showFuelGradeColumn = records.some((r) => !!r.fuel_grade)
  // What LiveLink read for a row, offered only on a flex car and only where no figure is stored.
  const chipFor = (r: FuelRecord): TankEthanolReading | undefined =>
    isFlexFuel && r.tank_ethanol_pct == null ? suggestions.get(r.id) : undefined
  // Like octane: only when a loaded record has a figure (0 counts), or LiveLink has one to offer.
  const showTankEthanolColumn = records.some((r) => r.tank_ethanol_pct != null) || (isFlexFuel && suggestions.size > 0)
  // A fuel line's badge name: its pump blend when it has one, else the fuel itself (#344).
  const lineFuelName = (line: FuelRecord['lines'][number]): string =>
    line.ethanol_pct != null
      ? t('fuelList.lineFuelBlend', { pct: line.ethanol_pct })
      : line.fuel_type === 'e85' ? t('fuelList.lineFuelE85') : t('fuelList.lineFuelGasoline')

  const columns: DataTableColumn<FuelRecord>[] = [
    { id: 'date', header: t('fuelList.date'), mono: true, render: (r) => formatDate(r.date) },
    ...(tracksDistance ? [{
      id: 'mileage', header: t('fuelList.mileage'), align: 'right' as const, mono: true,
      render: (r: FuelRecord) => r.odometer_km != null ? u.distance.format(parseFloat(String(r.odometer_km))) : '-',
    }] : []),
    { id: 'volume', header: t('fuelList.volumeUnit', { unit: UnitFormatter.getVolumeUnit(units) }), align: 'right', mono: true,
      render: (r): ReactNode => {
        const total = r.liters ? UnitFormatter.formatVolume(parseFloat(r.liters.toString()), units, showBoth) : '-'
        // A cached record from before #344 has no lines, so it reads as one fuel.
        const lines = r.lines ?? []
        if (lines.length === 0) return total
        return (
          <div className="flex flex-col items-end gap-1">
            <span>{total}</span>
            <span role="group" aria-label={t('fuelList.linesLabel')} className="flex flex-wrap justify-end gap-1">
              {lines.map((line, index) => (
                <Badge key={index} tone="muted">
                  {t('fuelList.lineChip', { fuel: lineFuelName(line), volume: UnitFormatter.formatVolumeShort(Number(line.liters), units) })}
                </Badge>
              ))}
            </span>
          </div>
        )
      } },
    ...(showPropaneColumn ? [{
      id: 'propane', header: t('fuelList.propaneUnit', { unit: UnitFormatter.getVolumeUnit(units) }), align: 'right' as const, mono: true,
      render: (r: FuelRecord) => r.propane_liters ? UnitFormatter.formatVolume(parseFloat(r.propane_liters.toString()), units, showBoth) : '-',
    }] : []),
    ...(showFuelGradeColumn ? [{
      id: 'fuel_grade', header: t('fuelList.fuelGrade'), mono: true,
      render: (r: FuelRecord) => r.fuel_grade || '-',
    }] : []),
    ...(showOctaneColumn ? [{
      id: 'octane', header: t('fuelList.octane'), align: 'right' as const, mono: true,
      // B4 — "95 RON" / "91 AKI"; a legacy fill-up with no scale shows the number alone.
      render: (r: FuelRecord) =>
        r.octane != null ? (r.octane_scale ? `${r.octane} ${r.octane_scale}` : String(r.octane)) : '-',
    }] : []),
    ...(showTankEthanolColumn ? [{
      id: 'tank_ethanol', header: t('fuelList.tankEthanol'), align: 'right' as const, mono: true,
      render: (r: FuelRecord): ReactNode => {
        if (r.tank_ethanol_pct != null) return String(r.tank_ethanol_pct)
        const chip = chipFor(r)
        if (chip == null) return '-'
        const label = t('fuelList.tankEthanolChipLabel', { pct: chip.ethanol_pct })
        return (
          <Button
            variant="accentTint"
            size="sm"
            aria-label={label}
            title={label}
            disabled={savingIds.has(r.id)}
            onClick={() => saveSuggestion(r.id, chip.ethanol_pct)}
          >
            {t('fuelList.tankEthanolChip', { pct: chip.ethanol_pct })}
          </Button>
        )
      },
    }] : []),
    // B8: generic truthful header. The row value already respects every price_basis
    // via formatPricePerUnit(…, r.price_basis), so a volume-only "Price/L" heading would
    // lie for per_weight/per_kwh/per_tank rows. "Unit price" is honest across all four.
    // A NULL basis reads the way the form opens it (migration 084), so a litre price shows per gallon here too.
    { id: 'price', header: t('fuelList.unitPrice'), align: 'right', mono: true,
      render: (r) => formatPricePerUnit(r.price_per_unit, units, storedPriceBasis(r), { currencyCode, locale }) },
    { id: 'cost', header: t('fuelList.totalCost'), align: 'right', mono: true,
      render: (r) => r.cost ? formatCurrency(parseFloat(r.cost.toString()), { currencyCode, locale }) : '-' },
    ...(tracksDistance ? [{
      id: 'economy', header: t('fuelList.fuelEconomy'),
      render: (r: FuelRecord) => r.l_per_100km
        ? <Badge tone="success">{u.consumption.format(parseFloat(r.l_per_100km.toString()))}</Badge>
        : <span className="text-sm text-text-mute">-</span>,
    }] : []),
    // Task 13 — engine-hours economy (canonical L/hr storage, read in the
    // reader's own volume unit per hour).
    ...(tracksHours ? [{
      id: 'fuelRate', header: t('fuelList.fuelRate'),
      render: (r: FuelRecord) => r.l_per_hr
        ? <Badge tone="success">{formatFuelRate(units, parseFloat(r.l_per_hr.toString()), showBoth)}</Badge>
        : <span className="text-sm text-text-mute">-</span>,
    }] : []),
    { id: 'fullTank', header: t('fuelList.fullTank'),
      render: (r) => r.is_full_tank ? <Badge>{t('fuelList.full')}</Badge> : <Badge tone="muted">{t('fuelList.partial')}</Badge> },
    { id: 'hauling', header: t('fuelList.hauling'),
      render: (r) => r.is_hauling
        ? <Badge tone="warning" icon={Truck}>{t('fuelList.towing')}</Badge>
        : <span className="text-sm text-text-mute">-</span> },
    { id: 'actions', header: t('fuelList.actions'), align: 'right',
      render: (r) => (
        <div className="flex justify-end gap-2">
          {/* The files live on the edit form, so the paperclip opens it. */}
          {r.attachment_count > 0 && (
            <Button
              variant="ghost"
              size="sm"
              icon={Paperclip}
              aria-label={t('fuelList.attachmentCount', { count: r.attachment_count })}
              title={t('fuelList.attachmentCount', { count: r.attachment_count })}
              disabled={savingIds.has(r.id)}
              onClick={() => onEditClick(r)}
            >
              <Mono>{r.attachment_count}</Mono>
            </Button>
          )}
          <IconButton icon={Edit} label={t('common:edit')} variant="ghost" size="sm" disabled={savingIds.has(r.id)} onClick={() => onEditClick(r)} />
          <IconButton
            icon={Trash2}
            label={t('common:delete')}
            variant="danger"
            size="sm"
            disabled={deleteMutation.isPending && deleteMutation.variables === r.id}
            onClick={() => void handleDelete(r.id)}
          />
        </div>
      ) },
  ]

  const importFormatOptions: { value: ImportFormat; label: string }[] = [
    { value: 'csv', label: t('fuelList.importFormatCsv') },
    { value: 'fuelio', label: t('fuelList.importFormatFuelio') },
    { value: 'drivvo', label: t('fuelList.importFormatDrivvo') },
    { value: 'tesla', label: t('fuelList.importFormatTesla') },
    { value: 'external', label: t('fuelList.importFormatAuto') },
  ]

  if (isLoading) {
    return (
      <div className="flex justify-center items-center min-h-[200px]">
        <div className="text-text-mute">{t('fuelList.loading')}</div>
      </div>
    )
  }

  if (error) {
    return (
      <div className="bg-danger/10 border border-danger rounded-lg p-4">
        <p className="text-danger">{getActionErrorMessage(error, t('fuelList.loadAction'))}</p>
      </div>
    )
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:justify-between sm:items-center">
        <div className="flex items-center gap-2">
          <Fuel aria-hidden="true" className="w-5 h-5 text-text-mute" />
          <h3 className="text-lg font-semibold text-text">{t('fuelList.title')}</h3>
          <span className="text-sm text-text-mute">
            (
            {totalRecords > PAGE_SIZE
              ? t('fuelList.paginatedCount', { shown: records.length, total: totalRecords })
              : t('fuelList.recordCount', { count: records.length })}
            )
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {records.length > 0 && (
            <SearchField
              label={t('fuelList.searchPlaceholder')}
              placeholder={t('fuelList.searchPlaceholder')}
              value={searchQuery}
              onChange={setSearchQuery}
              className="flex-1 min-w-[10rem] sm:flex-none sm:w-56"
            />
          )}
          <input ref={fileInputRef} type="file" accept=".csv,text/csv" onChange={handleImportCSV} className="hidden" />
          <Select
            id="fuel-import-format"
            aria-label={t('fuelList.importFormat')}
            value={importFormat}
            onChange={(e) => setImportFormat(e.target.value as ImportFormat)}
            options={importFormatOptions}
            className="w-40"
          />
          <Button variant="secondary" icon={Upload} onClick={openPicker} loading={importMutation.isPending} title={t('fuelList.importFromCSV')}>
            {importMutation.isPending ? t('fuelList.importing') : t('fuelList.importCSV')}
          </Button>
          {records.length > 0 && (
            <Button variant="secondary" icon={Download} onClick={handleExportCSV} loading={exporting} title={t('fuelList.exportToCSV')}>
              {exporting ? t('fuelList.exporting') : t('fuelList.exportCSV')}
            </Button>
          )}
          <Button variant="primary" icon={Plus} onClick={onAddClick}>
            {t('fuelList.addFillUp')}
          </Button>
        </div>
      </div>

      {searchQuery && (
        <div className="text-sm text-text-mute">
          {t('fuelList.showingResults', { shown: filteredRecords.length, total: records.length })}
        </div>
      )}

      {/* Inline Analytics Cards */}
      {records.length > 0 && (() => {
        const totalCost = records.reduce((sum, r) => sum + (r.cost ? parseFloat(String(r.cost)) : 0), 0)
        const totalLiters = records.reduce((sum, r) => sum + (r.liters ? parseFloat(String(r.liters)) : 0), 0)
        const avgCostPerLiter = totalLiters > 0 ? totalCost / totalLiters : null
        const odometers = records
          .map(r => r.odometer_km != null ? parseFloat(String(r.odometer_km)) : null)
          .filter((v): v is number => v != null && !isNaN(v))
        const costPerKm = odometers.length >= 2
          ? totalCost / (Math.max(...odometers) - Math.min(...odometers))
          : null

        // The towing toggle lives in the average card, so the card stays while
        // there is towing to switch on: a vehicle whose every tank towed has no
        // average with towing left out (#181).
        const showAverageCard =
          averageEconomy !== null || includeHauling || records.some((r) => r.is_hauling)

        return (
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            {tracksDistance && showAverageCard && (
              <Card padding="sm">
                <div className="flex items-center gap-1 text-xs text-text-mute mb-1">
                  <TrendingUp aria-hidden="true" className="w-3 h-3" />
                  <span>{t('fuelList.avgFuelEconomy')}</span>
                </div>
                <Mono size="2xl" weight="bold">
                  {averageEconomy !== null ? u.consumption.format(averageEconomy) : '—'}
                </Mono>
                <div className="mt-1">
                  <Checkbox
                    id="fuel-incl-towing"
                    label={t('fuelList.inclTowing')}
                    checked={includeHauling}
                    onChange={(e) => setIncludeHauling(e.target.checked)}
                  />
                </div>
              </Card>
            )}
            {totalCost > 0 && (
              <Card padding="sm">
                <div className="flex items-center gap-1 text-xs text-text-mute mb-1">
                  <span>{t('fuelList.totalSpent')}</span>
                </div>
                <Mono size="2xl" weight="bold">{formatCurrency(totalCost, { currencyCode, locale })}</Mono>
                <Mono size="sm" tone="muted" className="mt-1 block">{t('fuelList.volumeTotal', { value: UnitFormatter.formatVolumeShort(totalLiters, units) })}</Mono>
              </Card>
            )}
            {avgCostPerLiter !== null && (
              <Card padding="sm">
                <div className="flex items-center gap-1 text-xs text-text-mute mb-1">
                  <Gauge aria-hidden="true" className="w-3 h-3" />
                  <span>{t('fuelList.avgCostPerVolume', { unit: UnitFormatter.getVolumeUnit(units) })}</span>
                </div>
                <Mono size="2xl" weight="bold">{UnitFormatter.formatCostPerVolume(avgCostPerLiter, units, currencyCode, locale)}</Mono>
              </Card>
            )}
            {tracksDistance && costPerKm !== null && isFinite(costPerKm) && (
              <Card padding="sm">
                <div className="flex items-center gap-1 text-xs text-text-mute mb-1">
                  <Truck aria-hidden="true" className="w-3 h-3" />
                  <span>{t('fuelList.costPerDistance', { unit: costPerDistanceUnitLabel(accountUnits) })}</span>
                </div>
                <Mono size="2xl" weight="bold">{formatCostPerDistance(accountUnits, costPerKm, currencyCode, locale)}</Mono>
              </Card>
            )}
            {/* Task 13 — engine-hours economy stats. */}
            {tracksHours && averageFuelRate !== null && (
              <Card padding="sm">
                <div className="flex items-center gap-1 text-xs text-text-mute mb-1">
                  <Gauge aria-hidden="true" className="w-3 h-3" />
                  <span>{t('fuelList.avgFuelRate', { unit: fuelRateLabel(units) })}</span>
                </div>
                <Mono size="2xl" weight="bold">{formatFuelRate(units, averageFuelRate, showBoth)}</Mono>
              </Card>
            )}
            {tracksHours && averageCostPerHr !== null && (
              <Card padding="sm">
                <div className="flex items-center gap-1 text-xs text-text-mute mb-1">
                  <span>{t('fuelList.costPerHour')}</span>
                </div>
                <Mono size="2xl" weight="bold">{formatCurrency(averageCostPerHr, { currencyCode, locale, fractionDigits: RATE_DIGITS })}</Mono>
              </Card>
            )}
          </div>
        )
      })()}

      {records.length === 0 ? (
        <EmptyState
          icon={Fuel}
          title={t('fuelList.noRecords')}
          description={t('fuelList.noRecordsDesc')}
          action={<Button variant="primary" icon={Plus} onClick={onAddClick}>{t('fuelList.addFirstFillUp')}</Button>}
        />
      ) : (
        <Card padding="none">
          <DataTable
            caption={t('fuelList.tableCaption')}
            columns={columns}
            rows={filteredRecords}
            rowKey={(r) => String(r.id)}
            emptyState={<EmptyState size="sm" icon={Search} title={t('fuelList.noMatchingRecords')} />}
          />
        </Card>
      )}

      {/* Phase 3.8 pagination controls */}
      {totalRecords > PAGE_SIZE && (
        <div className="flex items-center justify-between text-sm">
          <span className="text-text-mute">
            {t('fuelList.pageRange', { start: page * PAGE_SIZE + 1, end: Math.min(totalRecords, (page + 1) * PAGE_SIZE), total: totalRecords })}
          </span>
          <div className="flex items-center gap-2">
            <IconButton icon={ChevronLeft} label={t('common:previous')} variant="surface" size="sm" onClick={() => setPage((p) => Math.max(0, p - 1))} disabled={!canPrev} />
            <span className="text-text-mute">{t('fuelList.pageOf', { page: page + 1, total: totalPages })}</span>
            <IconButton icon={ChevronRight} label={t('common:next')} variant="surface" size="sm" onClick={() => setPage((p) => p + 1)} disabled={!canNext} />
          </div>
        </div>
      )}

      {records.length > 0 && records.some((r) => r.notes) && (
        <div className="bg-surface-2 border border-border rounded-lg p-4">
          <h4 className="text-sm font-medium text-text mb-2">{t('fuelList.notes')}:</h4>
          <div className="space-y-2">
            {records.filter((r) => r.notes).map((record) => (
              <div key={record.id} className="text-sm">
                <span className="text-text-mute">{formatDate(record.date)}:</span>
                <span className="text-text ml-2">{record.notes}</span>
              </div>
            ))}
          </div>
        </div>
      )}

      <FuelImportOptionsDrawer
        open={pendingFile !== null}
        formatLabel={importFormatOptions.find((o) => o.value === importFormat)?.label ?? ''}
        defaultOdometerUnit={units.distance}
        onConfirm={handleImportOptionsConfirm}
        onClose={handleImportOptionsClose}
      />
    </div>
  )
}
