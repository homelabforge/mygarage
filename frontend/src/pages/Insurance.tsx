import { useEffect, useRef, useState } from 'react'
import { useLocation, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Download, History } from 'lucide-react'
import PolicyBoard from '@/components/insurance/PolicyBoard'
import { Button, PageContainer } from '@/components/ui'
import { useInsurancePolicies } from '@/hooks/queries/useInsuranceRecords'
import { useDownloadExport } from '@/hooks/useDownloadExport'

/** One visit to a ?policy= link: when it began, and whether its look is over. */
type LinkCheck = { key: string; startedAt: number; done: boolean }

/** The household's insurance in one place: each policy once, with every vehicle
 *  it covers listed beneath it. */
export default function Insurance() {
  const { t } = useTranslation('vehicles')
  const location = useLocation()
  const [searchParams] = useSearchParams()
  // A calendar renewal or a search hit links here with ?policy=.
  const linkedPolicy = Number(searchParams.get('policy')) || null
  // Your own toggle, and history a link turned on by itself. Kept apart: each
  // new link decides its own, so a link to a current policy doesn't inherit it.
  const [historyToggled, setHistoryToggled] = useState(false)
  const [historyForLink, setHistoryForLink] = useState(false)
  const showHistory = historyToggled || historyForLink
  const listStatus = showHistory ? 'all' : 'current'
  const { data: policies = [], isLoading, isFetching, error, dataUpdatedAt, refetch } =
    useInsurancePolicies(listStatus)
  // Set while a link missing from the current list is looked up in all of them.
  // Otherwise it's the same list as above, so it costs nothing.
  const [probing, setProbing] = useState(false)
  const probe = useInsurancePolicies(probing ? 'all' : listStatus)

  // Each visit to a link gets one look, at lists fetched since the visit began:
  // a cached one may hold a policy that has expired or predate a new one. A
  // policy missing from the current list turns history on only if the full
  // list has it and it isn't current. After that the toggle is yours.
  const linkCheck = useRef<LinkCheck | null>(null)
  // The visit whose look is over. The board lands on the card only then, not
  // on a cached card a fresh list is about to take away.
  const [settledKey, setSettledKey] = useState<string | null>(null)
  useEffect(() => {
    if (linkedPolicy == null) {
      // Back to this entry later is a new visit, not one already looked at.
      linkCheck.current = null
      if (probing) setProbing(false)
      return
    }
    if (linkCheck.current?.key !== location.key) {
      linkCheck.current = { key: location.key, startedAt: Date.now(), done: false }
      if (probing || historyForLink) {
        setProbing(false)
        setHistoryForLink(false)
        return
      }
    }
    const check = linkCheck.current
    if (check.done) return
    if (!probing) {
      if (isLoading || isFetching || error) return
      if (dataUpdatedAt < check.startedAt) {
        void refetch()
      } else if (policies.some((policy) => policy.id === linkedPolicy) || showHistory) {
        // On the page already, or not even among every policy you can read.
        check.done = true
        setSettledKey(check.key)
      } else {
        setProbing(true)
      }
      return
    }
    if (probe.isLoading || probe.isFetching) return
    if (probe.error) {
      // Can't tell: history on shows the error and a way to retry.
      setHistoryForLink(true)
    } else if (probe.dataUpdatedAt < check.startedAt) {
      void probe.refetch()
      return
    } else {
      const found = probe.data?.find((policy) => policy.id === linkedPolicy)
      if (found && found.status === 'expired') setHistoryForLink(true)
    }
    check.done = true
    setSettledKey(check.key)
    setProbing(false)
  }, [
    linkedPolicy,
    location.key,
    isLoading,
    isFetching,
    error,
    policies,
    dataUpdatedAt,
    refetch,
    showHistory,
    probing,
    probe,
    historyForLink,
  ])

  const toggleHistory = (): void => {
    if (showHistory) {
      setHistoryToggled(false)
      setHistoryForLink(false)
    } else {
      setHistoryToggled(true)
    }
  }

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
        linkKey={settledKey === location.key ? location.key : undefined}
        toolbar={
          <>
            <Button variant="ghost" icon={History} aria-pressed={showHistory} onClick={toggleHistory}>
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
