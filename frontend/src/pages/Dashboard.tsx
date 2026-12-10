import { useState, useEffect, useMemo, useCallback, useRef } from 'react'
import { useLocation } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { useQueryClient } from '@tanstack/react-query'
import { Plus, Car as CarIcon, RefreshCw, ChevronDown, AlertCircle, Users, Archive, CheckSquare } from 'lucide-react'
import VehicleStatisticsCard from '../components/VehicleStatisticsCard'
import { VehicleUnitScope } from '../contexts/VehicleUnitScope'
import ExternalVehicleCard from '../components/ExternalVehicleCard'
import ExternalVehicleModal from '../components/modals/ExternalVehicleModal'
import BulkArchiveModal from '../components/modals/BulkArchiveModal'
import VehicleWizard from '../components/VehicleWizard'
import FleetHealthStrip from '../components/FleetHealthStrip'
import { PageHeader, Dropdown, Button, EmptyState, Card } from '../components/ui'
import type { DropdownItem } from '../components/ui'
import type { DashboardResponse, VehicleStatistics } from '../types/dashboard'
import type { ExternalVehicle } from '../types/externalVehicle'
import { listExternalVehicles } from '../services/externalVehicleService'
import api from '../services/api'
import { isSettingOn } from '../utils/settingSwitch'
import type { PublicSetting } from '../utils/publicUnitDefaults'
import { publicSettingsQuery } from '../hooks/queries/usePublicSettings'
import { useDashboardSortOrder } from '../hooks/useDashboardSort'
import { useStatusAnnouncement } from '../hooks/useStatusAnnouncement'
import { DASHBOARD_SORT_OPTIONS, type DashboardSort } from '../constants/dashboardSort'

// One class for all three card grids. min() lets a card shrink below 340 on a
// phone narrower than 372, or the page scrolls sideways.
const CARD_GRID = 'grid grid-cols-[repeat(auto-fill,minmax(min(340px,100%),1fr))] gap-[22px]'

function sortVehicles(vehicles: VehicleStatistics[], sortBy: DashboardSort): VehicleStatistics[] {
  return [...vehicles].sort((a, b) => {
    switch (sortBy) {
      case 'name':
        return `${a.year} ${a.make} ${a.model}`.localeCompare(`${b.year} ${b.make} ${b.model}`)
      case 'year-new':
        return (b.year ?? 0) - (a.year ?? 0)
      case 'year-old':
        return (a.year ?? 0) - (b.year ?? 0)
      case 'maintenance':
        if (b.overdue_maintenance_count !== a.overdue_maintenance_count) {
          return b.overdue_maintenance_count - a.overdue_maintenance_count
        }
        return b.upcoming_maintenance_count - a.upcoming_maintenance_count
      default:
        return 0
    }
  })
}

function settingEnabled(settings: PublicSetting[], key: string): boolean {
  const row = settings.find((s) => s.key === key)
  return isSettingOn(row?.value)
}

