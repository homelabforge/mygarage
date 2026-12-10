import { useState, type ReactElement } from 'react'
import { useTranslation } from 'react-i18next'
import { Wrench } from 'lucide-react'
import { toast } from 'sonner'

import { useCreateBrakeJob } from '../../hooks/queries/useBrakes'
import { useUnitFormat } from '../../hooks/useUnitFormat'
import { useRefuseUnreadableNumbers } from '../../hooks/useRefuseUnreadableNumbers'
import {
  AXLE_OF,
  type BrakeAxleName,
  type BrakeOverview,
  type BrakePosition,
  type BrakeSurface,
} from '../../types/brake'
import { formatDateForInput } from '../../utils/dateUtils'
import { hoursFromField } from '../../utils/hoursFormat'
import { getActionErrorMessage } from '../../utils/httpErrorHandler'
import { canonicalFromTypedUnitField } from '../../utils/unitFormat'
import { numberFromField, toInputText } from '../../utils/decimalInput'
import MountEventFields, { EMPTY_ODOMETER, type OdometerFieldValue } from '../tires/MountEventFields'
import { Button, Chip, Drawer, Field, NumberInput, Textarea, Toggle } from '../ui'
import { useBrakeText } from './useBrakeText'
import { withUnitSession } from '../../contexts/UnitSession'
import { useMarkCarry } from '@/hooks/useMarkCarry'

interface BrakeJobDrawerProps {
  vin: string
  overview: BrakeOverview
  open: boolean
  onClose: () => void
  /** The corners ticked when it opens: the card's axle, or none from the page header. */
  initialCorners: BrakePosition[]
}

/**
 * Record work on any of the layout's braked corners: pads or shoes, and the rotor or drum.
 * New pads start the corner's wear estimate over, from the new thickness when
 * it's filled in. Remount it (with a `key`) to start the form over.
 */
