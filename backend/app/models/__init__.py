"""Database models for MyGarage."""

from app.models.address_book import AddressBookEntry
from app.models.attachment import Attachment
from app.models.audit_log import AuditLog
from app.models.auth_challenge import AuthChallenge
from app.models.auth_revocation import AuthRevocationGeneration
from app.models.auth_session import AuthSession
from app.models.brake import BrakeAxle, BrakeJob, BrakeMeasurement, BrakeReminderMark
from app.models.csrf_token import CSRFToken
from app.models.def_record import DEFRecord
from app.models.document import Document
from app.models.drive_session import DriveSession
from app.models.dtc_definition import DTCDefinition
from app.models.external_vehicle import ExternalVehicle
from app.models.financing import FinancingRecord
from app.models.fuel import FuelRecord, FuelRecordLine
from app.models.hours import HoursRecord
from app.models.insurance import (
    InsuranceCoverage,
    InsurancePolicy,
    InsurancePolicyField,
    InsurancePolicyVehicle,
)
from app.models.livelink_device import LiveLinkDevice
from app.models.livelink_device_unit import LiveLinkDeviceUnit
from app.models.livelink_firmware_cache import LiveLinkFirmwareCache
from app.models.livelink_parameter import LiveLinkParameter
from app.models.livelink_topic_map import LiveLinkTopicMap
from app.models.location_point import LocationPoint
from app.models.maintenance_rule import MaintenanceRule
from app.models.note import Note
from app.models.odometer import OdometerRecord
from app.models.oidc_pending_link import OIDCPendingLink
from app.models.oidc_state import OIDCState
from app.models.photo import VehiclePhoto
from app.models.recall import Recall
from app.models.reminder import Reminder
from app.models.reminder_pack import ReminderPack, ReminderPackItemRow
from app.models.sd_log_ingest_state import SdLogIngestState
from app.models.service_line_item import ServiceLineItem
from app.models.service_visit import ServiceVisit
from app.models.settings import Setting
from app.models.spot_rental import SpotRental
from app.models.spot_rental_billing import SpotRentalBilling
from app.models.supply import Supply, SupplyPurchase, SupplyUsage
from app.models.tax import TaxRecord
from app.models.tire import Tire, TireReading
from app.models.toll import TollTag, TollTransaction
from app.models.two_factor import UserRecoveryCode, UserTwoFactor
from app.models.user import User
from app.models.vehicle import TrailerDetails, Vehicle
from app.models.vehicle_dtc import VehicleDTC
from app.models.vehicle_share import VehicleShare
from app.models.vehicle_telemetry import (
    TelemetryDailySummary,
    VehicleTelemetry,
    VehicleTelemetryLatest,
)
from app.models.vehicle_transfer import VehicleTransfer
from app.models.vendor import Vendor
from app.models.warranty import WarrantyRecord
from app.models.widget_api_key import WidgetApiKey

__all__ = [
    # Vehicles
    "Vehicle",
    "TrailerDetails",
    # Maintenance & Records
    "DEFRecord",
    "SpotRental",
    "SpotRentalBilling",
    "FuelRecord",
    "FuelRecordLine",
    "HoursRecord",
    "OdometerRecord",
    "TaxRecord",
    "FinancingRecord",
    "Note",
    "Recall",
    "Attachment",
    "VehiclePhoto",
    "Document",
    "WarrantyRecord",
    "InsuranceCoverage",
    "InsurancePolicy",
    "InsurancePolicyField",
    "InsurancePolicyVehicle",
    "Supply",
    "SupplyPurchase",
    "SupplyUsage",
    "Tire",
    "TireReading",
    "BrakeAxle",
    "BrakeJob",
    "BrakeMeasurement",
    "BrakeReminderMark",
    # LiveLink (Telemetry)
    "LiveLinkDevice",
    "LiveLinkDeviceUnit",
    "LiveLinkParameter",
    "LiveLinkTopicMap",
    "LiveLinkFirmwareCache",
    "VehicleTelemetry",
    "VehicleTelemetryLatest",
    "TelemetryDailySummary",
    "VehicleDTC",
    "DTCDefinition",
    "DriveSession",
    "SdLogIngestState",
    "LocationPoint",
    # Family Multi-User
    "VehicleShare",
    "VehicleTransfer",
    "ExternalVehicle",
    # System
    "Setting",
    "AddressBookEntry",
    "CSRFToken",
    "OIDCState",
    "Vendor",
    "Reminder",
    "MaintenanceRule",
    "ReminderPack",
    "ReminderPackItemRow",
    "ServiceVisit",
    "ServiceLineItem",
    # Integrations
    "WidgetApiKey",
    # Authentication
    "AuthSession",
    "AuthChallenge",
    "AuthRevocationGeneration",
    "UserTwoFactor",
    "UserRecoveryCode",
    # Previously missing from the registry
    "AuditLog",
    "OIDCPendingLink",
    "TollTag",
    "TollTransaction",
    "User",
]
