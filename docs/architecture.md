📘 1️⃣ TECHNICAL ARCHITECTURE SPEC

Vendora v1 — Backend + Mobile

🏗 System Overview

Client: Expo (React Native)
Backend: FastAPI (or Node if preferred)
Database: PostgreSQL
Payments: Stripe Connect
Auth: JWT (or Supabase Auth if desired)
Hosting: self-hosted on the owner's Windows/WSL machine behind a Cloudflare Tunnel (see infra/self-hosted/README.md)
Storage: S3-compatible (for QR images)

Architecture style:

REST API

Stateless backend

Stripe webhooks

Mobile-first design

Marketplace-independent

🧠 Core Data Models (DB Schema)
users
id (uuid, pk)
email (unique)
password_hash
business_name
subscription_tier (free | pro)
is_partner (boolean, default false)
stripe_account_id
created_at
updated_at
deleted_at (timestamp, nullable — soft-delete for account recovery)
inventory_items
id (uuid, pk)
user_id (fk → users)
name
category
sku
upc
size
color
condition
serial_number
custom_attributes (jsonb)
buy_price
expected_sell_price
actual_sell_price
platform
status (in_stock, listed, sold, shipped, paid, archived)
created_at
updated_at
deleted_at (timestamp, nullable — soft-delete for item recovery)
transactions
id (uuid, pk)
user_id (fk)
item_id (fk)
method (stripe, cashapp, paypal, zelle, venmo)
gross_amount
fee_amount
net_amount
external_reference_id
created_at
invoices
id (uuid, pk)
user_id (fk)
customer_name
customer_email
status (draft, sent, paid, cancelled)
subtotal
tax
shipping
discount
total
stripe_payment_intent_id
created_at
invoice_items
id (uuid, pk)
invoice_id (fk)
inventory_item_id (nullable)
description
quantity
unit_price
line_total
payment_methods
id (uuid, pk)
user_id (fk)
type (stripe, paypal, cashapp, zelle, venmo)
identifier
qr_image_url
created_at
subscriptions
id (uuid, pk)
user_id (fk)
stripe_subscription_id
tier (free | pro)
is_partner (boolean, default false)
price_monthly (decimal: free = 0, pro = 20, partner_addon = 5)
status (active, past_due, cancelled)
current_period_end
created_at

⚙️ Database Trigger Functions

update_updated_at_column()

Purpose: Auto-set updated_at = NOW() on every row UPDATE.
Applied to: users, inventory_items (and all future tables with updated_at).
Type: BEFORE UPDATE trigger, per row.

This is a PostgreSQL trigger function — not application code.
It guarantees updated_at is always accurate regardless of which service writes to the DB.

🗑 Soft-Delete & Account Recovery

Strategy:

deleted_at column (TIMESTAMP, NULLABLE) on users and inventory_items.
NULL = active record.
TIMESTAMP = soft-deleted (recoverable).

Deletion behavior:

DELETE /inventory/{id} → sets deleted_at = NOW()
DELETE /user/account → sets deleted_at = NOW() on user + cascades to inventory
All queries filter WHERE deleted_at IS NULL by default
Soft-deleted records return 404 on GET/PUT/PATCH

Recovery:

User can request account restoration within 30 days
Restore clears deleted_at back to NULL
After 30 days, a scheduled job permanently purges data

This protects against accidental deletion while respecting data cleanup obligations.
🔌 Core API Routes
Auth
POST   /auth/register
POST   /auth/login
GET    /auth/me
Inventory
POST   /inventory
GET    /inventory
GET    /inventory/:id
PUT    /inventory/:id
DELETE /inventory/:id
POST   /inventory/scan
Transactions
POST   /transactions
GET    /transactions
Invoices
POST   /invoices
GET    /invoices
GET    /invoices/:id
POST   /invoices/:id/send
Stripe
POST   /stripe/connect
POST   /stripe/webhook
POST   /stripe/create-payment-intent
Account
DELETE /user/account (Planned — data deletion compliance)

Webhook Responsibilities:

Mark invoice paid

Create transaction

Update inventory status

Update profit dashboard

Profit Calculation Service

Backend service function:

net_profit = gross_amount 
            - fee_amount 
            - shipping 
            - tax 
            - buy_price

Must run:

On transaction creation

On webhook

On manual entry

Barcode Flow

Mobile scans UPC

Calls:

POST /inventory/scan

Backend:

If UPC exists for user → return item

Else → return “not_found”

Mobile handles UI logic for creation.

📱 Mobile App Structure (Expo)

Screens:

Login

Dashboard

Inventory List

Item Detail

Scan Screen

Quick Sale Screen

Invoice Creator

Settings

State Management:

React Query for API sync

Offline sales, inventory mutations, and invoices are recorded in one local
journal per verified account. The same atomic write commits queue changes,
pending invoices, and temp-ID remaps. Inventory is projected from confirmed
items plus that journal. A reconnect sends the captured account's entries
FIFO, reusing the first sale request ID after an uncertain response.

Customer lists, dashboard, scan learning, and inventory search history also
use account-scoped keys. Account activation gates cached reads and replay;
sign-out invalidates pending requests immediately but retains the journal for
the same account. Pre-upgrade keys with no trustworthy owner are left untouched
and are not adopted, displayed, or replayed.

🔐 Security

JWT auth

Stripe webhook signature validation

Rate limiting

Row-level ownership enforcement

📈 Future Architecture Hooks (Not MVP)

Plaid integration

Trust score table

Public seller page route

Pricing suggestion service

Insights analytics service

## Inventory Intelligence

`inventory_items.quantity` is what the business owns; `stock_levels` is where it is; `stock_movements` is the
append-only history. The phone holds a compact scan index per account, looks codes up locally first, and sends
changes through the existing outbox. Details: `docs/features/INVENTORY_INTELLIGENCE.md`.

## Estimated value

The outbox worker's sweep prices unpriced stock: card catalogs, the seller's StockX, official brand stores, then a limited queue
for eBay or US store prices. Results live in `item_estimates` and never touch cost, price, profit or tax. Details: `docs/features/ESTIMATED_VALUE.md`.
