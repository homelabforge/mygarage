"""Pydantic schemas for Service Visit operations."""

from __future__ import annotations

from datetime import date as date_type
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    Field,
    field_validator,
    model_validator,
)

from app.constants.service_vocab import InspectionResult, InspectionSeverity, ServiceCategory
from app.schemas._figures import to_stored_tenth
from app.schemas._money import OptionalMoney
from app.schemas._nullability import reject_null
from app.schemas.maintenance import validate_maintenance_type
from app.schemas.reminder import ReminderCreate  # noqa: F401 (used in type annotations)
from app.schemas.supply import SupplyUsageInput, SupplyUsageResponse
from app.utils.lenient_vocab import LenientVocab, lenient_reader

# The visit's own rules, shown as is in the form's banner, so plain words only.
LINE_ITEMS_MIXED_UP = "The line items got mixed up. Close the form and try again"
REPAIR_INSPECTION_MISSING = "A repair is linked to an inspection that isn't on this visit"
REPAIR_OF_ITSELF = "A line item can't be the repair for its own inspection"

# A line item's category has no CHECK (the visit's does), so its response reads
# an unknown one as null instead of 500ing the visit.
LenientServiceCategory = Annotated[
    ServiceCategory | None, BeforeValidator(lenient_reader(ServiceCategory)), LenientVocab(None)
]

#: The visit's free-text paperwork refs.
_REF_FIELDS = ("insurance_claim_number", "invoice_number", "po_number", "work_order_number")


def _blank_ref_is_none(value: object) -> object:
    """Strip a ref; blank or whitespace-only is no ref.

    Runs before max_length, so padding can't push a ref over 50. On Create and
    Update only, so a stored ref still reads back as it was saved.
    """
    if not isinstance(value, str):
        return value
    return value.strip() or None


def _strip_description(value: object) -> object:
    """Trim a line item description, so "Recall " saves as "Recall".

    Runs before min_length, so whitespace-only is refused, and before
    max_length, so padding can't push it over 200.
    """
    return value.strip() if isinstance(value, str) else value


#: Each flag and the optional link it allows. The visit writers share it.
FLAGGED_LINKS = (("is_recall", "recall_id"), ("is_warranty", "warranty_id"))

# What a link without its flag says, in words a person reads.
LINK_NEEDS_FLAG = {
    "recall_id": "A recall link needs the line item marked as a recall",
    "warranty_id": "A warranty link needs the line item marked as warranty work",
}


def _require_link_flags(item: BaseModel, flags_sent: set[str] | None) -> None:
    """A recall or warranty link needs its flag on.

    `flags_sent` is None when an omitted flag means false. Otherwise only a
    flag the request sent counts, since an omitted one keeps the stored value.
    """
    for flag, link in FLAGGED_LINKS:
        if getattr(item, link) is None or getattr(item, flag):
            continue
        if flags_sent is None or flag in flags_sent:
            raise ValueError(LINK_NEEDS_FLAG[link])


class LinkedRecall(BaseModel):
    """The recall a line item links, enough to label its chip."""

    id: int
    campaign: str | None = Field(
        default=None, description="NHTSA campaign number, else the provider's own identifier"
    )
    component: str | None = Field(default=None, description="Component the recall covers")


class LinkedWarranty(BaseModel):
    """The warranty a line item links, enough to label its chip."""

    id: int
    warranty_type: str = Field(..., description="Type of warranty coverage")
    provider: str | None = Field(default=None, description="Warranty provider name")


