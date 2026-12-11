/**
 * i18next initialization — single source of truth for language configuration.
 *
 * English is bundled inline (zero network request for default language).
 * Non-English loaded lazily via i18next-http-backend with cache-busting.
 */
import i18n from 'i18next'
import { setActiveLocale } from './constants/i18n'
import { initReactI18next } from 'react-i18next'
import LanguageDetector from 'i18next-browser-languagedetector'
import HttpBackend from 'i18next-http-backend'
import { withBase } from './utils/basePath'
import { numberFormatter } from './i18nNumberFormatter'

// Canonical English translations — bundled at build time via Vite import
import { EN_RESOURCES, NAMESPACES } from './locales/enResources'

declare const APP_VERSION: string

i18n
  .use(HttpBackend)
  .use(LanguageDetector)
  .use(initReactI18next)
  .use(numberFormatter)
  .init({
    // Bundled English — no network request needed
    resources: { en: EN_RESOURCES },

    // currentOnly keeps explicitly-supported region tags (pt-BR) while base-tag
    // browsers (e.g. pl-PL) still resolve to their base (pl) via supportedLngs,
    // so no region-suffixed locale files are ever requested.
    load: 'currentOnly',
    supportedLngs: ['en', 'fr', 'pl', 'uk', 'ru', 'pt-BR', 'de', 'ms', 'it'],
    fallbackLng: 'en',
    defaultNS: 'common',
    ns: NAMESPACES,

    // Detection: localStorage first, then browser language
    detection: {
      order: ['localStorage', 'navigator'],
      lookupLocalStorage: 'i18nextLng',
      caches: ['localStorage'],
    },

    // Non-English: load via HTTP with cache-busting version
    backend: {
      loadPath: withBase(`/locales/{{lng}}/{{ns}}.json?v=${typeof APP_VERSION !== 'undefined' ? APP_VERSION : '0'}`),
    },

    // Only use backend for non-English (English is bundled inline)
    partialBundledLanguages: true,

    react: {
      useSuspense: true,
    },

    interpolation: {
      escapeValue: false, // React already escapes
      // Every {{value}} goes through numberFormatter, not just {{x, number}},
      // so a raw decimal gets the reader's mark too (#332).
      alwaysFormat: true,
    },
  })

// Keep the Intl locale used by non-React formatters in step with the language.
setActiveLocale(i18n.language)
i18n.on('languageChanged', (lng) => setActiveLocale(lng))

export default i18n
