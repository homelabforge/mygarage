import { useState, useEffect, useRef, useCallback } from 'react'
import { useTranslation } from 'react-i18next'
import {
  Download,
  Upload,
  AlertCircle,
  CheckCircle,
  Database,
  HardDrive,
  Trash2,
  RefreshCw,
  FileJson,
  Archive,
} from 'lucide-react'
import api from '@/services/api'
import { getActionErrorMessage } from '@/utils/httpErrorHandler'
import { useConfirm } from '@/components/ui'
import { formatDateTime } from '@/utils/parseAPITimestamp'
import { useTimeFormat } from '@/hooks/useTimeFormat'
import { useAuth } from '@/contexts/AuthContext'
import { formatAtPrecision } from '@/utils/numberFormat'
import { toDisplayText } from '@/utils/decimalInput'

interface BackupFile {
  filename: string
  type: 'settings' | 'full'
  size_mb: number
  created: string
  is_safety: boolean
}

interface RestorePending {
  source_backup: string | null
  staged_at: string | null
}

interface BackupStats {
  database: {
    size_mb: number
    last_modified: string
    exists: boolean
    path?: string
    is_sqlite?: boolean
    database_engine?: string
  }
  settings_backups: {
    count: number
    total_size_mb: number
  }
  full_backups: {
    count: number
    total_size_mb: number
  }
  is_sqlite?: boolean
  database_engine?: string
  restore_pending?: RestorePending | null
}

function isPostgresBackupTarget(stats: BackupStats | null): boolean {
  if (!stats) return false
  if (typeof stats.is_sqlite === 'boolean') return !stats.is_sqlite
  if (typeof stats.database?.is_sqlite === 'boolean') return !stats.database.is_sqlite
  const engine = stats.database_engine || stats.database?.database_engine
  if (engine) return /postgres/i.test(engine)
  return stats.database?.path === 'PostgreSQL'
}

