import { useCallback, useEffect, useId, useState } from 'react'
import type { ReactElement } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import { Check, Pencil, SlidersHorizontal, Trash2 } from 'lucide-react'

import { Button, IconButton, Input, Select, useConfirm } from '@/components/ui'
import { useCanManageInstance } from '@/hooks/useCanManageInstance'
import { useLatestRequest } from '@/hooks/useLatestRequest'
import { livelinkService } from '@/services/livelinkService'
import type { DeviceReadingsResponse, LiveLinkDevice, LiveLinkDeviceUpdate } from '@/types/livelink'
import type { PresetInfo } from '@/types/livelinkTopicMap'
import type { Vehicle } from '@/types/vehicle'
import { getActionErrorMessage, parseApiError } from '@/utils/httpErrorHandler'
import { offeredContents, tankContentsOptions } from '../tankContents'
import DeviceReadingsList from './DeviceReadingsList'
import SensorAlerts from './SensorAlerts'
import TopicMapEditor from './TopicMapEditor'

/**
 * One sensor made from a preset: a compact block under the preset's drawer,
 * the way each WiCAN dongle is one row under WiCAN's.
 *
 * The header holds what belongs to the sensor itself (its name, whether it is
 * reporting, which vehicle it feeds); the body is what its tank holds, then
 * its readings, two to a row, then its alert lines. Topic mappings and delete
 * are one click away but not in the way.
 */

interface Props {
  device: LiveLinkDevice
  /** The preset it was made from, which says what its tank may hold. */
  preset: PresetInfo
  vehicles: Vehicle[]
  /** A save hands up the device the PUT answered with, which the drawer swaps
   *  in; a delete hands nothing, and the drawer reloads its list. Either way
   *  the card behind it refetches its strip. */
  onChanged: (updated?: LiveLinkDevice) => void
}

type Change = Pick<LiveLinkDeviceUpdate, 'vin' | 'label' | 'tank_contents'>

