import type { ReactElement } from 'react'
import { useTranslation } from 'react-i18next'

import { useBrakes } from '../../hooks/queries/useBrakes'
import LogBrakeMeasurementsDrawer from '../brakes/LogBrakeMeasurementsDrawer'
import QuickLoad from './QuickLoad'

interface QuickBrakeLogProps {
  vin: string
  onClose: () => void
}

/** Quick Entry's brake log: the Brakes tab's own drawer, on the vehicle's brakes. It toasts its own save. */
export default function QuickBrakeLog({ vin, onClose }: QuickBrakeLogProps): ReactElement {
  const { t } = useTranslation('vehicles')
  const query = useBrakes(vin)
  return (
    <QuickLoad query={query} title={t('brakes.logTitle')} action={t('brakes.loadAction')} onClose={onClose}>
      {(data) => <LogBrakeMeasurementsDrawer vin={vin} overview={data} open onClose={onClose} />}
    </QuickLoad>
  )
}
