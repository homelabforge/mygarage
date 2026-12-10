import { useEffect, useId, useLayoutEffect, useRef, type ReactElement } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'

import { useStatusAnnouncement } from '../../hooks/useStatusAnnouncement'
import { getActionErrorMessage } from '../../utils/httpErrorHandler'
import { Dialog } from '../ui'

/** The slice of a TanStack query result this reads. */
interface QueryState<T> {
  data: T | undefined
  error: unknown
  isError: boolean
  isFetching: boolean
}

interface QuickLoadProps<T> {
  query: QueryState<T>
  /** The loading box's title, already translated. */
  title: string
  /** Short lowercase action phrase for the failure toast, like "load tires". */
  action: string
  onClose: () => void
  /** What opens once the data is in. */
  children: (data: T) => ReactElement
}

/**
 * Quick Entry's load-then-open for the vehicle page's drawers: a loading box
 * while the query loads, then the drawer on its data. A load that fails says
 * so and closes.
 */
export default function QuickLoad<T>({ query, title, action, onClose, children }: QuickLoadProps<T>): ReactElement | null {
  const { t } = useTranslation('common')
  const { data, error, isError, isFetching } = query
  // Only a load with nothing to show gives up. A failed refetch under an open
  // drawer keeps it, and a reopen after a failure waits on its retry.
  const failed = !data && isError && !isFetching

  // Callers pass inline arrows; a ref keeps a re-render from toasting twice.
  const onCloseRef = useRef(onClose)
  useLayoutEffect(() => {
    onCloseRef.current = onClose
  })
  useEffect(() => {
    if (!failed) return
    toast.error(getActionErrorMessage(error, action))
    onCloseRef.current()
  }, [failed, error, action])

  // The box opens already loading, so it says so through the app's status region;
  // one that mounts with its text often isn't read out.
  useStatusAnnouncement(!data && !failed ? t('common:loading') : null)
  // Also the box's description: Safari + VoiceOver can keep to the dialog and
  // miss the app-wide region, but it reads the description on the way in.
  const loadingId = useId()

  if (data) return children(data)
  if (failed) return null
  // Closable, since an offline load just sits paused.
  return (
    <Dialog open onClose={onClose} title={title} size="sm" closeLabel={t('common:close')} describedBy={loadingId}>
      <p id={loadingId} className="text-sm text-text-mute">
        {t('common:loading')}
      </p>
    </Dialog>
  )
}