class ServiceLineItemBase(BaseModel):
    """Base service line item schema."""

    description: str = Field(..., description="Service description", min_length=1, max_length=200)
    category: ServiceCategory | None = Field(default=None, description="Service category")
    maintenance_type: str | None = Field(
        default=None,
        description=(
            "Canonical maintenance type code; classified from the description when omitted"
        ),
        max_length=50,
    )
    cost: OptionalMoney = Field(default=None, description="Cost for this line item")
    notes: str | None = Field(default=None, description="Additional notes", max_length=5000)
    is_inspection: bool = Field(default=False, description="Is this an inspection item")
    inspection_result: InspectionResult | None = Field(
        default=None, description="Inspection result (if inspection)"
    )
    inspection_severity: InspectionSeverity | None = Field(
        default=None, description="Inspection severity (if inspection)"
    )
    triggered_by_inspection_id: int | None = Field(
        default=None, description="ID of inspection that triggered this repair"
    )
    is_recall: bool = Field(default=False, description="Is this recall work")
    recall_id: int | None = Field(
        default=None,
        description="The recall this item fixed, when it's in MyGarage (needs is_recall)",
    )
    is_warranty: bool = Field(default=False, description="Is this warranty work")
    warranty_id: int | None = Field(
        default=None, description="The warranty that covered this item, if any (needs is_warranty)"
    )

    @field_validator("inspection_result")
    @classmethod
    def validate_inspection_result(cls, v: str | None) -> str | None:
        """Validate inspection result."""
        if v is None:
            return v
        valid_values = ["passed", "failed", "needs_attention"]
        if v not in valid_values:
            raise ValueError("That inspection result isn't one the app knows")
        return v

    @field_validator("inspection_severity")
    @classmethod
    def validate_inspection_severity(cls, v: str | None) -> str | None:
        """Validate inspection severity."""
        if v is None:
            return v
        valid_values = ["green", "yellow", "red"]
        if v not in valid_values:
            raise ValueError("That inspection severity isn't one the app knows")
        return v


class ServiceLineItemCreate(ServiceLineItemBase):
    """Schema for creating a service line item."""

    reminder: ReminderCreate | None = Field(
        default=None, description="Optional reminder to create after flush"
    )
    temp_id: int | None = Field(
        default=None, description="Transient client temp ID; not persisted to DB"
    )
    supplies_used: list[SupplyUsageInput] = Field(
        default_factory=list, description="Supplies consumed by this line item"
    )

    # Write side only, so a stored description reads back as it was saved.
    _trim_description = field_validator("description", mode="before")(_strip_description)

    # Here and not on the base: the response shares it, and a legacy row with a
    # free-text type ("Oil Change") would 500 the visit.
    @field_validator("maintenance_type")
    @classmethod
    def validate_maintenance_type_code(cls, v: str | None) -> str | None:
        """A stored code is lowercase snake_case."""
        return validate_maintenance_type(v)

    @model_validator(mode="after")
    def validate_temp_id(self) -> ServiceLineItemCreate:
        """temp_id must be a negative integer if provided."""
        if self.temp_id is not None and self.temp_id >= 0:
            raise ValueError(LINE_ITEMS_MIXED_UP)
        return self

    # Not on the base either: a stored link whose flag is off must still read.
    @model_validator(mode="after")
    def validate_link_flags(self) -> ServiceLineItemCreate:
        """A recall or warranty link needs its flag."""
        _require_link_flags(self, None)
        return self

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "description": "Engine Oil & Filter Change",
                    "cost": 112.23,
                    "notes": "Used SAE 0W-20 synthetic",
                    "is_inspection": False,
                    "category": "Maintenance",
                }
            ]
        }
    }


