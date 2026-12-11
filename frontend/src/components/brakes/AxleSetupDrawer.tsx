import { useState, type ReactElement } from 'react'
import { useTranslation } from 'react-i18next'
import { Settings2 } from 'lucide-react'
import { toast } from 'sonner'

import { useUpdateBrakeAxle } from '../../hooks/queries/useBrakes'
import type { BrakeAxle, BrakeType } from '../../types/brake'
import { getActionErrorMessage } from '../../utils/httpErrorHandler'
import { Button, Chip, Drawer, Field, NumberInput } from '../ui'
import { useRefuseUnreadableNumbers } from '../../hooks/useRefuseUnreadableNumbers'
import { useMarkCarry } from '../../hooks/useMarkCarry'
import { numberFromField, toInputText, toReadersNotation } from '../../utils/decimalInput'
import { num } from '../../utils/wireNumber'
import { useBrakeText } from './useBrakeText'

/** What a fresh axle of each type starts from: the server's defaults. No brakes has no figures to set. */
const DEFAULTS: Record<Exclude<BrakeType, 'none'>, { min: string; new: string }> = {
  disc: { min: '3', new: '10' },
  drum: { min: '1.5', new: '5' },
}

interface AxleForm {
  brake_type: BrakeType
  min: string
  new: string
  /** The rotor's minimum thickness (disc) or the drum's maximum diameter (drum). */
  limit: string
}

/** An axle's stored figures, with the limit its type has (null when there's none). */
interface Figures {
  min: number
  new: number
  limit: number | null
}

const figuresOf = (axle: BrakeAxle): Figures => ({
  min: Number(axle.min_thickness_mm),
  new: Number(axle.new_thickness_mm),
  limit: num(axle.brake_type === 'drum' ? axle.drum_max_mm : axle.rotor_min_mm),
})

/** The form an axle opens with, written the reader's way. */
const seed = (brakeType: BrakeType, figures: Figures): AxleForm => ({
  brake_type: brakeType,
  min: toInputText(figures.min),
  new: toInputText(figures.new),
  limit: figures.limit === null ? '' : toInputText(figures.limit),
})

/* The server's bounds (backend/app/schemas/brake.py), in mm. Each axle is its
   own request, so these are checked for every axle before any is sent. */
const MAX_MM = { thickness: 50, rotor: 100, drum: 1000 } as const

/* The server rounds each figure half-up to the hundredth it stores before it
   compares new with the minimum, so compare the same: 1.501 and 1.504 are
   both 1.50. toPrecision drops the float noise (1.005 * 100 is 100.4999...). */
const hundredths = (n: number): number => Math.round(Number((n * 100).toPrecision(12)))

/* Read in the user's language. Unreadable text reads as blank, so Save refuses it first. */
const mm = numberFromField

interface AxleSetupDrawerProps {
  vin: string
  axles: BrakeAxle[]
  /**
   * A trailer (the overview's no_brakes_allowed): No brakes is offered, and an
   * axle still on its starting guess gets saved as shown. A motor vehicle leaves it off.
   */
  noBrakesAllowed?: boolean
  open: boolean
  onClose: () => void
}

