"""API routes for MyGarage."""

from app.routes.address_book import router as address_book_router
from app.routes.analytics import router as analytics_router
from app.routes.attachments import router as attachments_router
from app.routes.backup import router as backup_router
from app.routes.brakes import router as brakes_router
from app.routes.calendar import router as calendar_router
from app.routes.compliance import router as compliance_router
from app.routes.country_profiles import router as country_profiles_router
from app.routes.dashboard import router as dashboard_router
from app.routes.def_routes import router as def_router
from app.routes.documents import router as documents_router
from app.routes.export import router as export_router
from app.routes.external_vehicles import router as external_vehicles_router
from app.routes.financing import router as financing_router
from app.routes.fuel import router as fuel_router
from app.routes.fuel_prices import address_book_fuel_prices_router, fuel_prices_router
from app.routes.garage_assistant import router as garage_assistant_router
from app.routes.hours import router as hours_router
from app.routes.import_data import router as import_router
from app.routes.insurance import router as insurance_router
from app.routes.insurance import vehicle_insurance_router
from app.routes.maintenance import rules_router as maintenance_rules_router
from app.routes.maintenance import types_router as maintenance_types_router
from app.routes.notes import router as notes_router
from app.routes.notifications import router as notifications_router
from app.routes.odometer import router as odometer_router
from app.routes.photos import router as photos_router
from app.routes.recall import recalls_router
from app.routes.registration_certificate import router as registration_certificate_router
from app.routes.reminders import packs_router as reminder_packs_router
from app.routes.reminders import router as reminders_router
from app.routes.reports import router as reports_router
from app.routes.service_descriptions import router as service_descriptions_router
from app.routes.service_visits import router as service_visits_router
from app.routes.settings import router as settings_router
from app.routes.spot_rental import router as spot_rental_router
from app.routes.spot_rental_billing import router as spot_rental_billing_router
from app.routes.supplies import router as supplies_router
from app.routes.supplies import vehicle_supplies_router
from app.routes.tax import router as tax_router
from app.routes.tires import router as tires_router
from app.routes.toll import toll_tags_router, toll_transactions_router
from app.routes.vehicles import router as vehicles_router
from app.routes.vendors import router as vendors_router
from app.routes.vin import router as vin_router
from app.routes.warranty import router as warranty_router
from app.routes.window_sticker import router as window_sticker_router

__all__ = [
    "vin_router",
    "vehicles_router",
    "photos_router",
    "fuel_router",
    "garage_assistant_router",
    "odometer_router",
    "hours_router",
    "documents_router",
    "notes_router",
    "dashboard_router",
    "def_router",
    "external_vehicles_router",
    "export_router",
    "import_router",
    "financing_router",
    "analytics_router",
    "warranty_router",
    "insurance_router",
    "vehicle_insurance_router",
    "reports_router",
    "toll_tags_router",
    "toll_transactions_router",
    "recalls_router",
    "fuel_prices_router",
    "address_book_fuel_prices_router",
    "settings_router",
    "backup_router",
    "attachments_router",
    "tax_router",
    "tires_router",
    "brakes_router",
    "spot_rental_router",
    "spot_rental_billing_router",
    "address_book_router",
    "calendar_router",
    "window_sticker_router",
    "notifications_router",
    "vendors_router",
    "reminders_router",
    "maintenance_rules_router",
    "maintenance_types_router",
    "reminder_packs_router",
    "compliance_router",
    "registration_certificate_router",
    "country_profiles_router",
    "service_descriptions_router",
    "service_visits_router",
    "supplies_router",
    "vehicle_supplies_router",
]
