import type { CSSProperties, ReactElement } from 'react'
import { useTranslation } from 'react-i18next'
import { Wrench } from 'lucide-react'
import { categoryColor } from './charts/chartTheme'
import { formatCurrencyZero } from '../utils/formatUtils'
import { useCurrencyPreference } from '../hooks/useCurrencyPreference'
import type { ServiceCategoryCost } from '../types/analytics'

/**
 * One vehicle's service spending split by category, in the order the API sends.
 * Amounts keep their sign; each bar is sized against the biggest amount either way.
 */
export default function ServiceCategoryBreakdown({ rows }: { rows: ServiceCategoryCost[] | undefined }): ReactElement | null {
  const { t } = useTranslation('analytics')
  const { currencyCode, locale } = useCurrencyPreference()

  // An offline copy saved before this field existed has no rows, so the card just stays hidden.
  if (!rows || rows.length === 0) return null

  // The API drops zero categories, so this is never 0 here.
  const maxAbs = rows.reduce((max, row) => Math.max(max, Math.abs(parseFloat(row.amount))), 0)

  return (
    <div className="bg-garage-surface border border-garage-border rounded-lg p-6 mb-8">
      <div className="flex items-center gap-2 mb-4">
        <Wrench className="w-5 h-5 text-garage-text-muted" />
        <h2 className="text-xl font-bold text-garage-text">{t('vehicle.serviceCostByCategory')}</h2>
      </div>
      {/* role="list" because Safari drops list semantics once list-style is none. */}
      <ul role="list" className="list-none m-0 p-0 space-y-3">
        {rows.map((row) => {
          const value = parseFloat(row.amount)
          const color = categoryColor(row.category)
          return (
            <li key={row.category} data-testid="service-category-row" data-category={row.category}>
              <div className="flex items-center justify-between text-sm mb-1">
                <span className="flex items-center gap-2 text-garage-text">
                  <span className="w-2.5 h-2.5 rounded-full shrink-0" style={{ backgroundColor: color }} />
                  {row.category}
                </span>
                <span className="text-garage-text font-medium tabular-nums shrink-0">
                  {formatCurrencyZero(row.amount, { currencyCode, locale })}
                </span>
              </div>
              <div className="h-1.5 rounded-full bg-garage-border/40 overflow-hidden">
                {/* chart-bar-fill shades the colour in light mode so the thin bar clears 3:1.
                    2% floor like the garage page, so a tiny amount still shows a sliver. */}
                <div
                  data-testid="service-category-bar"
                  className="h-full rounded-full chart-bar-fill"
                  style={{ width: `${Math.max((Math.abs(value) / maxAbs) * 100, 2)}%`, ...({ '--bar-colour': color } as CSSProperties) }}
                />
              </div>
            </li>
          )
        })}
      </ul>
    </div>
  )
}
