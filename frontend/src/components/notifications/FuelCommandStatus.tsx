import type { ReactElement } from 'react'
import { useTranslation } from 'react-i18next'

import { Chip } from '@/components/ui'
import type { Tone } from '@/components/ui/types'
import { useTelegramFuelStatus, type TelegramFuelStatus } from '@/hooks/queries/useTelegramFuelStatus'

const TONE: Record<string, Tone> = {
  listening: 'success',
  starting: 'muted',
  off: 'muted',
  error: 'danger',
}

/** Whether MyGarage is fetching fuel commands from Telegram, and why not. */
export function FuelCommandStatus(): ReactElement {
  const { t } = useTranslation('settings')
  const { data, isError } = useTelegramFuelStatus()
  // TanStack keeps the last good `data` after a failed refetch. Logout clears
  // the cache, but a refetch refused mid-session (a role change) still has to
  // hide what an admin was shown.
  const status = data && !isError ? data : null

  // Literal keys, so the i18n gate can check each one.
  const errorText = (code: TelegramFuelStatus['error_code']): string => {
    switch (code) {
      case 'bot_token_rejected':
        return t('telegram.fuel.status.botTokenRejected')
      case 'conflict':
        return t('telegram.fuel.status.conflict')
      case 'rate_limited':
        return t('telegram.fuel.status.rateLimited')
      case 'unreachable':
        return t('telegram.fuel.status.unreachable')
      case 'database_error':
        return t('telegram.fuel.status.databaseError')
      default:
        return t('telegram.fuel.status.unexpected')
    }
  }
  const text = (shown: TelegramFuelStatus): string => {
    switch (shown.state) {
      case 'listening':
        return t('telegram.fuel.status.listening')
      case 'starting':
        return t('telegram.fuel.status.starting')
      case 'off':
        return t('telegram.fuel.status.off')
      default:
        return errorText(shown.error_code)
    }
  }
  const label = status ? text(status) : null
  const detail = status?.state === 'error' && status.description ? status.description : null

  return (
    // Always mounted, so a status that comes back after a failed poll lands in a
    // live region that's already there. sr-only while empty so it takes no room;
    // it sits mid-list in a space-y parent.
    <p
      role="status"
      className={status ? 'flex flex-wrap items-center gap-2 text-sm text-garage-text-muted' : 'sr-only'}
    >
      {status && (
        <>
          <Chip tone={TONE[status.state] ?? 'muted'}>{label}</Chip>
          {detail ? <span>{detail}</span> : null}
        </>
      )}
    </p>
  )
}