function BrakeJobDrawer({
  vin,
  overview,
  open,
  onClose,
  initialCorners,
}: BrakeJobDrawerProps): ReactElement {
  const { t } = useTranslation('vehicles')
  const u = useUnitFormat()
  const text = useBrakeText()
  const create = useCreateBrakeJob(vin)
  const refuseUnreadable = useRefuseUnreadableNumbers()
  const axleOf = (axle: BrakeAxleName) => overview.axles.find((a) => a.axle === axle)
  /* Only the layout's braked corners are offered. An off-layout one, or one on
     an axle with no brakes, keeps its history but takes no new work, and a
     stale caller can't pre-tick one we don't show. */
  const offered = overview.corners.filter((c) => c.on_layout && c.brake_type !== 'none')
  const offeredPositions = offered.map((c) => c.position)
  // Every axle set to no brakes: say where to change it instead of a form that can't save.
  const braked = offered.length > 0
  const axleCorners = (axle: BrakeAxleName): BrakePosition[] =>
    offered.filter((c) => c.axle === axle).map((c) => c.position)
  // The server's axles in its order, each with a corner to pick.
  const pickable = overview.axles.map((a) => a.axle).filter((axle) => axleCorners(axle).length > 0)
  const [date, setDate] = useState(() => formatDateForInput())
  const [odometer, setOdometer] = useState<OdometerFieldValue>(EMPTY_ODOMETER)
  const [hours, setHours] = useState('')
  const [corners, setCorners] = useState<BrakePosition[]>(() =>
    initialCorners.filter((p) => offeredPositions.includes(p))
  )
  const [friction, setFriction] = useState(true)
  const [surface, setSurface] = useState<BrakeSurface | null>(null)
  const [notes, setNotes] = useState('')
  const [newThickness, setNewThickness] = useState<Partial<Record<BrakeAxleName, string>>>(() =>
    Object.fromEntries(pickable.map((axle) => [axle, toInputText(Number(axleOf(axle)?.new_thickness_mm ?? 10))]))
  )
  // The friction toggle and the corner picks hide these boxes while their text stays
  // here, and so does a refresh that drops an axle, so every axle kept is carried.
  useMarkCarry((move) =>
    setNewThickness((prev) => {
      const next = { ...prev }
      for (const [axle, text] of Object.entries(prev) as [BrakeAxleName, string | undefined][]) {
        if (text !== undefined) next[axle] = move(text)
      }
      return next
    })
  )

  const axles = pickable.filter((axle) => corners.some((position) => AXLE_OF[position] === axle))
  const types = new Set(axles.map((axle) => axleOf(axle)?.brake_type ?? 'disc'))
  const onlyDrum = types.size === 1 && types.has('drum')
  const onlyDisc = types.size === 1 && types.has('disc')

  const toggleCorner = (position: BrakePosition): void =>
    setCorners((prev) =>
      prev.includes(position) ? prev.filter((p) => p !== position) : [...prev, position]
    )

  const frictionLabel = onlyDrum
    ? t('brakes.shoesReplaced')
    : onlyDisc
      ? t('brakes.padsReplaced')
      : t('brakes.padsOrShoesReplaced')
  const surfaceLabel = onlyDrum ? t('brakes.drums') : onlyDisc ? t('brakes.rotors') : t('brakes.rotorsOrDrums')
  const newThicknessLabels: Record<BrakeAxleName, { pads: string; shoes: string }> = {
    front: { pads: t('brakes.newPadsFront'), shoes: t('brakes.newShoesFront') },
    middle: { pads: t('brakes.newPadsMiddle'), shoes: t('brakes.newShoesMiddle') },
    rear: { pads: t('brakes.newPadsRear'), shoes: t('brakes.newShoesRear') },
    single: { pads: t('brakes.newPadsSingle'), shoes: t('brakes.newShoesSingle') },
  }
  const newThicknessLabel = (axle: BrakeAxleName): string =>
    axleOf(axle)?.brake_type === 'drum' ? newThicknessLabels[axle].shoes : newThicknessLabels[axle].pads
  const odometerLabel = t('brakes.odometerWithUnit', { unit: u.distance.label })

  const handleSave = (): void => {
    if (!date) {
      toast.error(t('tireList.eventDateRequired'))
      return
    }
    if (corners.length === 0) {
      toast.error(t('brakes.pickACorner'))
      return
    }
    if (!friction && surface === null) {
      toast.error(t('brakes.jobDoesNothing'))
      return
    }
    if (
      refuseUnreadable([
        [odometerLabel, overview.tracks_distance && odometer.typed],
        [t('common:engineHours'), overview.tracks_hours && hours],
        ...axles.map((axle) => [newThicknessLabel(axle), friction && (newThickness[axle] ?? '')] as const),
      ])
    )
      return
    const thickness = (position: BrakePosition): number | null =>
      friction ? numberFromField(newThickness[AXLE_OF[position]] ?? '') : null
    create.mutate(
      {
        performed_on: date,
        friction_replaced: friction,
        surface,
        notes: notes.trim() || null,
        corners: offeredPositions.filter((p) => corners.includes(p)).map((position) => ({
          position,
          new_thickness_mm: thickness(position),
        })),
        ...(overview.tracks_distance
          ? { odometer_km: canonicalFromTypedUnitField(odometer.typed, odometer.origin, u.distance) }
          : {}),
        ...(overview.tracks_hours ? { engine_hours: hoursFromField(hours) } : {}),
      },
      {
        onSuccess: () => {
          toast.success(t('brakes.jobSaved'))
          onClose()
        },
        onError: (err: unknown) => toast.error(getActionErrorMessage(err, t('brakes.jobAction'))),
      }
    )
  }

  return (
    <Drawer
      open={open}
      onClose={onClose}
      title={t('brakes.jobTitle')}
      icon={Wrench}
      width="sm"
      closeLabel={t('common:close')}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            {t('common:cancel')}
          </Button>
          {braked && (
            <Button variant="primary" disabled={create.isPending} onClick={handleSave}>
              {t('common:save')}
            </Button>
          )}
        </>
      }
    >
      {braked ? (
        <div className="space-y-4">
          <MountEventFields
            vin={vin}
            idPrefix="brake-job"
            dateLabel={t('common:date')}
            date={date}
            onDateChange={setDate}
            odometerLabel={odometerLabel}
            odometer={odometer}
            onOdometerChange={setOdometer}
            tracksDistance={overview.tracks_distance}
            tracksHours={overview.tracks_hours}
            hours={hours}
            onHoursChange={setHours}
          />

          <fieldset className="space-y-2">
            <legend className="text-sm font-medium">{t('brakes.corners')}</legend>
            <div className="flex flex-wrap gap-2">
              {offeredPositions.map((position) => (
                <Chip
                  key={position}
                  selected={corners.includes(position)}
                  onClick={() => toggleCorner(position)}
                >
                  {text.labelFor(position)}
                </Chip>
              ))}
            </div>
            <div className="flex flex-wrap gap-2">
              {pickable.map((axle) => (
                <Button key={axle} size="sm" variant="ghost" onClick={() => setCorners(axleCorners(axle))}>
                  {text.axleLabel(axle)}
                </Button>
              ))}
              <Button size="sm" variant="ghost" onClick={() => setCorners([...offeredPositions])}>
                {t('brakes.allCorners')}
              </Button>
            </div>
          </fieldset>

          <Toggle id="brake-job-friction" label={frictionLabel} checked={friction} onChange={setFriction} />

          {friction &&
            axles.map((axle) => {
              const id = `brake-job-new-${axle}`
              return (
                <Field key={axle} id={id} label={newThicknessLabel(axle)} unit="mm" hint={t('brakes.newThicknessHint')}>
                  <NumberInput
                    id={id}
                    value={newThickness[axle] ?? ''}
                    onChange={(e) => setNewThickness((prev) => ({ ...prev, [axle]: e.target.value }))}
                  />
                </Field>
              )
            })}

          <fieldset className="space-y-2">
            <legend className="text-sm font-medium">{surfaceLabel}</legend>
            <div className="flex flex-wrap gap-2">
              <Chip selected={surface === null} onClick={() => setSurface(null)}>
                {t('brakes.surfaceNone')}
              </Chip>
              <Chip selected={surface === 'replaced'} onClick={() => setSurface('replaced')}>
                {t('brakes.surfaceReplaced')}
              </Chip>
              <Chip selected={surface === 'resurfaced'} onClick={() => setSurface('resurfaced')}>
                {t('brakes.surfaceResurfaced')}
              </Chip>
            </div>
          </fieldset>

          <Field id="brake-job-notes" label={t('brakes.notes')}>
            <Textarea id="brake-job-notes" rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} />
          </Field>
        </div>
      ) : (
        <p className="text-sm text-text-mute">{t('brakes.noBrakedAxle')}</p>
      )}
    </Drawer>
  )
}

// Pins its units for as long as it is open (R4).
export default withUnitSession(BrakeJobDrawer)
