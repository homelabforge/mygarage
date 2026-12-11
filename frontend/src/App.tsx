import { Suspense } from 'react'
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'
import { ReactQueryDevtools } from '@tanstack/react-query-devtools'
import { ErrorBoundary } from './components/ErrorBoundary'
import { AuthProvider } from './contexts/AuthContext'
import { ThemeProvider } from './contexts/ThemeContext'
import { AccentProvider } from './contexts/AccentContext'
import ProtectedRoute from './components/ProtectedRoute'
import { useAuth } from './contexts/AuthContext'
import Layout from './components/Layout'
import InstallPrompt from './components/InstallPrompt'
import AppToaster from './components/AppToaster'
import StatusAnnouncer from './components/StatusAnnouncer'
import { ConfirmProvider } from './components/ui'
import { useLanguageSync } from './hooks/useLanguageSync'
import { useAccentSync } from './hooks/useAccentSync'
import { useThemeSync } from './hooks/useThemeSync'
import { useDateFormatSync } from './hooks/useDateFormatSync'
import { useDecimalSeparatorSync } from './hooks/useDecimalSeparatorSync'
import { basePath } from './utils/basePath'
import { lazyChunk } from './utils/chunkLoadError'
import { queryClient } from './lib/queryClient'

// Eager load login/register for instant access
import Login from './pages/Login'
import Register from './pages/Register'
import OIDCSuccess from './pages/OIDCSuccess'
import LinkAccount from './pages/LinkAccount'

// Lazy load all other pages for performance
const MobileQuickEntryGate = lazyChunk(() => import('./components/MobileQuickEntryGate'))
const QuickEntry = lazyChunk(() => import('./pages/QuickEntry'))
const Dashboard = lazyChunk(() => import('./pages/Dashboard'))
const AddressBook = lazyChunk(() => import('./pages/AddressBook'))
const Supplies = lazyChunk(() => import('./pages/Supplies'))
const Insurance = lazyChunk(() => import('./pages/Insurance'))
const POIFinder = lazyChunk(() => import('./pages/POIFinder'))
const Calendar = lazyChunk(() => import('./pages/Calendar'))
const VehicleDetail = lazyChunk(() => import('./pages/VehicleDetail'))
const WindowStickerTest = lazyChunk(() => import('./pages/WindowStickerTest'))
const Analytics = lazyChunk(() => import('./pages/Analytics'))
const GarageAnalytics = lazyChunk(() => import('./pages/GarageAnalytics'))
const Settings = lazyChunk(() => import('./pages/Settings'))
const About = lazyChunk(() => import('./pages/About'))

// Dev-only primitive gallery. `import.meta.env.DEV` is statically replaced at
// build time, so Rollup drops this chunk entirely from production bundles —
// while validate-reachability.ts, which reads import specifiers as text, still
// walks into it. That combination is what lets ALLOWLIST stay empty.
const UIGallery = import.meta.env.DEV
  ? lazyChunk(() => import('./components/ui/gallery/Gallery'))
  : null
// Loading component
const LoadingFallback = () => (
  <div className="flex items-center justify-center min-h-screen bg-garage-bg">
    <div className="text-garage-text-muted">Loading...</div>
  </div>
)

/** Syncs language + UI accent + theme + date format + decimal mark with the authenticated user's DB preferences. */
function PreferenceSyncProvider({ children }: { children: React.ReactNode }) {
  useLanguageSync()
  useAccentSync()
  useThemeSync()
  useDateFormatSync()
  useDecimalSeparatorSync()
  return <>{children}</>
}

function FamilyRedirect() {
  const { isAdmin } = useAuth()
  return <Navigate to={isAdmin ? '/settings' : '/'} replace />
}

function App() {
  return (
    <ErrorBoundary>
      <ThemeProvider>
        <AccentProvider>
        {/* Above AuthProvider: it reads public settings through this cache. */}
        <QueryClientProvider client={queryClient}>
        <AuthProvider>
          <PreferenceSyncProvider>
          <BrowserRouter basename={basePath() || undefined}>
            <ConfirmProvider>
            <Suspense fallback={<LoadingFallback />}>
              <Routes>
                {/* Public routes */}
                <Route path="/login" element={<Login />} />
                <Route path="/register" element={<Register />} />
                <Route path="/auth/oidc/success" element={<OIDCSuccess />} />
                <Route path="/auth/link-account" element={<LinkAccount />} />
                {UIGallery ? <Route path="/__ui" element={<UIGallery />} /> : null}

                {/* Protected routes */}
                <Route element={<ProtectedRoute />}>
                  {/* Quick Entry: protected but no Layout (mobile-optimized, minimal chrome) */}
                  <Route path="/quick-entry" element={<QuickEntry />} />

                  <Route path="/" element={<Layout />}>
                    <Route element={<MobileQuickEntryGate />}>
                      <Route index element={<Dashboard />} />
                    </Route>
                    <Route path="analytics" element={<GarageAnalytics />} />
                    <Route path="calendar" element={<Calendar />} />
                    <Route path="address-book" element={<AddressBook />} />
                    <Route path="supplies" element={<Supplies />} />
                    <Route path="insurance" element={<Insurance />} />
                    <Route path="poi-finder" element={<POIFinder />} />
                    {/* The old Shop Finder page; Find POI replaced it. Kept for bookmarks. */}
                    <Route path="shop-finder" element={<Navigate to="/poi-finder" replace />} />
                    <Route path="vin-demo" element={<Navigate to="/about" replace />} />
                    <Route path="vehicles/:vin" element={<VehicleDetail />} />
                    <Route path="vehicles/:vin/window-sticker-test" element={<WindowStickerTest />} />
                    <Route path="vehicles/:vin/analytics" element={<Analytics />} />
                    <Route path="settings" element={<Settings />} />
                    <Route path="about" element={<About />} />
                    <Route path="family" element={<FamilyRedirect />} />
                  </Route>
                </Route>
              </Routes>
            </Suspense>
            <InstallPrompt />
            <AppToaster />
            <StatusAnnouncer />
            </ConfirmProvider>
          </BrowserRouter>
          </PreferenceSyncProvider>
        </AuthProvider>
        <ReactQueryDevtools initialIsOpen={false} />
        </QueryClientProvider>
        </AccentProvider>
      </ThemeProvider>
    </ErrorBoundary>
  )
}

export default App