export default function SettingsBackupTab() {
  const { t } = useTranslation('settings')
  const confirm = useConfirm()
  const { refreshPublicSettings } = useAuth()
  const { timeFormat } = useTimeFormat()
  const [loading, setLoading] = useState(true)
  const [stats, setStats] = useState<BackupStats | null>(null)
  const [settingsBackups, setSettingsBackups] = useState<BackupFile[]>([])
  const [fullBackups, setFullBackups] = useState<BackupFile[]>([])
  const [creatingSettings, setCreatingSettings] = useState(false)
  const [creatingFull, setCreatingFull] = useState(false)
  const [message, setMessage] = useState<{ type: 'success' | 'error' | 'warning'; text: string } | null>(null)
  const settingsFileInputRef = useRef<HTMLInputElement>(null)
  const fullFileInputRef = useRef<HTMLInputElement>(null)

  const loadData = useCallback(async () => {
    setLoading(true)
    try {
      // Load stats
      const statsResponse = await api.get('/backup/stats')
      setStats(statsResponse.data)

      // Load backups
      const backupsResponse = await api.get('/backup/list?backup_type=all')
      const allBackups: BackupFile[] = backupsResponse.data.backups || []

      setSettingsBackups(allBackups.filter(b => b.type === 'settings'))
      setFullBackups(allBackups.filter(b => b.type === 'full'))
    } catch {
      setMessage({ type: 'error', text: t('backup.loadError') })
    } finally {
      setLoading(false)
    }
  }, [t])

  useEffect(() => {
    loadData()
  }, [loadData])

  const handleCreateSettingsBackup = async () => {
    setCreatingSettings(true)
    setMessage(null)

    try {
      const response = await api.post('/backup/create')
      setMessage({ type: 'success', text: response.data.message || t('backupTab.createSettingsSuccess') })
      await loadData()
    } catch (err: unknown) {
      setMessage({ type: 'error', text: getActionErrorMessage(err, t('backupTab.createSettingsAction')) })
    } finally {
      setCreatingSettings(false)
    }
  }

  const handleCreateFullBackup = async () => {
    setCreatingFull(true)
    setMessage(null)

    try {
      const response = await api.post('/backup/create-full')
      setMessage({ type: 'success', text: response.data.message || t('backupTab.createFullSuccess') })
      await loadData()
    } catch (err: unknown) {
      setMessage({ type: 'error', text: getActionErrorMessage(err, t('backupTab.createFullAction')) })
    } finally {
      setCreatingFull(false)
    }
  }

  const handleDownload = (filename: string) => {
    // Use direct browser download instead of loading into memory via AJAX
    // This provides proper progress indication and doesn't consume browser memory
    const baseUrl = api.defaults.baseURL || ''
    const downloadUrl = `${baseUrl}/backup/download/${encodeURIComponent(filename)}`

    // Create a temporary link and trigger native browser download
    const a = document.createElement('a')
    a.href = downloadUrl
    a.download = filename
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
  }

  const handleRestore = async (filename: string, isFullBackup: boolean): Promise<void> => {
    if (isFullBackup && isPostgresBackupTarget(stats)) {
      setMessage({ type: 'warning', text: t('backupTab.postgresRestoreMessage') })
      return
    }

    const confirmMessage = isFullBackup
      ? t('backupTab.confirmRestoreFull')
      : t('backupTab.confirmRestoreSettings')

    if (!(await confirm({ message: confirmMessage, confirmLabel: t('common:restore'), tone: 'default' }))) {
      return
    }

    setMessage(null)

    try {
      const response = await api.post(`/backup/restore/${filename}`)
      setMessage({
        type: 'success',
        text: response.data.message + (response.data.warning ? ` ${response.data.warning}` : '')
      })

      await loadData()

      if (isFullBackup) {
        // Staged, not applied: nothing the browser reads changes until the restart.
        setMessage({
          type: 'warning',
          text: t('backupTab.fullRestoreStaged')
        })
      } else {
        // A restored settings file can carry a different timezone row; update
        // the browser stores (household zone, unit defaults) right away.
        await refreshPublicSettings()
      }
    } catch (err: unknown) {
      // A preflight refusal's 503 detail names the fix; the helper keeps it.
      setMessage({ type: 'error', text: getActionErrorMessage(err, t('backupTab.restoreAction')) })
      // A refused full restore can have dropped an earlier staging (a bad archive is found after the discard).
      await loadData()
    }
  }

  const handleCancelRestore = async () => {
    setMessage(null)
    try {
      await api.delete('/backup/restore/pending')
      setMessage({ type: 'success', text: t('backupTab.cancelRestoreSuccess') })
    } catch (err: unknown) {
      setMessage({ type: 'error', text: getActionErrorMessage(err, t('backupTab.cancelRestoreAction')) })
    }
    // Either way: a 404 means this tab was stale (cancelled elsewhere, or applied by a restart).
    await loadData()
  }

  const handleDelete = async (filename: string): Promise<void> => {
    if (!(await confirm({ message: t('backupTab.confirmDelete', { filename }), confirmLabel: t('common:delete') }))) {
      return
    }

    try {
      await api.delete(`/backup/${filename}`)
      setMessage({ type: 'success', text: t('backupTab.deleteSuccess', { filename }) })
      await loadData()
    } catch (err: unknown) {
      setMessage({ type: 'error', text: getActionErrorMessage(err, t('backupTab.deleteAction')) })
    }
  }

  const handleUpload = async (file: File) => {
    const formData = new FormData()
    formData.append('file', file)

    try {
      const response = await api.post('/backup/upload', formData, {
        headers: {
          'Content-Type': 'multipart/form-data',
        },
      })
      setMessage({ type: 'success', text: response.data.message || t('backupTab.uploadSuccess') })
      await loadData()
    } catch (err: unknown) {
      setMessage({ type: 'error', text: getActionErrorMessage(err, t('backupTab.uploadAction')) })
    } finally {
      if (settingsFileInputRef.current) settingsFileInputRef.current.value = ''
      if (fullFileInputRef.current) fullFileInputRef.current.value = ''
    }
  }

  const formatDate = (dateString: string): string => {
    return formatDateTime(dateString, timeFormat, { seconds: true })
  }

  const formatSize = (sizeMb: number) => {
    if (sizeMb < 1) {
      return `${formatAtPrecision(sizeMb * 1024, 1)} KB`
    }
    return `${formatAtPrecision(sizeMb, 2)} MB`
  }

  const postgresRestoreDisabled = isPostgresBackupTarget(stats)

  // The restore-pending notice's lines, shared by the banner and its status
  // region so the two can't drift.
  const pending = stats?.restore_pending
  const pendingNotice = pending
    ? {
        title: t('backupTab.restorePendingTitle'),
        source: pending.source_backup ?? t('backupTab.restorePendingUnreadable'),
        staged: pending.staged_at
          ? t('backupTab.restorePendingBody', { stagedAt: formatDate(pending.staged_at) })
          : null,
      }
    : null
  // Reads out the restore-pending notice. Every reload swaps the tab for its
  // loading screen, so this sits outside the swap: it's already there when the
  // notice's text arrives, whether on load or after a restore is staged.
  const withPendingStatus = (body: React.ReactElement): React.ReactElement => (
    <>
      <div role="status" className="sr-only">
        {pendingNotice && (
          <>
            <p>{pendingNotice.title}</p>
            <p>{pendingNotice.source}</p>
            {pendingNotice.staged && <p>{pendingNotice.staged}</p>}
          </>
        )}
      </div>
      {body}
    </>
  )

  if (loading) {
    return withPendingStatus(
      <div className="flex justify-center items-center min-h-[200px]">
        <div className="text-garage-text-muted">{t('backup.loading')}</div>
      </div>
    )
  }

  return withPendingStatus(
    <div className="space-y-6">
      {/* Success/Error Messages */}
      {message && (
        <div
          className={`p-4 rounded-lg border flex items-start gap-2 ${
            message.type === 'success'
              ? 'bg-success-500/10 border-success-500 text-success-500'
              : message.type === 'warning'
              ? 'bg-warning-500/10 border-warning-500 text-warning-500'
              : 'bg-danger-500/10 border-danger-500 text-danger-500'
          }`}
        >
          {message.type === 'success' ? (
            <CheckCircle className="w-5 h-5 mt-0.5" />
          ) : (
            <AlertCircle className="w-5 h-5 mt-0.5" />
          )}
          <div className="flex-1">{message.text}</div>
          <button
            onClick={() => setMessage(null)}
            className="text-current opacity-60 hover:opacity-100"
          >
            ×
          </button>
        </div>
      )}

      {pendingNotice && (
        <div data-testid="restore-pending-notice" className="bg-warning-500/10 border border-warning-500 rounded-lg p-4">
          <div className="flex items-start gap-3">
            <AlertCircle className="w-5 h-5 text-warning-500 mt-0.5" />
            <div className="flex-1">
              <h3 className="text-sm font-medium text-warning-500 mb-1">{pendingNotice.title}</h3>
              <p className="text-sm font-mono text-garage-text">{pendingNotice.source}</p>
              {pendingNotice.staged && <p className="text-sm text-garage-text-muted">{pendingNotice.staged}</p>}
            </div>
            <button onClick={handleCancelRestore} className="btn btn-secondary rounded-lg">
              {t('backupTab.cancelRestore')}
            </button>
          </div>
        </div>
      )}

      {/* Backup Sections Grid */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* ========== SECTION 1: SETTINGS BACKUP ========== */}
        <div className="bg-garage-surface rounded-lg border border-garage-border p-6">
        <div className="flex items-start gap-3 mb-6">
          <FileJson className="w-6 h-6 text-(--accent-fg) mt-1" />
          <div className="flex-1">
            <h2 className="text-xl font-semibold text-garage-text mb-2">{t('backup.settingsBackup')}</h2>
            <p className="text-sm text-garage-text-muted">
              {t('backup.settingsBackupDesc')}
            </p>
          </div>
        </div>

        {/* Database Statistics */}
        {stats && (
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4 mb-6">
            <div className="bg-garage-bg rounded-lg p-4 border border-garage-border">
              <div className="flex items-center gap-2 text-garage-text-muted mb-2">
                <Database className="w-4 h-4" />
                <span className="text-sm font-medium">{t('backup.databaseSize')}</span>
              </div>
              <p className="text-2xl font-bold text-(--accent-fg)">{toDisplayText(stats.database.size_mb)} MB</p>
            </div>
            <div className="bg-garage-bg rounded-lg p-4 border border-garage-border">
              <div className="flex items-center gap-2 text-garage-text-muted mb-2">
                <FileJson className="w-4 h-4" />
                <span className="text-sm font-medium">{t('backup.settingsBackups')}</span>
              </div>
              <p className="text-2xl font-bold text-(--accent-fg)">{stats.settings_backups.count}</p>
              <p className="text-xs text-garage-text-muted mt-1">
                {t('backupTab.totalSize', { size: formatSize(stats.settings_backups.total_size_mb) })}
              </p>
            </div>
            <div className="bg-garage-bg rounded-lg p-4 border border-garage-border">
              <div className="flex items-center gap-2 text-garage-text-muted mb-2">
                <Database className="w-4 h-4" />
                <span className="text-sm font-medium">{t('backup.lastModified')}</span>
              </div>
              <p className="text-sm font-bold text-(--accent-fg)">
                {stats.database.last_modified ? formatDate(stats.database.last_modified) : t('backup.never')}
              </p>
            </div>
          </div>
        )}

        {/* Create Settings Backup */}
        <div className="flex gap-3 mb-6">
          <button
            onClick={handleCreateSettingsBackup}
            disabled={creatingSettings}
            className="flex items-center gap-2 px-4 py-2 btn btn-primary rounded-lg transition-colors disabled:opacity-50"
          >
            <Download size={16} />
            {creatingSettings ? t('backup.creatingBackup') : t('backup.createSettingsBackup')}
          </button>
          <button
            onClick={() => settingsFileInputRef.current?.click()}
            className="flex items-center gap-2 btn btn-primary rounded-lg transition-colors"
          >
            <Upload size={16} />
            {t('backup.uploadSettingsBackup')}
          </button>
          <input
            ref={settingsFileInputRef}
            type="file"
            accept=".json"
            onChange={(e) => e.target.files?.[0] && handleUpload(e.target.files[0])}
            className="hidden"
          />
        </div>

        {/* Settings Backup Files Table */}
        {settingsBackups.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="bg-garage-bg border-b border-garage-border">
                <tr>
                  <th className="text-left p-3 text-garage-text font-medium">{t('backup.filename')}</th>
                  <th className="text-left p-3 text-garage-text font-medium">{t('backup.size')}</th>
                  <th className="text-left p-3 text-garage-text font-medium">{t('backup.created')}</th>
                  <th className="text-right p-3 text-garage-text font-medium">{t('backup.actions')}</th>
                </tr>
              </thead>
              <tbody>
                {settingsBackups.map((backup) => (
                  <tr key={backup.filename} className="border-b border-garage-border hover:bg-garage-bg">
                    <td className="p-3 text-garage-text font-mono text-xs">
                      {backup.filename}
                      {backup.is_safety && (
                        <span className="ml-2 px-2 py-0.5 text-xs bg-warning-500/20 text-warning-500 rounded">
                          {t('backupTab.safetyBadge')}
                        </span>
                      )}
                    </td>
                    <td className="p-3 text-garage-text-muted">{formatSize(backup.size_mb)}</td>
                    <td className="p-3 text-garage-text-muted">{formatDate(backup.created)}</td>
                    <td className="p-3 text-right">
                      <div className="flex justify-end gap-2">
                        <button
                          onClick={() => handleDownload(backup.filename)}
                          className="p-1 text-(--accent-fg) hover:bg-primary/10 rounded"
                          title={t('backup.download')}
                        >
                          <Download size={16} />
                        </button>
                        <button
                          onClick={() => void handleRestore(backup.filename, false)}
                          className="p-1 text-success-500 hover:bg-success-500/10 rounded"
                          title={t('backup.restore')}
                        >
                          <RefreshCw size={16} />
                        </button>
                        {!backup.is_safety && (
                          <button
                            onClick={() => void handleDelete(backup.filename)}
                            className="p-1 text-danger-500 hover:bg-danger-500/10 rounded"
                            title={t('common:delete')}
                          >
                            <Trash2 size={16} />
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="text-center py-8 text-garage-text-muted">
            {t('backup.noSettingsBackups')}
          </div>
        )}
        </div>

        {/* ========== SECTION 2: FULL DATA BACKUP ========== */}
        <div className="bg-garage-surface rounded-lg border border-garage-border p-6">
        <div className="flex items-start gap-3 mb-6">
          <Archive className="w-6 h-6 text-warning-500 mt-1" />
          <div className="flex-1">
            <h2 className="text-xl font-semibold text-garage-text mb-2">{t('backup.fullDataBackup')}</h2>
            <p className="text-sm text-garage-text-muted">
              {t('backup.fullDataBackupDesc')}
            </p>
          </div>
        </div>

        {/* Full Backup Statistics */}
        {stats && (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-6">
            <div className="bg-garage-bg rounded-lg p-4 border border-garage-border">
              <div className="flex items-center gap-2 text-garage-text-muted mb-2">
                <Archive className="w-4 h-4" />
                <span className="text-sm font-medium">{t('backup.fullBackups')}</span>
              </div>
              <p className="text-2xl font-bold text-warning-500">{stats.full_backups.count}</p>
              <p className="text-xs text-garage-text-muted mt-1">
                {t('backupTab.totalSize', { size: formatSize(stats.full_backups.total_size_mb) })}
              </p>
            </div>
            <div className="bg-garage-bg rounded-lg p-4 border border-garage-border">
              <div className="flex items-center gap-2 text-garage-text-muted mb-2">
                <HardDrive className="w-4 h-4" />
                <span className="text-sm font-medium">{t('backup.dataIncluded')}</span>
              </div>
              <p className="text-sm text-garage-text">
                {t('backupTab.dataIncludedList')}
              </p>
            </div>
          </div>
        )}

        {/* Warning */}
        <div className="bg-warning-500/10 border border-warning-500 rounded-lg p-4 mb-6">
          <div className="flex items-start gap-2">
            <AlertCircle className="w-5 h-5 text-warning-500 mt-0.5" />
            <div>
              <h3 className="text-sm font-medium text-warning-500 mb-1">{t('backup.importantInfo')}:</h3>
              <ul className="text-sm text-warning-500/90 space-y-1">
                <li>• {t('backupTab.infoIncludesEverything')}</li>
                <li>• {t('backupTab.infoSizeDepends')}</li>
                <li>• {t('backupTab.infoRestoreOverwrites')}</li>
                <li>• {t('backupTab.infoSafetyBackup')}</li>
                <li>• {t('backupTab.infoRestartFinishesRestore')}</li>
              </ul>
            </div>
          </div>
        </div>

        {postgresRestoreDisabled && (
          <div className="bg-info/10 border border-info/40 rounded-lg p-4 mb-6">
            <div className="flex items-start gap-2">
              <AlertCircle className="w-5 h-5 text-info mt-0.5" />
              <div>
                <h3 className="text-sm font-medium text-info mb-1">{t('backupTab.postgresRestoreTitle')}</h3>
                <p className="text-sm text-garage-text-muted">{t('backupTab.postgresRestoreMessage')}</p>
                <p className="text-sm text-garage-text-muted mt-2">{t('backupTab.postgresRestoreOldDump')}</p>
              </div>
            </div>
          </div>
        )}

        {/* Create Full Backup */}
        <div className="flex gap-3 mb-6">
          <button
            onClick={handleCreateFullBackup}
            disabled={creatingFull}
            className="flex items-center gap-2 px-4 py-2 btn bg-warning-600 hover:bg-warning-700 text-white rounded-lg transition-colors disabled:opacity-50"
          >
            <Archive size={16} />
            {creatingFull ? t('backup.creatingFullBackup') : t('backup.createFullBackup')}
          </button>
          <button
            onClick={() => fullFileInputRef.current?.click()}
            className="flex items-center gap-2 btn btn-primary rounded-lg transition-colors"
          >
            <Upload size={16} />
            {t('backup.uploadFullBackup')}
          </button>
          <input
            ref={fullFileInputRef}
            type="file"
            accept=".tar.gz"
            onChange={(e) => e.target.files?.[0] && handleUpload(e.target.files[0])}
            className="hidden"
          />
        </div>

        {/* Full Backup Files Table */}
        {fullBackups.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="bg-garage-bg border-b border-garage-border">
                <tr>
                  <th className="text-left p-3 text-garage-text font-medium">{t('backup.filename')}</th>
                  <th className="text-left p-3 text-garage-text font-medium">{t('backup.size')}</th>
                  <th className="text-left p-3 text-garage-text font-medium">{t('backup.created')}</th>
                  <th className="text-right p-3 text-garage-text font-medium">{t('backup.actions')}</th>
                </tr>
              </thead>
              <tbody>
                {fullBackups.map((backup) => (
                  <tr key={backup.filename} className="border-b border-garage-border hover:bg-garage-bg">
                    <td className="p-3 text-garage-text font-mono text-xs">
                      {backup.filename}
                      {backup.is_safety && (
                        <span className="ml-2 px-2 py-0.5 text-xs bg-warning-500/20 text-warning-500 rounded">
                          {t('backupTab.safetyBadge')}
                        </span>
                      )}
                    </td>
                    <td className="p-3 text-garage-text-muted">{formatSize(backup.size_mb)}</td>
                    <td className="p-3 text-garage-text-muted">{formatDate(backup.created)}</td>
                    <td className="p-3 text-right">
                      <div className="flex justify-end gap-2">
                        <button
                          onClick={() => handleDownload(backup.filename)}
                          className="p-1 text-(--accent-fg) hover:bg-primary/10 rounded"
                          title={t('backup.download')}
                        >
                          <Download size={16} />
                        </button>
                        <button
                          onClick={() => void handleRestore(backup.filename, true)}
                          disabled={postgresRestoreDisabled}
                          className="p-1 text-danger-500 hover:bg-danger-500/10 rounded disabled:opacity-40 disabled:cursor-not-allowed disabled:hover:bg-transparent"
                          title={
                            postgresRestoreDisabled
                              ? t('backupTab.postgresRestoreMessage')
                              : t('backup.restoreOverwrite')
                          }
                        >
                          <RefreshCw size={16} />
                        </button>
                        {!backup.is_safety && (
                          <button
                            onClick={() => void handleDelete(backup.filename)}
                            className="p-1 text-danger-500 hover:bg-danger-500/10 rounded"
                            title={t('common:delete')}
                          >
                            <Trash2 size={16} />
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="text-center py-8 text-garage-text-muted">
            {t('backup.noFullBackups')}
          </div>
        )}
        </div>
      </div>
    </div>
  )
}