class ServiceLineItemUpdate(BaseModel):
    """Line item shape for diff-based visit updates.

    An existing item (`id` set) keeps any field the request leaves out. A
    nullable field sent as null is cleared; `is_inspection`, `is_recall` and
    `is_warranty` take false, not null; `supplies_used` takes [] to remove
    every usage (null is refused); `description` is always required.

    temp_id: negative int assigned by client for new items so other new items
    can reference them via triggered_by_inspection_id before flush.
    """

    id: int | None = Field(default=None, description="Existing item id; omit for new items")
    temp_id: int | None = Field(
        default=None, description="Client temp ID; must be negative; not persisted"
    )
    description: str = Field(..., min_length=1, max_length=200)
    category: ServiceCategory | None = None
    maintenance_type: str | None = Field(default=None, max_length=50)
    cost: OptionalMoney = None
    notes: str | None = Field(default=None, max_length=5000)
    is_inspection: bool = False
    inspection_result: InspectionResult | None = None
    inspection_severity: InspectionSeverity | None = None
    triggered_by_inspection_id: int | None = None
    is_recall: bool = False
    recall_id: int | None = None
    is_warranty: bool = False
    warranty_id: int | None = None
    reminder: ReminderCreate | None = None
    supplies_used: list[SupplyUsageInput] = Field(
        default_factory=list,
        description=(
            "Supplies consumed by this line item. Omit to keep the current ones; "
            "send [] to remove them."
        ),
    )

    _trim_description = field_validator("description", mode="before")(_strip_description)

    @field_validator("maintenance_type")
    @classmethod
    def validate_maintenance_type_code(cls, v: str | None) -> str | None:
        """A stored code is lowercase snake_case."""
        return validate_maintenance_type(v)

    @model_validator(mode="after")
    def validate_temp_id(self) -> ServiceLineItemUpdate:
        """temp_id must be a negative integer if provided."""
        if self.temp_id is not None and self.temp_id >= 0:
            raise ValueError(LINE_ITEMS_MIXED_UP)
        return self

    @model_validator(mode="after")
    def validate_link_flags(self) -> ServiceLineItemUpdate:
        """A recall or warranty link needs its flag.

        An existing item that omits the flag keeps the stored one, so only a
        flag it sends counts. A new item has nothing stored: omitted is false.
        """
        _require_link_flags(self, None if self.id is None else set(self.model_fields_set))
        return self


class ServiceLineItemResponse(ServiceLineItemBase):
    """Schema for service line item response."""

    # Money without the input bounds, so a stored amount past today's rules
    # still reads instead of 500ing (test_response_contract).
    cost: Decimal | None = Field(default=None, description="Cost for this line item")
    # Text without the input rules, so a stored string past today's limits
    # still reads instead of 500ing (test_response_contract).
    description: str = Field(..., description="Service description")
    maintenance_type: str | None = Field(
        default=None,
        description=(
            "Canonical maintenance type code; classified from the description when omitted"
        ),
    )
    notes: str | None = Field(default=None, description="Additional notes")
    # A category we don't know reads as null instead of 500ing the visit.
    category: LenientServiceCategory = Field(default=None, description="Service category")
    id: int
    visit_id: int
    created_at: datetime
    is_failed_inspection: bool = Field(
        default=False, description="Whether this is a failed inspection"
    )
    needs_followup: bool = Field(
        default=False, description="Whether this inspection needs followup"
    )
    supply_usages: list[SupplyUsageResponse] = Field(default_factory=list)
    # Named apart from the ORM's `recall` / `warranty`, so from_attributes
    # never reaches for an unloaded relationship.
    recall_summary: LinkedRecall | None = Field(
        default=None, description="The linked recall, if any"
    )
    warranty_summary: LinkedWarranty | None = Field(
        default=None, description="The linked warranty, if any"
    )

    model_config = {
        "from_attributes": True,
        "json_schema_extra": {
            "examples": [
                {
                    "id": 1,
                    "visit_id": 1,
                    "description": "Engine Oil & Filter Change",
                    "cost": "112.23",
                    "notes": "Used SAE 0W-20 synthetic",
                    "is_inspection": False,
                    "inspection_result": None,
                    "inspection_severity": None,
                    "category": "Maintenance",
                    "triggered_by_inspection_id": None,
                    "created_at": "2026-01-15T10:30:00",
                    "is_failed_inspection": False,
                    "needs_followup": False,
                }
            ]
        },
    }


