import { useState, useEffect, useCallback } from 'react'
import { useTranslation } from 'react-i18next'
import { Download, Trash2, FileText, Image, AlertCircle } from 'lucide-react'
import { formatAPITimestamp } from '../utils/parseAPITimestamp'
import { useDateLocale } from '../hooks/useDateLocale'
import { toast } from 'sonner'
import api from '../services/api'
import { downloadExport } from '../utils/downloadExport'
import { getActionErrorMessage } from '../utils/httpErrorHandler'
import { apiRelative } from '../utils/basePath'
import { attachmentSize } from '../utils/attachmentFile'
import type { Attachment, AttachmentListResponse } from '../types/attachment'
import { Card, IconButton, EmptyState, Mono, useConfirm } from './ui'

interface RecordAttachmentListProps {
  /** The record's attachments route, relative to the api base. */
  listUrl: string
  refreshTrigger?: number
  /** Called after a delete lands, for anything that counts the record's files. */
  onChanged?: () => void
}

export default function RecordAttachmentList({
  listUrl,
  refreshTrigger,
  onChanged,
}: RecordAttachmentListProps) {
  const { t } = useTranslation('vehicles')
  const confirm = useConfirm()
  const dateLocale = useDateLocale()
  const [attachments, setAttachments] = useState<Attachment[]>([])
  const [loading, setLoading] = useState(true)
  // The failure itself, worded at render, so the fetch depends on the URL alone.
  const [loadFailure, setLoadFailure] = useState<{ err: unknown } | null>(null)
  const [deletingId, setDeletingId] = useState<number | null>(null)

  const fetchAttachments = useCallback(async () => {
    try {
      const response = await api.get<AttachmentListResponse>(listUrl)
      setAttachments(response.data.attachments ?? [])
      setLoadFailure(null)
    } catch (err) {
      setLoadFailure({ err })
    }
  }, [listUrl])

  useEffect(() => {
    setLoading(true)
    fetchAttachments().finally(() => setLoading(false))
  }, [fetchAttachments, refreshTrigger])

  const handleDelete = async (attachmentId: number): Promise<void> => {
    if (!(await confirm({ message: t('serviceVisitAttachments.confirmDelete'), confirmLabel: t('common:delete') }))) {
      return
    }

    setDeletingId(attachmentId)
    try {
      await api.delete(`/attachments/${attachmentId}`)
      onChanged?.()
      await fetchAttachments()
    } catch (err) {
      toast.error(getActionErrorMessage(err, t('serviceVisitAttachments.deleteAction')))
    } finally {
      setDeletingId(null)
    }
  }

  const handleDownload = async (attachment: Attachment) => {
    try {
      // Saved under the name it was uploaded with, whatever the server says.
      await downloadExport(apiRelative(attachment.download_url), attachment.file_name, { ignoreServerFilename: true })
    } catch (err) {
      toast.error(getActionErrorMessage(err, t('serviceVisitAttachments.downloadAction')))
    }
  }

  const getFileIcon = (fileType?: string | null) => {
    if (!fileType) return <FileText aria-hidden="true" className="w-4 h-4" />
    if (fileType.startsWith('image/')) return <Image aria-hidden="true" className="w-4 h-4" />
    return <FileText aria-hidden="true" className="w-4 h-4" />
  }

  if (loading) {
    return <div className="text-center py-4 text-text-mute text-sm">{t('serviceVisitAttachments.loading')}</div>
  }

  if (loadFailure) {
    return (
      <div className="flex items-start gap-2 p-3 bg-danger/10 border border-danger/20 rounded-md">
        <AlertCircle aria-hidden="true" className="w-4 h-4 text-danger flex-shrink-0 mt-0.5" />
        <p className="text-sm text-danger">{getActionErrorMessage(loadFailure.err, t('serviceVisitAttachments.loadAction'))}</p>
      </div>
    )
  }

  if (attachments.length === 0) {
    return <EmptyState size="sm" icon={FileText} title={t('serviceVisitAttachments.empty')} />
  }

  return (
    <div className="space-y-2">
      {attachments.map((attachment) => (
        <Card key={attachment.id} padding="sm">
          <div className="flex items-center justify-between gap-3">
            <div className="flex items-center gap-3 flex-1 min-w-0">
              <div className="text-text-mute">{getFileIcon(attachment.file_type)}</div>
              <div className="flex-1 min-w-0">
                <p className="text-sm font-medium text-text truncate">{attachment.file_name}</p>
                <Mono as="p" size="xs" tone="muted">
                  {attachmentSize(attachment.file_size, t)} • {formatAPITimestamp(attachment.uploaded_at, (d) => d.toLocaleDateString(dateLocale, { year: 'numeric', month: 'short', day: 'numeric' }))}
                </Mono>
              </div>
            </div>
            <div className="flex items-center gap-2">
              <IconButton
                icon={Download}
                label={t('serviceVisitAttachments.download')}
                variant="ghost"
                size="sm"
                onClick={() => handleDownload(attachment)}
              />
              <IconButton
                icon={Trash2}
                label={t('common:delete')}
                variant="danger"
                size="sm"
                disabled={deletingId === attachment.id}
                onClick={() => void handleDelete(attachment.id)}
              />
            </div>
          </div>
        </Card>
      ))}
    </div>
  )
}
