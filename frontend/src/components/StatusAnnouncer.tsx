import { createPortal } from 'react-dom'
import { useAnnouncedStatus } from '../hooks/useStatusAnnouncement'

/**
 * The app's one always-mounted status region; useStatusAnnouncement fills it.
 *
 * Portalled to body like AppToaster: a drawer or dialog marks #root inert, and
 * inert content isn't read out, so a dialog that opens loading would say nothing.
 */
export default function StatusAnnouncer(): React.JSX.Element {
  const message = useAnnouncedStatus()
  return createPortal(
    <div role="status" aria-live="polite" className="sr-only">
      {message}
    </div>,
    document.body,
  )
}