class ServiceVisitBase(BaseModel):
    """Base service visit schema."""

    date: date_type = Field(..., description="Visit date")
    odometer_km: Decimal | None = Field(
        default=None, description="Odometer reading in kilometers", ge=0, le=99999999.99
    )
    engine_hours: Annotated[Decimal | None, AfterValidator(to_stored_tenth)] = Field(
        default=None,
        description=(
            "Engine-hours reading at this service visit (hour-metered vehicles). "
            "Dimensionless, no unit conversion. Auto-syncs to hours history."
        ),
        ge=0,
        le=9999999.9,
    )
    notes: str | None = Field(default=None, description="Visit notes", max_length=5000)
    service_category: ServiceCategory | None = Field(
        default=None, description="Primary service category"
    )
    insurance_claim_number: str | None = Field(
        default=None, description="Insurance claim number", max_length=50
    )
    invoice_number: str | None = Field(
        default=None, description="Shop invoice number", max_length=50
    )
    po_number: str | None = Field(default=None, description="Purchase order number", max_length=50)
    work_order_number: str | None = Field(
        default=None, description="Work order number", max_length=50
    )
    vendor_id: int | None = Field(default=None, description="Vendor ID")
    tax_amount: OptionalMoney = Field(default=None, description="Sales tax")
    shop_supplies: OptionalMoney = Field(
        default=None, description="Shop supplies/environmental fee"
    )
    misc_fees: OptionalMoney = Field(
        default=None, description="Miscellaneous fees (disposal, etc.)"
    )

    @field_validator("service_category")
    @classmethod
    def validate_service_category(cls, v: str | None) -> str | None:
        """Validate service category."""
        if v is None:
            return v
        valid_types = [
            "Maintenance",
            "Inspection",
            "Collision",
            "Upgrades",
            "Detailing",
        ]
        if v not in valid_types:
            raise ValueError("That service category isn't one the app knows")
        return v


class ServiceVisitCreate(ServiceVisitBase):
    """Schema for creating a new service visit."""

    line_items: list[ServiceLineItemCreate] = Field(
        ..., description="Services performed during this visit", min_length=1
    )
    total_cost: OptionalMoney = Field(
        default=None,
        description="Ignored: the server always computes the total from line items, "
        "supplies, tax and fees. Accepted so existing clients don't 422.",
    )

    _blank_refs = field_validator(*_REF_FIELDS, mode="before")(_blank_ref_is_none)

    @model_validator(mode="after")
    def validate_line_item_temp_ids(self) -> ServiceVisitCreate:
        """Enforce temp_id payload contract."""
        if not self.line_items:
            return self
        temp_ids = [i.temp_id for i in self.line_items if i.temp_id is not None]
        if len(temp_ids) != len(set(temp_ids)):
            raise ValueError(LINE_ITEMS_MIXED_UP)
        temp_id_set = set(temp_ids)
        for item in self.line_items:
            if item.triggered_by_inspection_id is not None:
                ref = item.triggered_by_inspection_id
                if ref < 0 and ref not in temp_id_set:
                    raise ValueError(REPAIR_INSPECTION_MISSING)
                if ref == item.temp_id:
                    raise ValueError(REPAIR_OF_ITSELF)
        return self

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "date": "2026-01-15",
                    "odometer_km": 148864,
                    "service_category": "Maintenance",
                    "vendor_id": 1,
                    "notes": "Regular maintenance visit",
                    "line_items": [
                        {
                            "description": "Engine Oil & Filter Change",
                            "cost": 112.23,
                            "category": "Maintenance",
                        },
                        {
                            "description": "Tire Rotation",
                            "cost": 0,
                            "notes": "Included with oil change",
                            "category": "Maintenance",
                        },
                    ],
                }
            ]
        }
    }


