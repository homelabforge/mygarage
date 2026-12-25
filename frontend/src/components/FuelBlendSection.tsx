/**
 * Fuel economy by ethanol blend, on the Analytics page.
 *
 * Its own endpoint and fetch, like the tire section, so a failure here can't
 * take the page down. Every figure comes in canonical units and goes through
 * the reader's adapters; cost per distance keeps the account's units.
 */

import { useEffect, useId, useState, type ReactElement } from 'react'
import { useTranslation } from 'react-i18next'
import { Fuel } from 'lucide-react'

import api from '@/services/api'
import { getActiveLocale } from '@/constants/i18n'
import type { components } from '@/types/api.generated'
import { useAccountUnitPreference } from '../hooks/useUnitPreference'
import { useCurrencyPreference } from '../hooks/useCurrencyPreference'
import { useUnitFormat } from '../hooks/useUnitFormat'
import {
  formatAtPrecision,
  formatCostPerSingleDistanceUnit,
  formatNumber,
  singleDistanceUnitLabel,
} from '../utils/unitFormat'
import { num } from '../utils/wireNumber'

type FuelBlendSummary = components['schemas']['FuelBlendSummary']
type FuelBlendBand = components['schemas']['FuelBlendBand']

/**
 * Fetch this vehicle's economy by blend, once per mount.
 *
 * useEffect and api.get like the tire section, since the page tests have no
 * QueryClientProvider. No cache either, so a figure saved from the fill-up
 * list shows on the next visit. A failed fetch leaves data null.
 */
function useFuelBlendAnalytics(vin: string): { data: FuelBlendSummary | null } {
  const [data, setData] = useState<FuelBlendSummary | null>(null)

  useEffect(() => {
    if (!vin) return
    let cancelled = false
    api
      .get<FuelBlendSummary>(`/analytics/vehicles/${vin}/fuel-blends`)
      .then((response) => {
        if (!cancelled) setData(response.data)
      })
      .catch((err: unknown) => {
        console.error('Failed to fetch fuel blend analytics:', err)
      })
    return () => {
      cancelled = true
    }
  }, [vin])

  return { data }
}

interface FuelBlendSectionProps {
  vin: string
}

export default function FuelBlendSection({ vin }: FuelBlendSectionProps): ReactElement | null {
  const { t } = useTranslation('analytics')
  const u = useUnitFormat()
  // Cost per distance is a rate, so it stays in the account's units like the page's cost card (#172).
  const { units: accountUnits } = useAccountUnitPreference()
  const { currencyCode, locale } = useCurrencyPreference()
  const hintId = useId()
  const { data } = useFuelBlendAnalytics(vin)

  // Nothing while it loads, when it failed, or when the API says there's nothing to compare.
  if (data === null || !data.show) return null

  const na = t('vehicle.notAvailable')
  // Null is no figure. A zero is a real one, so no falsy checks.
  const figure = (value: string | null, format: (n: number) => string): string => {
    const n = num(value)
    return n === null ? na : format(n)
  }
  const meanOf = (band: FuelBlendBand): string | null => {
    const mean = num(band.mean_ethanol_pct)
    return mean === null ? null : t('vehicle.fuelBlend.meanBlend', { pct: formatAtPrecision(mean, 1) })
  }
  const rows = data.bands.filter((band) => band.period_count > 0)
  // Just the counts that aren't zero, each with its own plural.
  const untagged = [
    data.untagged_no_reading > 0 ? t('vehicle.fuelBlend.untaggedNoReading', { count: data.untagged_no_reading }) : null,
    data.untagged_mixed > 0 ? t('vehicle.fuelBlend.untaggedMixed', { count: data.untagged_mixed }) : null,
    data.excluded > 0 ? t('vehicle.fuelBlend.untaggedExcluded', { count: data.excluded }) : null,
  ].filter((piece): piece is string => piece !== null)
  const cell = 'py-2 px-4 text-right text-garage-text'
  const head = 'py-2 px-4 text-right font-medium'

  return (
    <div className="bg-garage-surface border border-garage-border rounded-lg p-6 mb-8">
      <div className="flex items-center gap-2 mb-4">
        <Fuel className="w-5 h-5 text-garage-text-muted" />
        <h2 className="text-xl font-bold text-garage-text">{t('vehicle.fuelBlend.title')}</h2>
      </div>

      {rows.length === 0 ? (
        <p className="text-garage-text-muted text-sm">{t('vehicle.fuelBlend.empty')}</p>
      ) : (
        <>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-garage-text-muted border-b border-garage-border">
                  <th scope="col" className="py-2 pr-4 text-left font-medium">{t('vehicle.fuelBlend.colBand')}</th>
                  <th scope="col" className={head}>{t('vehicle.fuelBlend.colTanks')}</th>
                  <th scope="col" className={head}>{t('vehicle.fuelBlend.colDistance')}</th>
                  <th scope="col" className={head}>{t('vehicle.fuelBlend.colVolume')}</th>
                  <th scope="col" className={head}>{t('vehicle.fuelBlend.colConsumption')}</th>
                  {/* Marked as an estimate, with the why in the note under the table. */}
                  <th scope="col" className={head} aria-describedby={hintId}>
                    {t('vehicle.fuelBlend.colEnergyAdjusted')}
                  </th>
                  <th scope="col" className={head}>
                    {t('vehicle.fuelBlend.colCostPerDistance', { unit: singleDistanceUnitLabel(accountUnits) })}
                  </th>
                </tr>
              </thead>
              <tbody>
                {rows.map((band) => {
                  const mean = meanOf(band)
                  return (
                    <tr key={band.min_pct} className="border-b border-garage-border last:border-0">
                      <th scope="row" className="py-2 pr-4 text-left font-normal text-garage-text">
                        {t('vehicle.fuelBlend.band', { min: band.min_pct, max: band.max_pct })}
                        {/* The space keeps "E51 to E100 mean E74.3" apart for a screen reader. */}
                        {mean !== null && (
                          <>
                            {' '}
                            <span className="block text-xs text-garage-text-muted">{mean}</span>
                          </>
                        )}
                      </th>
                      <td className={cell}>{formatNumber(band.period_count)}</td>
                      <td className={cell}>{figure(band.distance_km, (n) => u.distance.formatPrimary(n))}</td>
                      <td className={cell}>{figure(band.liters, (n) => u.volume.formatPrimary(n))}</td>
                      <td className={`${cell} font-medium`}>{figure(band.l_per_100km, (n) => u.consumption.format(n))}</td>
                      <td className={cell}>{figure(band.energy_adjusted_l_per_100km, (n) => u.consumption.format(n))}</td>
                      <td className={cell}>
                        {figure(band.cost_per_km, (n) => formatCostPerSingleDistanceUnit(accountUnits, n, currencyCode, locale))}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
          <p id={hintId} className="mt-2 text-xs text-garage-text-muted">
            {t('vehicle.fuelBlend.energyAdjustedHint')}
          </p>
        </>
      )}

      {/* Joined the way the app's language writes a list ("a, b, and c"), not the browser's. */}
      {untagged.length > 0 && (
        <p className="mt-2 text-sm text-garage-text-muted">
          {new Intl.ListFormat(getActiveLocale(), { type: 'conjunction' }).format(untagged)}
        </p>
      )}
    </div>
  )
}
