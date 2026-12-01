import { useEffect, useRef, useState } from 'react'
import { useLocation, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Download, History } from 'lucide-react'
import PolicyBoard from '@/components/insurance/PolicyBoard'
import { Button, PageContainer } from '@/components/ui'
import { useInsurancePolicies } from '@/hooks/queries/useInsuranceRecords'
import { useDownloadExport } from '@/hooks/useDownloadExport'

/** One visit to a ?policy= link: when it began, and how far its look got. */
type LinkCheck = { key: string; startedAt: number; forced: boolean; done: boolean }

/** The household's insurance in one place: each policy once, with every vehicle
 *  it covers listed beneath it. */
export default function Insurance() {
  const { t } = useTranslation('vehicles')
  const location = useLocation()
  const [searchParams] = useSearchParams()
  // A calendar renewal or a search hit links here with ?policy=.
  const linkedPolicy = Number(searchParams.get('policy')) || null
  const [showHistory, setShowHistory] = useState(false)
  const { data: policies = [], isLoading, isFetching, error, dataUpdatedAt, refetch } = useInsurancePolicies(
    showHistory ? 'all' : 'current'
  )

  // Each visit to a link gets one look. A list cached before the visit may
  // predate the policy (made or renewed elsewhere), so it's asked again first.
  // If it's not current, history comes on, once. After that the toggle is yours.
  const linkCheck = useRef<LinkCheck | null>(null)
  useEffect(() => {
    if (linkedPolicy == null) {
      // Back to this entry later is a new visit, not one already looked at.
      linkCheck.current = null
      return
    }
    if (linkCheck.current?.key !== location.key) {
      linkCheck.current = { key: location.key, startedAt: Date.now(), forced: false, done: false }
    }
    const check = linkCheck.current
    if (check.done || isLoading || isFetching || error) return
    if (policies.some((policy) => policy.id === linkedPolicy)) {
      check.done = true
    } else if (dataUpdatedAt < check.startedAt) {
      void refetch()
    } else if (!showHistory && !check.forced) {
      check.forced = true
      setShowHistory(true)
    } else {
      // Not even in history, or history already said no: nothing to land on.
      check.done = true
    }
  }, [linkedPolicy, location.key, isLoading, isFetching, error, policies, dataUpdatedAt, refetch, showHistory])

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