class ServiceVisitUpdate(BaseModel):
    """Schema for updating an existing service visit."""

    date: date_type | None = Field(default=None, description="Visit date")
    odometer_km: Decimal | None = Field(
        default=None, description="Odometer reading in kilometers", ge=0, le=99999999.99
    )
    engine_hours: Annotated[Decimal | None, AfterValidator(to_stored_tenth)] = Field(
        default=None,
        description="Engine-hours reading at this service visit (hour-metered vehicles)",
        ge=0,
        le=9999999.9,
    )
    notes: str | None = Field(default=None, description="Visit notes", max_length=5000)
    service_category: ServiceCategory | None = Field(
        default=None, description="Primary service category"
    )
    insurance_claim_number: str | None = Field(
        default=None, description="Insurance claim number", max_length=50
    )
    invoice_number: str | None = Field(
        default=None, description="Shop invoice number", max_length=50
    )
    po_number: str | None = Field(default=None, description="Purchase order number", max_length=50)
    work_order_number: str | None = Field(
        default=None, description="Work order number", max_length=50
    )
    vendor_id: int | None = Field(default=None, description="Vendor ID")
    total_cost: OptionalMoney = Field(
        default=None,
        description="Ignored: the server always computes the total from line items, "
        "supplies, tax and fees. Accepted so existing clients don't 422.",
    )
    tax_amount: OptionalMoney = Field(default=None, description="Sales tax")
    shop_supplies: OptionalMoney = Field(
        default=None, description="Shop supplies/environmental fee"
    )
    misc_fees: OptionalMoney = Field(
        default=None, description="Miscellaneous fees (disposal, etc.)"
    )
    line_items: list[ServiceLineItemUpdate] | None = Field(
        default=None, description="Diff-based line items (if provided)"
    )

    # NOT NULL column: omitted keeps the stored value, null is a 422.
    _no_null = reject_null("date")
    _blank_refs = field_validator(*_REF_FIELDS, mode="before")(_blank_ref_is_none)

    @model_validator(mode="after")
    def validate_line_item_temp_ids(self) -> ServiceVisitUpdate:
        """Enforce temp_id payload contract."""
        if not self.line_items:
            return self
        temp_ids = [i.temp_id for i in self.line_items if i.temp_id is not None]
        if len(temp_ids) != len(set(temp_ids)):
            raise ValueError(LINE_ITEMS_MIXED_UP)
        temp_id_set = set(temp_ids)
        existing_ids = {i.id for i in self.line_items if i.id}
        for item in self.line_items:
            if item.triggered_by_inspection_id is not None:
                ref = item.triggered_by_inspection_id
                if ref < 0 and ref not in temp_id_set:
                    raise ValueError(REPAIR_INSPECTION_MISSING)
                if ref == item.temp_id:
                    raise ValueError(REPAIR_OF_ITSELF)
                if ref > 0 and item.id and ref not in existing_ids:
                    # Positive ref to a real ID that's not in this payload is fine:
                    # it could be an existing DB ID not being edited in this payload.
                    pass
        return self

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "notes": "Updated notes",
                    "tax_amount": 8.50,
                }
            ]
        }
    }


class VendorSummary(BaseModel):
    """Brief vendor info for embedding in visit response."""

    id: int
    name: str
    city: str | None = None
    state: str | None = None

    model_config = {"from_attributes": True}


class ServiceVisitResponse(ServiceVisitBase):
    """Schema for service visit response."""

    # Numbers without the input bounds, so a stored value past today's rules
    # still reads instead of 500ing (test_response_contract).
    odometer_km: Decimal | None = Field(default=None, description="Odometer reading in kilometers")
    engine_hours: Decimal | None = Field(
        default=None,
        description=(
            "Engine-hours reading at this service visit (hour-metered vehicles). "
            "Dimensionless, no unit conversion. Auto-syncs to hours history."
        ),
    )
    tax_amount: Decimal | None = Field(default=None, description="Sales tax")
    shop_supplies: Decimal | None = Field(
        default=None, description="Shop supplies/environmental fee"
    )
    misc_fees: Decimal | None = Field(
        default=None, description="Miscellaneous fees (disposal, etc.)"
    )
    # Text without the input rules, so a stored string past today's limits
    # still reads instead of 500ing (test_response_contract).
    notes: str | None = Field(default=None, description="Visit notes")
    insurance_claim_number: str | None = Field(default=None, description="Insurance claim number")
    invoice_number: str | None = Field(default=None, description="Shop invoice number")
    po_number: str | None = Field(default=None, description="Purchase order number")
    work_order_number: str | None = Field(default=None, description="Work order number")
    id: int
    vin: str
    total_cost: Decimal | None = None
    subtotal: Decimal = Field(description="Sum of line item costs (before tax/fees)")
    calculated_total_cost: Decimal = Field(description="Total including line items + tax + fees")
    parts_supplies_cost: Decimal = Field(
        default=Decimal(0), description="Σ supply usage cost snapshots across line items"
    )
    line_item_count: int = Field(description="Number of line items")
    has_failed_inspections: bool = Field(description="Whether any inspections failed")
    created_at: datetime
    updated_at: datetime | None = None
    line_items: list[ServiceLineItemResponse] = []
    vendor: VendorSummary | None = None

    model_config = {
        "from_attributes": True,
        "json_schema_extra": {
            "examples": [
                {
                    "id": 1,
                    "vin": "ML32A5HJ9KH009478",
                    "vendor_id": 1,
                    "date": "2026-01-15",
                    "odometer_km": 148864,
                    "total_cost": "112.23",
                    "calculated_total_cost": "112.23",
                    "notes": "Regular maintenance visit",
                    "service_category": "Maintenance",
                    "insurance_claim_number": None,
                    "line_item_count": 2,
                    "has_failed_inspections": False,
                    "created_at": "2026-01-15T10:30:00",
                    "updated_at": None,
                    "line_items": [],
                    "vendor": {
                        "id": 1,
                        "name": "Mavis Tires & Brakes",
                        "city": "Carthage",
                        "state": "TX",
                    },
                }
            ]
        },
    }


