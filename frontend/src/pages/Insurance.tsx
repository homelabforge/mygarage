import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Download, History } from 'lucide-react'
import PolicyBoard from '@/components/insurance/PolicyBoard'
import { Button, PageContainer } from '@/components/ui'
import { useInsurancePolicies } from '@/hooks/queries/useInsuranceRecords'
import { useDownloadExport } from '@/hooks/useDownloadExport'

/** The household's insurance in one place: each policy once, with every vehicle
 *  it covers listed beneath it. */
export default function Insurance() {
  const { t } = useTranslation('vehicles')
  const [searchParams] = useSearchParams()
  // A calendar renewal links here with ?policy=; an expired one must be visible.
  const linkedPolicy = Number(searchParams.get('policy')) || null
  const [showHistory, setShowHistory] = useState(linkedPolicy != null)
  const { data: policies = [], isLoading, error } = useInsurancePolicies(
    showHistory ? 'all' : 'current'
  )
  // Every policy you can read, past ones too, whatever the history toggle shows.
  const { exporting, run: handleExportCSV } = useDownloadExport(
    '/export/insurance/csv',
    'mygarage_insurance.csv',
    t('insurancePolicies.exportAction'),
  )

  return (
    <PageContainer>
      <PolicyBoard
        policies={policies}
        isLoading={isLoading}
        error={error}
        toolbar={
          <>
            <Button
              variant="ghost"
              icon={History}
              aria-pressed={showHistory}
              onClick={() => setShowHistory((current) => !current)}
            >
              {showHistory ? t('insurancePolicies.hideHistory') : t('insurancePolicies.showHistory')}
            </Button>
            <Button
              variant="secondary"
              icon={Download}
              onClick={() => void handleExportCSV()}
              loading={exporting}
              title={t('insurancePolicies.exportToCSV')}
            >
              {exporting ? t('insurancePolicies.exporting') : t('insurancePolicies.exportCSV')}
            </Button>
          </>
        }
      />
    </PageContainer>
  )
}
