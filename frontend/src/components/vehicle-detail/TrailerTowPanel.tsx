import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router-dom'
import { Save } from 'lucide-react'
import { toast } from 'sonner'
import { useQueryClient } from '@tanstack/react-query'
import { Card, CardHeader, Button, Drawer, Field, Select, NumberInput, Mono } from '../ui'
import EditableCard from './EditableCard'
import vehicleService from '../../services/vehicleService'
import { invalidateBrakeViews } from '../../hooks/queries/useBrakes'
import { NON_MOTORIZED_TYPES } from '../../schemas/vehicle'
import type { TrailerDetails, Vehicle } from '../../types/vehicle'
import { parseDecimalInput } from '../../utils/decimalInput'
import { getActiveDecimalMark } from '@/constants/i18n'
import { identifierValue, vinForDisplay } from '../../utils/vehicleIdentifier'
import { useMarkCarry } from '@/hooks/useMarkCarry'

interface TrailerTowPanelProps {
  vehicle: Vehicle
  /** Gets the vehicle fetched again after a save, since axles and Brake Type
   *  set its wheel layout and whether it has brakes. */
  onVehicleUpdated?: (vehicle: Vehicle) => void
}

const HITCH_OPTIONS = [
  { value: 'Ball', labelKey: 'detail.tow.hitchBall' },
  { value: 'Pintle', labelKey: 'detail.tow.hitchPintle' },
  { value: 'Fifth Wheel', labelKey: 'detail.tow.hitchFifthWheel' },
  { value: 'Gooseneck', labelKey: 'detail.tow.hitchGooseneck' },
] as const
const BRAKE_OPTIONS = [
  { value: 'None', labelKey: 'detail.tow.brakeNone' },
  { value: 'Electric', labelKey: 'detail.tow.brakeElectric' },
  { value: 'Hydraulic', labelKey: 'detail.tow.brakeHydraulic' },
] as const

/**
 * Trailer details + tow-vehicle pairing for trailer-like vehicles,
 * or a list of linked trailers when viewing a tow vehicle.
 */
