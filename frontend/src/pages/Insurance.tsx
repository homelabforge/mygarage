import { useEffect, useRef, useState } from 'react'
import { useLocation, useSearchParams } from 'react-router-dom'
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
  const location = useLocation()
  const [searchParams] = useSearchParams()
  // A calendar renewal or a search hit links here with ?policy=.
  const linkedPolicy = Number(searchParams.get('policy')) || null
  const [showHistory, setShowHistory] = useState(false)
  const { data: policies = [], isLoading, error } = useInsurancePolicies(
    showHistory ? 'all' : 'current'
  )

  // Each visit to a link gets one look: if the shown list doesn't have the
  // policy (an expired term), history comes on. After that the toggle is yours.
  const checkedLink = useRef<string | null>(null)
  useEffect(() => {
    if (linkedPolicy == null || isLoading || error || checkedLink.current === location.key) return
    if (showHistory || policies.some((policy) => policy.id === linkedPolicy)) {
      checkedLink.current = location.key
      return
    }
    setShowHistory(true)
  }, [linkedPolicy, location.key, isLoading, error, policies, showHistory])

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
        linkedPolicyId={linkedPolicy}
        linkKey={location.key}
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
