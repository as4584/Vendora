Vendora — Feature Registry
🎯 Purpose

This registry tracks all features across Vendora.

It ensures:

No feature drift

Clear status tracking

Risk awareness

Testing discipline

Modular growth

Agents must update this file whenever:

A feature is added

A feature status changes

Risk increases

Test coverage changes

🟢 Core Engine Features (Immutable Layer)

These are foundational systems.
They must remain stable and highly tested.

Feature: User Authentication

Status: Stable

Layer: Core Engine

Dependencies: Database, JWT

Risk Level: Medium

Test Coverage: 100% required

Notes: Never store plaintext passwords. Mobile session generations isolate
request/refresh results and offline state across logout and account switches.
Mobile regressions cover offline launch, stale success/rejection, and replay.

Feature: Inventory Engine

Status: Stable

Layer: Core Engine

Dependencies: Database schema

Risk Level: High

Test Coverage: 100% (60+ tests)

Notes: State machine enforced. Soft-delete. Tier limits. Row-level ownership.

Feature: Inventory Intelligence (IDs, shelves, scan-to-organize, counts, labels)

Status: Built and tested; not yet deployed

Layer: Core Engine

Dependencies: Inventory Engine, Barcode Rules, Offline Outbox, Labels

Risk Level: High

Test Coverage: 99-100% on the stock service and router; labels are decoded from the rendered PDF.

Notes: See features/INVENTORY_INTELLIGENCE.md. Units on shelves can never exceed units owned (enforced on every write). Movements and counts are idempotent via client_request_id.

Feature: Payment Engine (Stripe + Manual)

Status: Stable

Layer: Core Engine

Dependencies: Stripe Connect

Risk Level: Critical

Test Coverage: 100% (5 webhook tests + deduplication)

Notes: Webhook idempotent via event_id dedup. Payment Intent creation Pro-gated. Subscription lifecycle handled.

Feature: Invoice System

Status: Stable

Layer: Core Engine

Dependencies: Payment engine, Inventory Engine

Risk Level: High

Test Coverage: 98% invoice service and 99% invoice router (combined statements and branches in backend coverage).

Notes: Invoice state machine supports installments. First payment books stock and payment/status atomically, with tax excluded from revenue and cost allocated from the first-payment snapshot. Locked against edits after payment. Generic sale refunds cannot be used for invoice payments.

Feature: Profit Calculation Engine

Status: Stable

Layer: Core Engine

Dependencies: Transactions

Risk Level: Critical

Test Coverage: 100% (11 unit tests + 4 Golden Frames)

Notes: Isolated service. Deterministic Decimal math.

Feature: Transaction Engine

Status: Stable

Layer: Core Engine

Dependencies: Inventory Engine, Profit Calculation Engine

Risk Level: High

Test Coverage: 94% transaction router (combined statements and branches), with dedicated checkout component and responsive browser tests.

Notes: Quick Sale supports paginated sellable stock, server search, and independently priced cart lines for different sizes of the same item. A new sale resets customer and sale-level tax changes. Manual sales roll back if stock cannot be deducted; ordinary sale refunds create a reversing entry and restore stock. Quick Sale, manual log, refund with negative entry + item revert. Mobile
offline receipts require a durable account-journal commit. Mobile regressions
cover storage rejection, enqueue during replay, temp-ID remap after reconnect,
and stable retry IDs after a lost sale response.

Feature: Dashboard API

Status: Stable

Layer: Core Engine

Dependencies: Profit Calculation Engine, Transaction Engine

Risk Level: Medium

Test Coverage: 100% (5 tests)

Notes: Revenue/profit/inventory aggregation across time windows.

Feature: Subscription Billing

Status: Stable

Layer: Core Engine

Dependencies: Stripe Connect, User model

Risk Level: Critical

Test Coverage: 100% (subscription create/delete tests)

Notes: Webhook-driven tier changes. Past due handling.

🟣 Module Features (Expandable Layer)

These attach to the core.

Feature: Barcode Scanning

Status: Stable (Backend Ready)

Layer: Module

Dependencies: Inventory engine, Pro tier

Risk Level: Medium

Test Coverage: Pro-gated via feature flags

Notes: Manual entry fallback always available. Camera permission handled gracefully.

Feature: Trust Score System

Status: Experimental

Layer: Module

Dependencies: Transactions

Risk Level: Medium

Test Coverage: 60% acceptable

Notes: No guarantee language.

Feature: Public Seller Page

Status: Stable

Layer: Module

Dependencies: Partner tier

Risk Level: Medium

Test Coverage: 100% (5 tests)

Notes: Disclaimer included. No financial guarantee language.

Feature: CSV Export

Status: Stable

Layer: Module

Dependencies: Pro tier, Inventory engine, Transaction engine

Risk Level: Low

Test Coverage: 100% (7 tests)

Notes: Inventory + transaction export. Pro-gated.

Feature: Feature Flags System

Status: Stable

Layer: Module

Dependencies: User model

Risk Level: Low

Test Coverage: 100% (8 tests)

Notes: Controls feature access per tier/partner status.

Feature: Smart Pricing Suggestions

Status: Planned

Layer: Module

Dependencies: Historical sales data

Risk Level: Low

Test Coverage: 60% acceptable

Notes: Non-blocking to core flow.

Feature: POS Mode (In-Person Sales)

Status: Planned

Layer: Module

Dependencies: Inventory engine, Payment engine

Risk Level: Medium

Test Coverage: 70% acceptable

Notes: Designed for sneaker events / pop-ups. Post-MVP.

Feature: CSV Import (Cash App / PayPal)

Status: Planned

Layer: Module

Dependencies: Transactions, Inventory engine

Risk Level: Low

Test Coverage: 60% acceptable

Notes: Upload CSV, parse transactions, match to inventory.

Feature: Inventory Spreadsheet Import

Status: Stable

Layer: Module

Dependencies: Inventory engine, python-multipart, openpyxl, Expo Document Picker

Risk Level: Medium

Test Coverage: Backend import tests + full inventory regression + mobile smoke

Notes: Imports CSV/XLSX uploads and read-only spreadsheet links into inventory. Maps messy seller columns, preserves unknown data in custom_attributes.import_raw, attaches photo URLs, upserts by UPC/SKU, and enforces tier limits.

Feature: Google Sheets Sync

Status: Planned

Layer: Module

Dependencies: Inventory engine

Risk Level: Low

Test Coverage: 60% acceptable

Notes: Optional sync for spreadsheet-heavy sellers. Post-MVP.

🟡 Feature Status Definitions

Planned → Not built yet

In-Progress → Being developed

Stable → Production-ready, fully tested

Experimental → Can change, isolated from core

Deprecated → Scheduled for removal

🧠 Agent Rules Regarding Feature Registry

Agents must:

Never modify core engine features without updating registry

Never mark feature stable without tests

Never change risk level silently

Always update coverage percentage

Always document dependency changes