/** Disc, drum or (on a trailer) no brakes per axle, and the limits the cards and the reminder judge against. */
export default function AxleSetupDrawer({
  vin,
  axles,
  noBrakesAllowed = false,
  open,
  onClose,
}: AxleSetupDrawerProps): ReactElement {
  const { t } = useTranslation('vehicles')
  const text = useBrakeText()
  const update = useUpdateBrakeAxle(vin)
  const refuseUnreadable = useRefuseUnreadableNumbers()
  /* The axles it opened with, in the server's order, and the figures each
     started from, so Save writes only an axle that changed: an untouched axle
     keeps having no setup of its own (`configured: false`). */
  const [opened] = useState(() => axles.map((axle) => ({ axle, figures: figuresOf(axle) })))
  const [forms, setForms] = useState<AxleForm[]>(() => opened.map(({ axle, figures }) => seed(axle.brake_type, figures)))
  // No brakes hides an axle's boxes while their text stays.
  useMarkCarry((move) =>
    setForms((prev) => prev.map((form) => ({ ...form, min: move(form.min), new: move(form.new), limit: move(form.limit) })))
  )

  const set = (index: number, next: Partial<AxleForm>): void =>
    setForms((prev) => prev.map((form, i) => (i === index ? { ...form, ...next } : form)))

  /* A type change starts that axle's limits from the new type's defaults: a
     3 mm pad minimum makes no sense for a 4.5 mm shoe. No brakes keeps the
     axle's own figures, which the server still stores, and drops its limit. */
  const changeType = (index: number, type: BrakeType): void => {
    if (forms[index].brake_type === type) return
    if (type === 'none') {
      const { figures } = opened[index]
      set(index, { brake_type: 'none', min: toInputText(figures.min), new: toInputText(figures.new), limit: '' })
      return
    }
    const { min, new: fresh } = DEFAULTS[type]
    set(index, { brake_type: type, min: toReadersNotation(min), new: toReadersNotation(fresh), limit: '' })
  }

  /* Against the stored numbers, so a box a Number format switch moved to the
     other notation isn't an edit. */
  const changed = (index: number): boolean => {
    const a = forms[index]
    const { axle, figures } = opened[index]
    return (
      a.brake_type !== axle.brake_type ||
      mm(a.min) !== figures.min ||
      mm(a.new) !== figures.new ||
      mm(a.limit) !== figures.limit
    )
  }

  /* A trailer's guess is saved even untouched, so Save keeps what the drawer
     showed. A car keeps writing only what changed. */
  const toSave = (index: number): boolean =>
    changed(index) || (noBrakesAllowed && !opened[index].axle.configured)

  const labels = (index: number) => {
    const drum = forms[index].brake_type === 'drum'
    const side = text.axleLabel(opened[index].axle.axle)
    return {
      new: `${side} · ${drum ? t('brakes.newShoe') : t('brakes.newPad')}`,
      min: `${side} · ${drum ? t('brakes.minShoe') : t('brakes.minPad')}`,
      limit: `${side} · ${drum ? t('brakes.drumMax') : t('brakes.rotorMin')}`,
    }
  }

  const handleSave = async (): Promise<void> => {
    if (
      refuseUnreadable(
        forms.flatMap((form, index) => {
          const label = labels(index)
          return [
            [label.new, form.new],
            [label.min, form.min],
            [label.limit, form.limit],
          ] as const
        })
      )
    )
      return
    const saving = opened.map((_, index) => index).filter(toSave)
    if (saving.length === 0) {
      onClose()
      return
    }
    // All checked before any is written, so a refusal can't leave one saved.
    for (const index of saving) {
      const form = forms[index]
      const min = mm(form.min)
      const fresh = mm(form.new)
      if (min === null || fresh === null) {
        // "Both axles" only fits a car or a tandem with brakes on each.
        const braked = forms.filter((f) => f.brake_type !== 'none').length
        toast.error(t(braked === 2 ? 'brakes.limitsRequired' : 'brakes.limitsRequiredEach'))
        return
      }
      if (hundredths(fresh) <= hundredths(min)) {
        toast.error(t('brakes.newAboveMinimum'))
        return
      }
      if (min < 0 || fresh > MAX_MM.thickness) {
        toast.error(t('brakes.thicknessOutOfRange', { max: MAX_MM.thickness }))
        return
      }
      const limit = mm(form.limit)
      if (form.brake_type === 'drum' && limit !== null && (limit < 0 || limit > MAX_MM.drum)) {
        toast.error(t('brakes.drumMaxOutOfRange', { max: MAX_MM.drum }))
        return
      }
      if (form.brake_type === 'disc' && limit !== null && (limit < 0 || limit > MAX_MM.rotor)) {
        toast.error(t('brakes.rotorMinOutOfRange', { max: MAX_MM.rotor }))
        return
      }
    }
    try {
      for (const index of saving) {
        const form = forms[index]
        const limit = mm(form.limit)
        await update.mutateAsync({
          axle: opened[index].axle.axle,
          brake_type: form.brake_type,
          min_thickness_mm: mm(form.min) ?? 0,
          new_thickness_mm: mm(form.new) ?? 0,
          rotor_min_mm: form.brake_type === 'disc' ? limit : null,
          drum_max_mm: form.brake_type === 'drum' ? limit : null,
        })
      }
      toast.success(t('brakes.setupSaved'))
      onClose()
    } catch (err: unknown) {
      toast.error(getActionErrorMessage(err, t('brakes.setupAction')))
    }
  }

  return (
    <Drawer
      open={open}
      onClose={onClose}
      title={t('brakes.setupTitle')}
      icon={Settings2}
      width="sm"
      closeLabel={t('common:close')}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            {t('common:cancel')}
          </Button>
          <Button variant="primary" disabled={update.isPending} onClick={() => void handleSave()}>
            {t('common:save')}
          </Button>
        </>
      }
    >
      <div className="space-y-5">
        {opened.map(({ axle }, index) => {
          const form = forms[index]
          const name = axle.axle
          const drum = form.brake_type === 'drum'
          return (
            <section key={name} className="space-y-3">
              <fieldset className="space-y-2">
                <legend className="text-sm font-semibold">{text.axleLabel(name)}</legend>
                <div className="flex gap-2">
                  <Chip selected={form.brake_type === 'disc'} onClick={() => changeType(index, 'disc')}>
                    {t('brakes.disc')}
                  </Chip>
                  <Chip selected={drum} onClick={() => changeType(index, 'drum')}>
                    {t('brakes.drum')}
                  </Chip>
                  {noBrakesAllowed && (
                    <Chip selected={form.brake_type === 'none'} onClick={() => changeType(index, 'none')}>
                      {t('brakes.none')}
                    </Chip>
                  )}
                </div>
              </fieldset>
              {noBrakesAllowed && !axle.configured && form.brake_type !== 'none' && (
                <p className="text-sm text-text-mute">{t('brakes.notSetUpHint')}</p>
              )}
              {form.brake_type !== 'none' && (
                <>
                  <div className="grid grid-cols-2 gap-3">
                    <Field
                      id={`brake-setup-${name}-new`}
                      label={drum ? t('brakes.newShoe') : t('brakes.newPad')}
                      unit="mm"
                    >
                      <NumberInput
                        id={`brake-setup-${name}-new`}
                        value={form.new}
                        onChange={(e) => set(index, { new: e.target.value })}
                      />
                    </Field>
                    <Field
                      id={`brake-setup-${name}-min`}
                      label={drum ? t('brakes.minShoe') : t('brakes.minPad')}
                      unit="mm"
                    >
                      <NumberInput
                        id={`brake-setup-${name}-min`}
                        value={form.min}
                        onChange={(e) => set(index, { min: e.target.value })}
                      />
                    </Field>
                  </div>
                  <Field
                    id={`brake-setup-${name}-limit`}
                    label={drum ? t('brakes.drumMax') : t('brakes.rotorMin')}
                    unit="mm"
                    hint={drum ? t('brakes.drumMaxHint') : t('brakes.rotorMinHint')}
                  >
                    <NumberInput
                      id={`brake-setup-${name}-limit`}
                      value={form.limit}
                      onChange={(e) => set(index, { limit: e.target.value })}
                    />
                  </Field>
                </>
              )}
            </section>
          )
        })}
      </div>
    </Drawer>
  )
}
