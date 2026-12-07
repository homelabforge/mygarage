import type { ReactNode } from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '../../__tests__/test-utils'
import { answerConfirm } from '../../__tests__/confirmHelpers'
import RecordAttachmentList from '../RecordAttachmentList'
import type { Attachment } from '../../types/attachment'

// A t made fresh on every render, the way several form tests mock it. The list
// used to refetch whenever t changed, so inside those forms it fetched forever.
vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', changeLanguage: () => Promise.resolve() },
  }),
  Trans: ({ children }: { children: ReactNode }) => children,
  initReactI18next: { type: '3rdParty', init: () => {} },
}))

const apiGet = vi.fn()
const apiDelete = vi.fn()
vi.mock('../../services/api', () => ({
  default: {
    get: (...args: unknown[]) => apiGet(...args),
    delete: (...args: unknown[]) => apiDelete(...args),
  },
}))

const attachment = {
  id: 1,
  file_name: 'receipt.pdf',
  file_size: 1234,
  file_type: 'application/pdf',
  download_url: '/api/attachments/1/download',
  record_id: 9,
  record_type: 'fuel_record',
  uploaded_at: '2025-01-06T12:00:00',
} as Attachment

const settle = (): Promise<void> => new Promise((resolve) => setTimeout(resolve, 50))

beforeEach(() => {
  apiGet.mockReset()
  apiDelete.mockReset()
  apiDelete.mockResolvedValue({ data: {} })
})

describe('RecordAttachmentList loading', () => {
  it('reads the list from the URL it is given', async () => {
    apiGet.mockResolvedValue({ data: { attachments: [attachment], total: 1 } })
    render(<RecordAttachmentList listUrl="/vehicles/V/fuel/9/attachments" />)
    expect(await screen.findByText('receipt.pdf')).toBeInTheDocument()
    expect(apiGet).toHaveBeenCalledWith('/vehicles/V/fuel/9/attachments')
  })

  it('fetches once for its URL however often it renders', async () => {
    apiGet.mockResolvedValue({ data: { attachments: [], total: 0 } })
    render(<RecordAttachmentList listUrl="/vehicles/V/fuel/9/attachments" />)
    expect(await screen.findByText('serviceVisitAttachments.empty')).toBeInTheDocument()
    await settle()
    expect(apiGet).toHaveBeenCalledTimes(1)
  })

  it('says it could not load the list, and fetches once for that too', async () => {
    apiGet.mockRejectedValue({ isAxiosError: true, response: { status: 503, data: { detail: 'busy' } } })
    render(<RecordAttachmentList listUrl="/vehicles/V/fuel/9/attachments" />)
    await waitFor(() => expect(screen.getByText(/serviceVisitAttachments\.loadAction/)).toBeInTheDocument())
    await settle()
    expect(apiGet).toHaveBeenCalledTimes(1)
  })
})

describe('RecordAttachmentList onChanged', () => {
  it('tells the form after a delete lands, and not after a cancel or a failed one', async () => {
    apiGet.mockResolvedValue({ data: { attachments: [attachment], total: 1 } })
    const onChanged = vi.fn()
    render(<RecordAttachmentList listUrl="/vehicles/V/fuel/9/attachments" onChanged={onChanged} />)
    fireEvent.click(await screen.findByRole('button', { name: 'common:delete' }))
    await answerConfirm('cancel', 'serviceVisitAttachments.confirmDelete')
    apiDelete.mockRejectedValueOnce({ response: { status: 503 } })
    fireEvent.click(screen.getByRole('button', { name: 'common:delete' }))
    await answerConfirm('confirm', 'serviceVisitAttachments.confirmDelete')
    await waitFor(() => expect(apiDelete).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.getByRole('button', { name: 'common:delete' })).toBeEnabled())
    expect(onChanged).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'common:delete' }))
    await answerConfirm('confirm', 'serviceVisitAttachments.confirmDelete')
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1))
  })
})
