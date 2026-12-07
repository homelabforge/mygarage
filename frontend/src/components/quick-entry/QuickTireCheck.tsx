import type { ReactElement } from 'react'
import { useTranslation } from 'react-i18next'

import { useTires } from '../../hooks/queries/useTires'
import TireCheckDrawer from '../tires/TireCheckDrawer'
import QuickLoad from './QuickLoad'

interface QuickTireCheckProps {
  vin: string
  onClose: () => void
}

/** Quick Entry's tire check: the Tires tab's own drawer, on the vehicle's tires. It toasts its own save. */
export default function QuickTireCheck({ vin, onClose }: QuickTireCheckProps): ReactElement {
  const { t } = useTranslation('vehicles')
  const query = useTires(vin)
  return (
    <QuickLoad query={query} title={t('tireCheck.title')} action={t('tireList.loadAction')} onClose={onClose}>
      {(data) => <TireCheckDrawer vin={vin} data={data} open onClose={onClose} />}
    </QuickLoad>
  )
}
