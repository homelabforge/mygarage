import { useId, useState, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import { Upload, X, AlertCircle } from 'lucide-react'
import api from '../services/api'
import { ATTACHMENT_ACCEPT, attachmentProblem, normalizedAttachment } from '../utils/attachmentFile'
import { uploadMaxBytes, uploadMaxMb } from '../utils/uploadLimits'
import { usePublicSettings } from '@/hooks/queries/usePublicSettings'
import { getActionErrorMessage } from '../utils/httpErrorHandler'
import { Button, IconButton } from './ui'

interface RecordAttachmentUploadProps {
  /** The record's attachments route, relative to the api base. */
  uploadUrl: string
  onUploadSuccess: () => void
  /** Called after an upload lands, for anything that counts the record's files. */
  onChanged?: () => void
}

export default function RecordAttachmentUpload({
  uploadUrl,
  onUploadSuccess,
  onChanged,
}: RecordAttachmentUploadProps) {
  const { t } = useTranslation('vehicles')
  const publicSettings = usePublicSettings()
  const size = uploadMaxMb(publicSettings)
  const inputId = useId()
  const [uploading, setUploading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [selectedFile, setSelectedFile] = useState<File | null>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)

  const handleFileSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (!file) return

    const validationError = attachmentProblem(file, t, uploadMaxBytes(publicSettings))
    if (validationError) {
      setError(validationError)
      setSelectedFile(null)
      return
    }

    setError(null)
    setSelectedFile(normalizedAttachment(file))
  }

  const handleUpload = async () => {
    if (!selectedFile) return

    setUploading(true)
    setError(null)

    try {
      const formData = new FormData()
      formData.append('file', selectedFile)

      await api.post(uploadUrl, formData, {
        headers: {
          'Content-Type': 'multipart/form-data',
        },
      })

      // Reset state
      setSelectedFile(null)
      if (fileInputRef.current) {
        fileInputRef.current.value = ''
      }

      // Notify parent
      onUploadSuccess()
      onChanged?.()
    } catch (err) {
      setError(getActionErrorMessage(err, t('serviceVisitAttachmentUpload.uploadAction')))
    } finally {
      setUploading(false)
    }
  }

  const handleCancel = () => {
    setSelectedFile(null)
    setError(null)
    if (fileInputRef.current) {
      fileInputRef.current.value = ''
    }
  }

  return (
    <div className="space-y-3">
      <div>
        <label className="mb-2 block text-sm font-medium text-text">{t('serviceVisitAttachmentUpload.title')}</label>
        <div className="flex items-center gap-2">
          <input
            ref={fileInputRef}
            type="file"
            accept={ATTACHMENT_ACCEPT}
            onChange={handleFileSelect}
            className="hidden"
            id={inputId}
          />
          <label
            htmlFor={inputId}
            className="ui-motion flex flex-1 cursor-pointer items-center gap-2 rounded-control border border-border bg-surface-2 px-4 py-2 text-text hover:border-(--accent-line)"
          >
            <Upload aria-hidden="true" className="w-4 h-4" />
            <span className="text-sm">
              {selectedFile
                ? selectedFile.name
                : size === null
                  ? t('serviceVisitAttachmentUpload.chooseFileNoSize')
                  : t('serviceVisitAttachmentUpload.chooseFile', { size })}
            </span>
          </label>
          {selectedFile && (
            <>
              <Button variant="primary" onClick={handleUpload} loading={uploading}>
                {t('serviceVisitAttachmentUpload.upload')}
              </Button>
              <IconButton
                icon={X}
                label={t('serviceVisitAttachmentUpload.cancel')}
                variant="ghost"
                onClick={handleCancel}
                disabled={uploading}
              />
            </>
          )}
        </div>
        <p className="mt-1 text-xs text-text-mute">
          {size === null
            ? t('serviceVisitAttachmentUpload.supportedFormatsNoSize')
            : t('serviceVisitAttachmentUpload.supportedFormats', { size })}
        </p>
      </div>

      {error && (
        <div className="flex items-start gap-2 p-3 bg-danger/10 border border-danger/20 rounded-md">
          <AlertCircle aria-hidden="true" className="w-4 h-4 text-danger flex-shrink-0 mt-0.5" />
          <p className="text-sm text-danger">{error}</p>
        </div>
      )}
    </div>
  )
}