export default function Dashboard() {
  const { t } = useTranslation('vehicles')
  const location = useLocation()
  const [dashboard, setDashboard] = useState<DashboardResponse | null>(null)
  const [externalVehicles, setExternalVehicles] = useState<ExternalVehicle[]>([])
  const [familyFriendsEnabled, setFamilyFriendsEnabled] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [showWizard, setShowWizard] = useState(false)
  const { sortBy, choose: chooseSort } = useDashboardSortOrder()
  const [showExternalModal, setShowExternalModal] = useState(false)
  const [editingExternal, setEditingExternal] = useState<ExternalVehicle | null>(null)
  const [selectMode, setSelectMode] = useState(false)
  const [selectedVins, setSelectedVins] = useState<Set<string>>(new Set())
  const [showBulkArchive, setShowBulkArchive] = useState(false)

  const queryClient = useQueryClient()

  const tRef = useRef(t)
  useEffect(() => {
    tRef.current = t
  }, [t])

  const loadDashboard = useCallback(async () => {
    setError(null)
    try {
      // The shared public settings: cached, so a revisit doesn't ask again,
      // and a Settings save refreshes it.
      const [dashRes, settings] = await Promise.all([
        api.get('/dashboard'),
        queryClient.fetchQuery(publicSettingsQuery).catch((): PublicSetting[] => []),
      ])
      const ffEnabled = settingEnabled(settings, 'family_friends_enabled')
      setFamilyFriendsEnabled(ffEnabled)

      let extVehicles: ExternalVehicle[] = []
      if (ffEnabled) {
        const extRes = await listExternalVehicles().catch(() => ({
          vehicles: [] as ExternalVehicle[],
          total: 0,
        }))
        extVehicles = extRes.vehicles
      }

      setDashboard(dashRes.data)
      setExternalVehicles(extVehicles)
    } catch {
      setError(tRef.current('dashboard.loadError'))
    } finally {
      setLoading(false)
    }
  }, [queryClient])

  useEffect(() => {
    loadDashboard()
  }, [location.key, loadDashboard])

  // The spinner is up from the first render, so it says so through the app's
  // status region; one that mounts with its text often isn't read out.
  useStatusAnnouncement(loading ? t('dashboard.loading') : null)

  const handleVehicleCreated = () => {
    loadDashboard()
  }

  const vehicles = dashboard?.vehicles
  const ownedVehicles = useMemo(() => {
    if (!vehicles) return []
    return sortVehicles(
      vehicles.filter((v) => !v.is_shared_with_me),
      sortBy,
    )
  }, [vehicles, sortBy])

  const sharedVehicles = useMemo(() => {
    if (!vehicles) return []
    return sortVehicles(
      vehicles.filter((v) => v.is_shared_with_me),
      sortBy,
    )
  }, [vehicles, sortBy])

  const referenceVehicles = useMemo(
    () => (familyFriendsEnabled ? externalVehicles : []),
    [externalVehicles, familyFriendsEnabled],
  )

  const showFamilyEmpty =
    familyFriendsEnabled &&
    referenceVehicles.length === 0 &&
    (ownedVehicles.length > 0 || sharedVehicles.length > 0)
  const showFamilySection = familyFriendsEnabled && (referenceVehicles.length > 0 || showFamilyEmpty)
  const showSharedSection = sharedVehicles.length > 0

  const ownedCount = ownedVehicles.length
  const hasAnyContent =
    ownedCount > 0 || sharedVehicles.length > 0 || referenceVehicles.length > 0

  const sortItems: DropdownItem[] = DASHBOARD_SORT_OPTIONS.map((option) => ({
    id: option.value,
    label: t(option.labelKey),
    checked: sortBy === option.value,
    onSelect: () => chooseSort(option.value),
  }))
  const sortLabel = sortItems.find((i) => i.checked)?.label ?? ''

  const openExternalModal = (vehicle?: ExternalVehicle) => {
    setEditingExternal(vehicle ?? null)
    setShowExternalModal(true)
  }

  const closeExternalModal = () => {
    setShowExternalModal(false)
    setEditingExternal(null)
  }

  const showSort = ownedCount > 0 || sharedVehicles.length > 0

  const toggleSelectMode = () => {
    setSelectMode((prev) => {
      if (prev) setSelectedVins(new Set())
      return !prev
    })
  }

  const toggleVin = (vin: string) => {
    setSelectedVins((prev) => {
      const next = new Set(prev)
      if (next.has(vin)) next.delete(vin)
      else next.add(vin)
      return next
    })
  }

  return (
    <>
      <div className="container mx-auto px-4 py-8">
        <PageHeader
          title={t('dashboard.title')}
          actions={
            <>
              {showSort && (
                <Dropdown
                  label={t('dashboard.sortVehicles')}
                  align="right"
                  items={sortItems}
                  trigger={
                    <>
                      {t('dashboard.sortTrigger', { label: sortLabel })}
                      <ChevronDown aria-hidden="true" className="h-4 w-4" />
                    </>
                  }
                />
              )}
              {ownedCount > 1 && (
                <Button
                  variant="secondary"
                  icon={selectMode ? CheckSquare : Archive}
                  onClick={toggleSelectMode}
                >
                  {selectMode ? t('dashboard.cancelSelect') : t('dashboard.selectVehicles')}
                </Button>
              )}
              {selectMode && selectedVins.size > 0 && (
                <Button variant="primary" icon={Archive} onClick={() => setShowBulkArchive(true)}>
                  {t('dashboard.bulkArchive')} ({selectedVins.size})
                </Button>
              )}
              <Button variant="primary" icon={Plus} onClick={() => setShowWizard(true)}>
                {t('dashboard.addVehicle')}
              </Button>
            </>
          }
        />

        {loading ? (
          <div className="flex items-center justify-center py-16">
            <div className="h-8 w-8 animate-spin rounded-full border-4 border-[color:var(--accent-solid)] border-t-transparent" />
            <span className="sr-only">{t('dashboard.loading')}</span>
          </div>
        ) : error ? (
          <Card padding="none">
            <EmptyState
              icon={AlertCircle}
              title={error}
              action={
                <Button variant="secondary" icon={RefreshCw} onClick={loadDashboard}>
                  {t('common:retry')}
                </Button>
              }
            />
          </Card>
        ) : dashboard && hasAnyContent ? (
          <div className="space-y-10">
            {dashboard.fleet_health &&
            ownedVehicles.length + sharedVehicles.length > 0 ? (
              <FleetHealthStrip fleet={dashboard.fleet_health} />
            ) : null}

            <section>
              <h2 className="mb-4 text-lg font-semibold tracking-[-0.01em] text-text">
                {t('dashboard.myVehiclesSection', { count: ownedVehicles.length })}
              </h2>
              {ownedVehicles.length > 0 ? (
                <div className={CARD_GRID}>
                  {ownedVehicles.map((vehicleStats) => (
                    // Each card reads its own vehicle's odometer unit (#172).
                    <VehicleUnitScope key={vehicleStats.vin} distanceUnit={vehicleStats.distance_unit}>
                      <VehicleStatisticsCard
                        stats={vehicleStats}
                        selectMode={selectMode}
                        selected={selectedVins.has(vehicleStats.vin)}
                        onToggleSelect={toggleVin}
                      />
                    </VehicleUnitScope>
                  ))}
                </div>
              ) : (
                <Card padding="none">
                  <EmptyState
                    icon={CarIcon}
                    title={t('dashboard.noOwnedVehicles')}
                    description={t('dashboard.noOwnedVehiclesDesc')}
                    action={
                      <Button variant="primary" icon={Plus} onClick={() => setShowWizard(true)}>
                        {t('dashboard.addVehicle')}
                      </Button>
                    }
                  />
                </Card>
              )}
            </section>

            {showSharedSection ? (
              <section>
                <h2 className="mb-4 text-lg font-semibold tracking-[-0.01em] text-text">
                  {t('dashboard.sharedWithMeSection', { count: sharedVehicles.length })}
                </h2>
                <div className={CARD_GRID}>
                  {sharedVehicles.map((vehicleStats) => (
                    <VehicleUnitScope key={vehicleStats.vin} distanceUnit={vehicleStats.distance_unit}>
                      <VehicleStatisticsCard stats={vehicleStats} />
                    </VehicleUnitScope>
                  ))}
                </div>
              </section>
            ) : null}

            {showFamilySection ? (
              <section>
                <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <h2 className="text-lg font-semibold tracking-[-0.01em] text-text">
                      {t('dashboard.familyFriendsSection', {
                        count: referenceVehicles.length,
                      })}
                    </h2>
                    <p className="mt-1 text-sm text-text-mute">{t('dashboard.familyFriendsSubtitle')}</p>
                  </div>
                  <Button variant="secondary" icon={Plus} onClick={() => openExternalModal()}>
                    {t('dashboard.addReferenceVehicle')}
                  </Button>
                </div>

                {showFamilyEmpty ? (
                  <Card padding="none">
                    <EmptyState
                      icon={Users}
                      title={t('dashboard.familyEmptyTitle')}
                      description={t('dashboard.familyEmptyDesc')}
                      action={
                        <Button variant="secondary" icon={Plus} onClick={() => openExternalModal()}>
                          {t('dashboard.addReferenceVehicle')}
                        </Button>
                      }
                    />
                  </Card>
                ) : (
                  <div className={CARD_GRID}>
                    {referenceVehicles.map((vehicle) => (
                      <ExternalVehicleCard
                        key={`ref-${vehicle.id}`}
                        vehicle={vehicle}
                        onClick={() => openExternalModal(vehicle)}
                      />
                    ))}
                  </div>
                )}
              </section>
            ) : null}
          </div>
        ) : (
          <Card padding="none">
            <EmptyState
              icon={CarIcon}
              title={t('dashboard.noVehiclesYet')}
              description={t('dashboard.getStarted')}
              action={
                <Button variant="primary" icon={Plus} onClick={() => setShowWizard(true)}>
                  {t('dashboard.addFirstVehicle')}
                </Button>
              }
            />
          </Card>
        )}
      </div>

      {showWizard && (
        <VehicleWizard
          onClose={() => setShowWizard(false)}
          onSuccess={handleVehicleCreated}
        />
      )}

      {showExternalModal && (
        <ExternalVehicleModal
          isOpen
          onClose={closeExternalModal}
          vehicle={editingExternal}
          onSaved={loadDashboard}
        />
      )}

      <BulkArchiveModal
        isOpen={showBulkArchive}
        vins={Array.from(selectedVins)}
        onClose={() => setShowBulkArchive(false)}
        onConfirm={() => {
          setSelectMode(false)
          setSelectedVins(new Set())
          void loadDashboard()
        }}
      />
    </>
  )
}