export default function TrailerTowPanel({ vehicle, onVehicleUpdated }: TrailerTowPanelProps) {
  const { t } = useTranslation('vehicles')
  const queryClient = useQueryClient()
  // A type the app doesn't know (null) isn't a trailer: it counts as motorized.
  const isTrailerLike =
    vehicle.vehicle_type != null &&
    (NON_MOTORIZED_TYPES as readonly string[]).includes(vehicle.vehicle_type)
  const [details, setDetails] = useState<TrailerDetails | null>(null)
  const [towed, setTowed] = useState<Vehicle[]>([])
  const [garageVehicles, setGarageVehicles] = useState<Vehicle[]>([])
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [editing, setEditing] = useState(false)
  const [form, setForm] = useState({
    hitch_type: '',
    brake_type: '',
    axle_count: '',
    tow_vehicle_vin: '',
  })
  // A reload shows the loading card instead of the drawer, and the axle count stays here.
  useMarkCarry((move) => setForm((prev) => ({ ...prev, axle_count: move(prev.axle_count) })))

  const load = useCallback(async () => {
    setLoading(true)
    try {
      if (isTrailerLike) {
        try {
          const list = await vehicleService.list(0, 200)
          setGarageVehicles(list.vehicles ?? [])
        } catch {
          setGarageVehicles([])
        }
        try {
          const d = await vehicleService.getTrailerDetails(vehicle.vin)
          setDetails(d)
          setForm({
            hitch_type: d.hitch_type || '',
            brake_type: d.brake_type || '',
            axle_count: d.axle_count != null ? String(d.axle_count) : '',
            tow_vehicle_vin: d.tow_vehicle_vin || '',
          })
        } catch {
          setDetails(null)
          setForm({ hitch_type: '', brake_type: '', axle_count: '', tow_vehicle_vin: '' })
        }
      } else {
        // Guarded like the two calls above. Without this the rejection escapes
        // the effect entirely, so a failed lookup surfaces as an unhandled
        // error rather than an empty list.
        try {
          const list = await vehicleService.listTowedTrailers(vehicle.vin)
          setTowed(Array.isArray(list) ? list : [])
        } catch {
          setTowed([])
        }
      }
    } finally {
      setLoading(false)
    }
  }, [isTrailerLike, vehicle.vin])

  useEffect(() => {
    void load()
  }, [load])

  // An unknown-typed (null) vehicle can still tow, like any motorized one.
  const towCandidates = garageVehicles.filter(
    (v) =>
      v.vin !== vehicle.vin &&
      (v.vehicle_type == null || !(NON_MOTORIZED_TYPES as readonly string[]).includes(v.vehicle_type)),
  )

  // Axles and Brake Type decide the wheel layout and brakes, so the page gets
  // the vehicle again and its tabs follow. The save already landed, so a failed
  // refetch gets logged and the page just stays stale until the next load.
  const refreshVehicle = async (): Promise<void> => {
    if (!onVehicleUpdated) return
    try {
      onVehicleUpdated(await vehicleService.get(vehicle.vin))
    } catch (err) {
      console.error('Failed to refresh the vehicle after a trailer save:', err)
    }
  }

  const save = async () => {
    setSaving(true)
    try {
      let axle_count: number | null = null
      if (form.axle_count.trim()) {
        const parsed = parseDecimalInput(form.axle_count, getActiveDecimalMark())
        if (parsed.kind !== 'value' || !Number.isInteger(parsed.value) || parsed.value < 1 || parsed.value > 10) {
          toast.error(t('detail.tow.axlesInvalid'))
          setSaving(false)
          return
        }
        axle_count = parsed.value
      }
      const payload = {
        hitch_type: form.hitch_type || null,
        brake_type: form.brake_type || null,
        axle_count,
        tow_vehicle_vin: form.tow_vehicle_vin || null,
      }
      if (details) {
        await vehicleService.updateTrailerDetails(vehicle.vin, payload)
      } else {
        await vehicleService.createTrailerDetails(vehicle.vin, {
          vin: vehicle.vin,
          ...payload,
        })
      }
      toast.success(t('detail.tow.saved'))
      setEditing(false)
      // The save can close brake reminders, so those and the hero's counts reload.
      invalidateBrakeViews(queryClient, vehicle.vin)
      await Promise.all([load(), refreshVehicle()])
    } catch (err) {
      toast.error(t('detail.tow.saveError'))
      console.error(err)
    } finally {
      setSaving(false)
    }
  }

  if (loading) {
    return (
      <Card breakInside>
        <CardHeader title={t('detail.tow.loadingTitle')} />
        <p className="text-sm text-text-mute">{t('common:loading')}</p>
      </Card>
    )
  }

  if (!isTrailerLike) {
    if (towed.length === 0) return null
    return (
      <Card breakInside>
        <CardHeader title={t('detail.tow.linkedTrailers')} />
        <ul className="space-y-2">
          {towed.map((tr) => (
            <li key={tr.vin}>
              <Link className="text-(--accent-fg) hover:underline font-medium" to={`/vehicles/${tr.vin}`}>
                {tr.nickname}
              </Link>
              <span className="text-xs text-text-mute ml-2 font-mono">{vinForDisplay(tr.vin)}</span>
            </li>
          ))}
        </ul>
      </Card>
    )
  }

  const towVehicle = garageVehicles.find((v) => v.vin === details?.tow_vehicle_vin) ?? null
  // Only trailer-like types get this far, so the key is never built from null.
  const typeLabel = t(`vehicleTypeLabels.${vehicle.vehicle_type}`, {
    defaultValue: vehicle.vehicle_type,
  })
  const hitchLabel = HITCH_OPTIONS.find((h) => h.value === details?.hitch_type)
  const brakeLabel = BRAKE_OPTIONS.find((b) => b.value === details?.brake_type)
  const notSet = t('detail.tow.notSet')

  return (
    <>
      {/* Summary card matching the other Overview cards. The whole card is the
          click target, so there's no corner control and the form lives in a
          sidecar rather than inline. */}
      <EditableCard breakInside label={t('detail.tow.editTitle')} onEdit={() => setEditing(true)}>
        <CardHeader title={t('detail.tow.title')} />
        <div className="space-y-4">
          <div>
            <p className="text-sm text-text-mute">{t('detail.tow.towVehicle')}</p>
            {towVehicle ? (
              // A link inside the card keeps its own click, so the name just
              // navigates and anywhere else on the card still opens the editor.
              // Mirrors the Linked Trailers card: name is the link, VIN beside it.
              <p className="mt-1">
                <Link
                  className="font-medium text-(--accent-fg) hover:underline"
                  to={`/vehicles/${towVehicle.vin}`}
                >
                  {towVehicle.nickname}
                </Link>
                <Mono size="sm" className="ml-2 text-text-mute">{identifierValue(towVehicle)}</Mono>
              </p>
            ) : (
              <p className="mt-1 text-sm text-text-mute">
                {t('detail.tow.notConnected', { type: typeLabel })}
              </p>
            )}
          </div>
          <div className="grid grid-cols-2 gap-4 sm:grid-cols-3">
            <div>
              <p className="text-sm text-text-mute">{t('detail.tow.hitch')}</p>
              <p className="mt-1 text-sm text-text">{hitchLabel ? t(hitchLabel.labelKey) : notSet}</p>
            </div>
            <div>
              <p className="text-sm text-text-mute">{t('detail.tow.brakes')}</p>
              <p className="mt-1 text-sm text-text">{brakeLabel ? t(brakeLabel.labelKey) : notSet}</p>
            </div>
            <div>
              <p className="text-sm text-text-mute">{t('detail.tow.axles')}</p>
              <Mono size="sm" className="mt-1 block">
                {details?.axle_count != null ? String(details.axle_count) : notSet}
              </Mono>
            </div>
          </div>
        </div>
      </EditableCard>

      <Drawer
        open={editing}
        onClose={() => setEditing(false)}
        title={t('detail.tow.editTitle')}
        width="sm"
        closeLabel={t('common:close')}
        footer={
          <>
            <Button variant="ghost" onClick={() => setEditing(false)}>
              {t('common:cancel')}
            </Button>
            <Button variant="primary" icon={Save} loading={saving} onClick={() => void save()}>
              {t('common:save')}
            </Button>
          </>
        }
      >
        <div className="space-y-3">
        <Field id="tow_vehicle_vin" label={t('detail.tow.towVehicle')}>
          <Select
            id="tow_vehicle_vin"
            value={form.tow_vehicle_vin}
            onChange={(e) => setForm((f) => ({ ...f, tow_vehicle_vin: e.target.value }))}
            options={[
              { value: '', label: t('detail.tow.none') },
              ...towCandidates.map((v) => ({
                value: v.vin,
                label: identifierValue(v) ? `${v.nickname} (${identifierValue(v)})` : v.nickname,
              })),
            ]}
          />
        </Field>
        <Field id="hitch_type" label={t('detail.tow.hitch')}>
          <Select
            id="hitch_type"
            value={form.hitch_type}
            onChange={(e) => setForm((f) => ({ ...f, hitch_type: e.target.value }))}
            options={[
              { value: '', label: '—' },
              ...HITCH_OPTIONS.map((h) => ({ value: h.value, label: t(h.labelKey) })),
            ]}
          />
        </Field>
        <Field id="brake_type" label={t('detail.tow.brakes')}>
          <Select
            id="brake_type"
            value={form.brake_type}
            onChange={(e) => setForm((f) => ({ ...f, brake_type: e.target.value }))}
            options={[
              { value: '', label: '—' },
              ...BRAKE_OPTIONS.map((h) => ({ value: h.value, label: t(h.labelKey) })),
            ]}
          />
        </Field>
        <Field id="axle_count" label={t('detail.tow.axles')}>
          <NumberInput
            id="axle_count"
            value={form.axle_count}
            onChange={(e) => setForm((f) => ({ ...f, axle_count: e.target.value }))}
            placeholder="2"
          />
        </Field>
        </div>
      </Drawer>
    </>
  )
}