export default function SensorBlock({ device, preset, vehicles, onChanged }: Props): ReactElement {
  const { t } = useTranslation('settings')
  const confirm = useConfirm()
  // Contents is admin-only on the server (it can reset the level's lines), so
  // nobody else is offered it, and their edits never carry it.
  const canChangeContents = useCanManageInstance()
  const idBase = useId()
  const [readings, setReadings] = useState<DeviceReadingsResponse | null>(null)
  const [readingsFailed, setReadingsFailed] = useState(false)
  const [renaming, setRenaming] = useState(false)
  const [label, setLabel] = useState(device.label ?? '')
  const [showMappings, setShowMappings] = useState(false)
  const [busy, setBusy] = useState(false)
  // A save reloads the readings while the mount's load may still be out. The
  // older answer has the old lines, so only the newest one lands.
  const latestReadings = useLatestRequest()

  const loadReadings = useCallback(async (): Promise<void> => {
    setReadingsFailed(false)
    const request = livelinkService.getDeviceReadings(device.device_id)
    const isLatest = latestReadings.begin(request)
    try {
      const loaded = await request
      if (isLatest()) setReadings(loaded)
    } catch {
      if (isLatest()) setReadingsFailed(true)
    }
  }, [device.device_id, latestReadings])

  useEffect(() => {
    void loadReadings()
  }, [loadReadings])

  const update = async (change: Change): Promise<void> => {
    setBusy(true)
    try {
      const updated = await livelinkService.updateDevice(device.device_id, change)
      setRenaming(false)
      onChanged(updated)
      // A rename renames the readings too (server side), a link change
      // changes which rows count as this sensor's, and a contents change
      // between a supply and a holding tank resets the level's lines.
      await loadReadings()
    } catch (error) {
      toast.error(getActionErrorMessage(error, t('integrations.saveSettingsAction')))
      // A 409: someone changed this sensor since it loaded (its contents, say).
      // The drawer reloads it and the readings follow, so the screen shows the server's.
      if (parseApiError(error).status === 409) {
        onChanged()
        await loadReadings()
      }
    } finally {
      setBusy(false)
    }
  }

  const remove = async (): Promise<void> => {
    // ||, not ??: a name cleared before blanks were stored as null is still ''.
    if (!(await confirm({ message: t('integrations.confirmDeleteSensor', { name: device.label || device.device_id }), confirmLabel: t('common:delete') }))) return
    setBusy(true)
    try {
      await livelinkService.deleteDevice(device.device_id)
      onChanged()
    } catch (error) {
      toast.error(getActionErrorMessage(error, t('integrations.deleteSourceAction')))
      setBusy(false)
    }
  }

  // Short: the line under the header says what not being linked costs. Until
  // the readings arrive nothing is known, and a failed load isn't a quiet
  // sensor, so neither may read "no recent readings".
  const [status, tone] = !device.vin
    ? [t('integrations.sourceVehicleUnset'), 'text-warning']
    : readingsFailed
      ? [t('integrations.sensorStatusFailed'), 'text-warning']
      : !readings
        ? [t('integrations.sensorStatusLoading'), 'text-text-mute']
        : readings.online
          ? [t('integrations.statusReceiving'), 'text-success']
          : [t('integrations.sensorNoData'), 'text-warning']
  const name = device.label || device.device_id
  const offered = preset.contents ?? []

  return (
    <section
      aria-labelledby={`${idBase}-name`}
      className="rounded-control border border-border p-3 space-y-2"
    >
      <header className="flex flex-wrap items-center gap-x-3 gap-y-2">
        {renaming ? (
          <div className="flex items-center gap-1">
            <Input
              aria-label={t('integrations.sensorName')}
              size="sm"
              value={label}
              maxLength={60}
              onChange={(e) => setLabel(e.target.value)}
            />
            {/* Every reading is named after the sensor, so a blank name
                would leave them all nameless. */}
            <IconButton
              icon={Check}
              label={t('forms:modal.livelink.save')}
              variant="ghost"
              size="sm"
              disabled={busy || label.trim() === ''}
              onClick={() => void update({ label: label.trim() })}
            />
          </div>
        ) : (
          <h4 id={`${idBase}-name`} className="flex items-center gap-1 text-sm font-semibold text-text">
            {name}
            <IconButton
              icon={Pencil}
              label={t('integrations.renameSensor', { name })}
              variant="ghost"
              size="sm"
              onClick={() => setRenaming(true)}
            />
          </h4>
        )}
        <span className={`text-xs ${tone}`}>{status}</span>
        <div className="ml-auto flex items-center gap-1">
          <Select
            aria-label={t('integrations.sourceVehicleFor', { name })}
            size="sm"
            value={device.vin ?? ''}
            disabled={busy}
            onChange={(e) => void update({ vin: e.target.value })}
            placeholder={t('integrations.sourceVehicleUnset')}
            options={vehicles.map((v) => ({
              value: v.vin,
              label: v.nickname || `${v.year} ${v.make} ${v.model}`,
            }))}
          />
          <IconButton
            icon={SlidersHorizontal}
            label={t('integrations.advancedMappingsFor', { name })}
            title={t('integrations.advancedMappings')}
            aria-expanded={showMappings}
            variant="ghost"
            size="sm"
            onClick={() => setShowMappings((shown) => !shown)}
          />
          <IconButton
            icon={Trash2}
            label={t('integrations.deleteSensor', { name })}
            variant="danger"
            size="sm"
            onClick={() => void remove()}
          />
        </div>
      </header>

      {!device.vin ? <p className="text-xs text-warning">{t('integrations.deviceNotLinked')}</p> : null}

      {canChangeContents && offered.length > 0 ? (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <label htmlFor={`${idBase}-contents`} className="text-xs text-text-mute">
            {t('integrations.tankContents')}
          </label>
          <Select
            id={`${idBase}-contents`}
            aria-label={t('integrations.tankContentsFor', { name })}
            aria-describedby={`${idBase}-contents-hint`}
            size="sm"
            value={device.tank_contents ?? ''}
            disabled={busy}
            onChange={(e) => {
              const picked = offeredContents(offered, e.target.value)
              if (picked) void update({ tank_contents: picked })
            }}
            options={tankContentsOptions(offered, t)}
          />
          <p id={`${idBase}-contents-hint`} className="text-xs text-text-mute">
            {t('integrations.tankContentsHint')}
          </p>
        </div>
      ) : null}

      {readingsFailed ? (
        <div className="flex items-center gap-2">
          <p className="text-xs text-text-mute">{t('integrations.readingsLoadError')}</p>
          <Button size="sm" variant="secondary" onClick={() => void loadReadings()}>
            {t('common:retry')}
          </Button>
        </div>
      ) : readings ? (
        <>
          <DeviceReadingsList
            compact
            sensorLabel={device.label ?? undefined}
            readings={readings.readings}
            onChanged={() => void loadReadings()}
          />
          <SensorAlerts
            readings={readings.readings}
            sensorLabel={device.label ?? undefined}
            onSaved={() => void loadReadings()}
            onStale={() => void loadReadings()}
          />
        </>
      ) : null}

      {showMappings ? (
        <div className="border-t border-border pt-2">
          <TopicMapEditor deviceId={device.device_id} onMappingsChanged={() => void loadReadings()} />
        </div>
      ) : null}
    </section>
  )
}