class ServiceVisitListResponse(BaseModel):
    """Schema for service visit list response."""

    visits: list[ServiceVisitResponse]
    total: int

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "visits": [
                        {
                            "id": 1,
                            "vin": "ML32A5HJ9KH009478",
                            "date": "2026-01-15",
                            "total_cost": "112.23",
                            "service_category": "Maintenance",
                            "line_item_count": 2,
                            "created_at": "2026-01-15T10:30:00",
                        }
                    ],
                    "total": 1,
                }
            ]
        }
    }


class ServiceInvoiceDraftLine(BaseModel):
    """One line read off a workshop invoice: its cost is before tax."""

    description: str
    cost: Decimal | None = None
    kind: str | None = Field(
        default=None, description="labour, part, fee or other, as the model read it"
    )
    notes: str | None = None


class ServiceInvoiceDraft(BaseModel):
    """What a workshop invoice would fill in a service visit. Nothing is saved."""

    date: date_type | None = None
    odometer_km: Decimal | None = None
    engine_hours: Decimal | None = Field(
        default=None, description="The hour meter, when the invoice prints hours, not distance"
    )
    vendor_name: str | None = Field(default=None, description="The workshop as printed")
    vendor_id: int | None = Field(
        default=None, description="The address-book vendor it matched, if one did"
    )
    invoice_number: str | None = None
    currency: str | None = None
    tax_amount: Decimal | None = None
    misc_fees: Decimal | None = Field(
        default=None, description="The fee lines (levies, disposal, call-out) summed, before tax"
    )
    total: Decimal | None = Field(default=None, description="The invoice's own total, with tax")
    notes: str | None = None
    line_items: list[ServiceInvoiceDraftLine] = Field(default_factory=list)
    fee_lines: list[ServiceInvoiceDraftLine] = Field(
        default_factory=list, description="The lines that went to misc_fees, for the summary"
    )


class ServiceInvoiceReadResponse(BaseModel):
    """Response of POST /service-visits/read-invoice."""

    draft: ServiceInvoiceDraft
    source: Literal["text", "ocr", "llm"] = Field(
        ...,
        description=(
            "text: the PDF's own text, read by the text model; ocr: the photo or scan's "
            "OCR text, read by the text model; llm: the images, read by the vision model"
        ),
    )
    model: str | None = None
    warnings: list[str] = Field(default_factory=list)
    attachable: bool = Field(
        default=False,
        description=(
            "Whether the visit's attachments would take this file (a HEIC or WebP photo "
            "can be read but not attached)"
        ),
    )


class ServiceDescriptionsResponse(BaseModel):
    """Line descriptions typed on past visits, offered again in the form (#320)."""

    by_category: dict[str, list[str]] = Field(
        ...,
        description=(
            "Per service category, most used first, then most recent. Only categories "
            "with at least one entry are present."
        ),
    )
