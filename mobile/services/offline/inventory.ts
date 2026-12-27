/**
 * One journal per account: a local receipt is confirmed only after its queue
 * entry and optimistic state are durable. Network sends never hold the journal
 * lock; acknowledgments edit the latest version, including concurrent appends.
 */
import type {
  InventoryItem, PaginatedItems, ListItemsParams, CreateItemPayload,
  CreateTransactionPayload, CreateSaleOrderPayload, SaleOrder, Transaction, CreateTradePayload, Trade,
  Dashboard, CreateInvoicePayload, InvoiceData,
} from "../api";
import { smartSearch } from "../smartSearch";
import type { CountPayload, MovementPayload, ScanIndex, ScanItem } from "../scanTypes";
import { countAdjustment, projectIndex, type StockChange } from "./scanIndex";
import { compareItems } from "../../utils/inventorySort";
import { pricingKey } from "../../utils/inventory";
import { centsToString, computeCheckout, sameBarcode, toCents } from "../../utils/checkout";
import { assertSession, captureSession, isCurrentSession, requireAccount, subscribeSession, type AccountContext } from "../session";
import { isOnline } from "./net";
import { tryGetSender } from "./sender";
import { dropPhotos, keepPhoto, photoUri, withPhotos } from "./photos";
import { readAccountJSON, writeAccountJSON, updateAccountJSON, tempId, isTempId } from "./store";

type Mirror = Record<string, InventoryItem>;
type OutboxKind = "create_invoice" | "item_photos" | StockChange["kind"];
interface OutboxEntry {
  id: string;
  kind: OutboxKind;
  path: string;
  method: "POST" | "PUT" | "PATCH";
  body: any;
  tempId?: string;
  localItem?: InventoryItem;
  createdAt: string;
  attempts: number;
  lastError?: string;
}

export interface FailedSync {
  id: string;
  kind: OutboxKind;
  message: string;
  createdAt: string;
  failedAt: string;
  /** What was in it, in words, and the change itself so it can be sent again. Missing on old ones. */
  details?: string[];
  entry?: OutboxEntry;
}

interface Journal {
  scanBase?: ScanIndex;
  scanChanges?: StockChange[];
  scanRevision?: number;
  /** Last confirmed copy; pending mutations are projected from the outbox. */
  mirror: Mirror;
  outbox: OutboxEntry[];
  remap: Record<string, string>;
  pendingInvoices: InvoiceData[];
  failed: FailedSync[];
  /** Checkouts being sent right now. One still here after a restart never got its answer. */
  unanswered?: Record<string, OutboxEntry>;
  lastSync: string | null;
}

const JOURNAL = "offline:journal";
const DASHBOARD = "offline:dashboard";
const emptyJournal = (): Journal => ({
  mirror: {}, outbox: [], remap: {}, pendingInvoices: [], failed: [], lastSync: null,
});
const readJournal = (account: AccountContext) => readAccountJSON(account, JOURNAL, emptyJournal);
function updateJournal<T>(account: AccountContext, update: (journal: Journal) => T) {
  return updateAccountJSON(account, JOURNAL, emptyJournal, update);
}

const syncListeners = new Set<() => void>();
export function subscribeSync(cb: () => void): () => void {
  syncListeners.add(cb);
  return () => syncListeners.delete(cb);
}
function notifySync() {
  syncListeners.forEach((listener) => listener());
}
subscribeSession(notifySync);

/** Apply temp→real ids after restart as well as within the current flush. */
function applyRemap(entry: OutboxEntry, remap: Record<string, string>): OutboxEntry {
  let { path, body } = entry;
  if (entry.kind === "update_item") {
    const id = path.slice("/inventory/".length);
    path = `/inventory/${remap[id] ?? id}`;
  } else if (entry.kind === "item_photos") {
    const id = path.split("/")[2];
    path = `/inventory/${remap[id] ?? id}/photos`;
  }
  if (body?.item_id && remap[body.item_id]) body = { ...body, item_id: remap[body.item_id] };
  if (Array.isArray(body?.lines)) {
    body = {
      ...body,
      lines: body.lines.map((line: CreateSaleOrderPayload["lines"][number]) => ({
        ...line, item_id: remap[line.item_id] ?? line.item_id,
      })),
    };
  }
  if (Array.isArray(body?.give)) {
    body = {
      ...body,
      give: body.give.map((line: CreateTradePayload["give"][number]) => ({
        ...line, item_id: remap[line.item_id] ?? line.item_id,
      })),
    };
  }
  if (Array.isArray(body?.items)) {
    body = {
      ...body,
      items: body.items.map((line: CreateInvoicePayload["items"][number]) =>
        line.inventory_item_id && remap[line.inventory_item_id]
          ? { ...line, inventory_item_id: remap[line.inventory_item_id] }
          : line,
      ),
    };
  }
  return { ...entry, path, body };
}

function applyStockChange(
  mirror: Mirror, entry: OutboxEntry, pending: boolean, journal: Journal, prior: StockChange[] = [],
): void {
  if (entry.kind === "stock_receive" || entry.kind === "stock_count") {
    const base = journal.scanBase;
    const before = base && entry.kind === "stock_count"
      ? projectIndex(base, [...(journal.scanChanges ?? []), ...prior]) : null;
    const scanned = new Map(before?.items.map(item => [item.id, item]));
    const items = entry.kind === "stock_receive" ? [entry.body] : entry.body.lines;
    for (const { item_id, counted, expected } of items) {
      const item = mirror[item_id];
      if (!item) continue;
      const scan = scanned.get(item_id);
      const delta = entry.kind === "stock_receive" ? entry.body.quantity
        : scan ? countAdjustment(scan, entry.body.location_id, counted - expected).owned : counted - expected;
      const quantity = Math.max(0, item.quantity + delta);
      mirror[item_id] = {
        ...item, quantity, updated_at: entry.createdAt, _pending: pending,
        status: quantity === 0 ? "sold" : item.status === "sold" ? "active" : item.status,
      };
    }
    return;
  }
  const lines: { item_id?: string; quantity: number; size?: string }[] =
    entry.kind === "quick_sale"
      ? [{ item_id: entry.body.item_id, quantity: entry.body.quantity ?? 1 }]
      : entry.kind === "sale_order" ? entry.body.lines
      : entry.kind === "trade"
        ? entry.body.give.map((g: CreateTradePayload["give"][number]) => ({ ...g, quantity: g.quantity ?? 1 }))
        : [];
  for (const line of lines) {
    if (!line.item_id || !mirror[line.item_id]) continue;
    const item = { ...mirror[line.item_id] };
    item.quantity = Math.max(0, item.quantity - line.quantity);
    if (item.quantity === 0) item.status = "sold";
    item.updated_at = entry.createdAt;
    item._pending = pending;
    const variants = item.custom_attributes?.variants;
    if (line.size && Array.isArray(variants)) {
      const size = line.size.trim().toLowerCase();
      const next = variants.map((variant) =>
        String(variant?.size ?? "").trim().toLowerCase() === size
          ? { ...variant, quantity: Math.max(0, (Number(variant.quantity) || 0) - line.quantity) }
          : variant,
      );
      item.custom_attributes = { ...item.custom_attributes, variants: next };
    }
    mirror[line.item_id] = item;
  }
}

function projectMirror(journal: Journal): Mirror {
  const mirror = { ...journal.mirror };
  const prior: StockChange[] = [];
  const hasCount = journal.outbox.some(e => e.kind === "stock_count");
  for (const raw of journal.outbox) {
    const entry = applyRemap(raw, journal.remap);
    if (entry.kind === "create_item" && entry.localItem) {
      mirror[entry.localItem.id] = entry.localItem;
    } else if (entry.kind === "update_item") {
      const id = entry.path.slice("/inventory/".length);
      const { expected_quantity: _expected, expected_variants: _sizes, client_request_id: _request, ...fields } = entry.body;
      const item = mirror[id];
      if (fields.custom_attributes) fields.custom_attributes = { ...item?.custom_attributes, ...fields.custom_attributes };
      const updated = { ...item, ...fields, id, updated_at: entry.createdAt, _pending: true };
      if (item && pricingKey(item) !== pricingKey(updated)) {
        updated.estimate = updated.estimate_options = updated.estimate_hint = null;
      }
      mirror[id] = updated;
    } else if (entry.kind === "item_photos") {
      const item = mirror[entry.path.split("/")[2]];
      if (item) {
        mirror[item.id] = {
          ...item, photo_front_url: photoUri(entry.body.photo_front) ?? item.photo_front_url,
          photo_back_url: photoUri(entry.body.photo_back) ?? item.photo_back_url,
        };
      }
    } else {
      applyStockChange(mirror, entry, true, journal, prior);
    }
    if (hasCount) {
      const change = stockChange(entry);
      if (change) prior.push(change);
    }
  }
  return mirror;
}

export async function cacheItemsFromServer(items: InventoryItem[], session = captureSession()): Promise<void> {
  assertSession(session);
  if (!session.ownerId || !Array.isArray(items) || !items.length) return;
  await updateJournal(requireAccount(session), (journal) => {
    const projected = projectMirror(journal);
    // A server read during an in-flight send may already include the sale.
    for (const item of items) if (!projected[item.id]?._pending) journal.mirror[item.id] = item;
    journal.lastSync = new Date().toISOString();
  });
}

export async function cacheItemFromServer(item: InventoryItem, session = captureSession()): Promise<void> {
  await cacheItemsFromServer([item], session);
}

export async function offlineListItems(params: ListItemsParams, session = captureSession()): Promise<PaginatedItems> {
  const journal = await readJournal(requireAccount(session));
  assertSession(session);
  let items = Object.values(projectMirror(journal));
  if (params.status) items = items.filter((i) => i.status === params.status);
  if (params.source) items = items.filter((i) => i.source === params.source);
  if (params.availableOnly) items = items.filter((i) => i.quantity > 0);
  if (params.upc) items = items.filter((i) => sameBarcode(i.upc, params.upc));
  if (params.missingCost) items = items.filter((i) => i.buy_price == null);
  if (params.needsMatch) items = items.filter((i) => i.estimate_options?.length);
  if (params.missingPrice) items = items.filter((i) => i.expected_sell_price == null);
  // Same order as the server's sort menu; a search then ranks best match first.
  items.sort(compareItems(params.sort ?? "newest"));
  if (params.q) items = smartSearch(items, params.q);
  const page = params.page ?? 1;
  const perPage = params.perPage ?? 20;
  const start = (page - 1) * perPage;
  return {
    items: items.slice(start, start + perPage), total: items.length, page,
    per_page: perPage, pages: Math.max(1, Math.ceil(items.length / perPage)),
  };
}

export async function offlineGetItem(id: string, session = captureSession()): Promise<InventoryItem | null> {
  const journal = await readJournal(requireAccount(session));
  assertSession(session);
  return projectMirror(journal)[journal.remap[id] ?? id] ?? null;
}

async function enqueue<T>(
  account: AccountContext, entry: OutboxEntry, result: (journal: Journal) => T,
  also?: (journal: Journal, entry: OutboxEntry) => void,
): Promise<T> {
  const receipt = await updateJournal(account, (journal) => {
    also?.(journal, entry);
    journal.outbox.push(entry);
    return result(journal);
  });
  assertSession(account);
  notifySync();
  return receipt;
}

export async function queueCreateItem(payload: CreateItemPayload, session = captureSession()): Promise<InventoryItem> {
  const account = requireAccount(session);
  const id = tempId();
  const now = new Date().toISOString();
  const item: InventoryItem = {
    id, user_id: account.ownerId, name: payload.name, category: payload.category ?? null,
    sku: payload.sku ?? null, upc: payload.upc ?? null, size: payload.size ?? null,
    color: payload.color ?? null, condition: payload.condition ?? null, serial_number: payload.serial_number ?? null,
    custom_attributes: payload.custom_attributes ?? null, buy_price: payload.buy_price ?? null,
    expected_sell_price: payload.expected_sell_price ?? null, actual_sell_price: payload.actual_sell_price ?? null,
    platform: payload.platform ?? null, status: "active", photo_front_url: null, photo_back_url: null,
    quantity: payload.quantity ?? 1, vendor_name: payload.vendor_name ?? null, notes: payload.notes ?? null,
    source: null, external_id: null, created_at: now, updated_at: now, _pending: true,
  };
  return enqueue(account, {
    id: tempId("ob"), kind: "create_item", path: "/inventory", method: "POST",
    body: payload, tempId: id, localItem: item, createdAt: now, attempts: 0,
  }, () => item);
}

export async function queueUpdateItem(
  id: string, payload: Partial<CreateItemPayload> & { expected_quantity?: number }, session = captureSession(),
): Promise<InventoryItem> {
  return enqueue(requireAccount(session), {
    id: tempId("ob"), kind: "update_item", path: `/inventory/${id}`, method: "PUT",
    body: payload, createdAt: new Date().toISOString(), attempts: 0,
  }, (journal) => projectMirror(journal)[journal.remap[id] ?? id]);
}

export async function queueQuickSale(payload: CreateTransactionPayload, session = captureSession()): Promise<Transaction> {
  const account = requireAccount(session);
  const now = new Date().toISOString();
  const entryId = tempId("ob");
  const gross = payload.gross_amount ?? "0";
  const fee = payload.fee_amount ?? "0";
  return enqueue(account, {
    id: entryId, kind: "quick_sale", path: "/transactions", method: "POST",
    body: { ...payload, client_request_id: payload.client_request_id ?? entryId },
    createdAt: now, attempts: 0,
  }, () => ({
    id: tempId("txn"), user_id: account.ownerId, item_id: payload.item_id ?? null,
    invoice_id: null, method: payload.method, status: "pending_sync", gross_amount: gross,
    fee_amount: fee, net_amount: String(Number(gross) - Number(fee)), quantity: payload.quantity ?? 1,
    external_reference_id: payload.external_reference_id ?? null, notes: payload.notes ?? null,
    is_refund: false, original_transaction_id: null, created_at: now, updated_at: now,
  }));
}

/** One durable entry for the entire sale; never sync individual lines. */
export async function queueSaleOrder(payload: CreateSaleOrderPayload, session = captureSession()): Promise<SaleOrder> {
  const account = requireAccount(session);
  const now = new Date().toISOString();
  const entryId = tempId("ob");
  const totals = computeCheckout({
    lines: payload.lines.map((line) => ({ priceCents: toCents(line.unit_price), qty: line.quantity })),
    discountMode: payload.discount_percent ? "percent" : "amount",
    discountValue: payload.discount_percent ?? payload.discount_amount ?? "",
    taxRate: payload.tax_rate ?? "",
  });
  const fee = toCents(payload.fee_amount ?? "0");
  return enqueue(account, {
    id: entryId, kind: "sale_order", path: "/transactions/order", method: "POST",
    body: { ...payload, client_request_id: payload.client_request_id ?? entryId },
    createdAt: now, attempts: 0,
  }, () => ({
    order_id: tempId("order"), subtotal_amount: centsToString(totals.subtotal),
    discount_amount: centsToString(totals.discount), gross_amount: centsToString(totals.gross),
    tax_amount: centsToString(totals.tax), total_amount: centsToString(totals.total),
    fee_amount: centsToString(fee), net_amount: centsToString(totals.gross - fee),
    payments: payload.payments ?? (payload.method ? [{ method: payload.method, amount: centsToString(totals.total) }] : []),
    created_at: now, transactions: [], pending: true,
  }), (journal, entry) => { delete journal.unanswered?.[entry.body.client_request_id]; });
}

/**
 * Write a checkout down before sending it. If the app is closed before the answer comes,
 * the next start sends the same request again: the server records it once either way.
 */
const sending = new Set<string>();
// Signed out mid-sale: its answer can't be recorded any more, so the next sign-in sends it again.
subscribeSession(() => sending.clear());
export async function rememberCheckout(payload: CreateSaleOrderPayload & { client_request_id: string }, session = captureSession()): Promise<void> {
  const id = payload.client_request_id;
  sending.add(id);
  await updateJournal(requireAccount(session), (journal) => {
    (journal.unanswered ??= {})[id] = {
      id: tempId("ob"), kind: "sale_order", path: "/transactions/order", method: "POST",
      body: payload, createdAt: new Date().toISOString(), attempts: 0,
    };
  });
}
export async function forgetCheckout(id: string, session = captureSession()): Promise<void> {
  try {
    if (session.ownerId) await updateJournal(requireAccount(session), (journal) => { delete journal.unanswered?.[id]; });
  } finally {
    sending.delete(id);
  }
}

/** Photos taken without signal, or whose upload was cut off. They follow their item. */
export async function queuePhotos(id: string, front: string | null | undefined, back: string | null | undefined, session = captureSession()): Promise<void> {
  const account = requireAccount(session);
  const body = { photo_front: await keepPhoto(account.ownerId, front), photo_back: await keepPhoto(account.ownerId, back) };
  await enqueue(account, {
    id: tempId("ob"), kind: "item_photos", path: `/inventory/${id}/photos`, method: "PATCH",
    body, createdAt: new Date().toISOString(), attempts: 0,
  }, () => undefined);
}

/** One durable entry per trade. Pairs given leave stock now; pairs received appear after sync. */
export async function queueTrade(payload: CreateTradePayload, session = captureSession()): Promise<Trade> {
  const account = requireAccount(session);
  const now = new Date().toISOString();
  const entryId = tempId("ob");
  const out = payload.give.reduce((sum, g) => sum + toCents(g.value) * (g.quantity ?? 1), 0);
  const inn = payload.get.reduce((sum, g) => sum + toCents(g.value), 0);
  return enqueue(account, {
    id: entryId, kind: "trade", path: "/trades", method: "POST",
    body: { ...payload, client_request_id: payload.client_request_id ?? entryId },
    createdAt: now, attempts: 0,
  }, () => ({
    id: tempId("trade"), order_id: tempId("order"), value_out: centsToString(out),
    value_in: centsToString(inn), cash_amount: payload.cash_amount, cash_method: payload.cash_method ?? null,
    profit: null, transaction_ids: [], received_item_ids: [], created_at: now, pending: true,
  }));
}

export async function getPendingInvoices(session = captureSession()): Promise<InvoiceData[]> {
  assertSession(session);
  if (!session.ownerId) return [];
  const journal = await readJournal(requireAccount(session));
  assertSession(session);
  return journal.pendingInvoices;
}

export async function getPendingInvoice(id: string, session = captureSession()): Promise<InvoiceData | null> {
  const pending = await getPendingInvoices(session);
  assertSession(session);
  return pending.find((i) => i.id === id) ?? null;
}

function money(n: number): string {
  return (Math.round(n * 100) / 100).toFixed(2);
}

/** The real invoice number is assigned on the server; no stock is taken here. */
export async function queueCreateInvoice(payload: CreateInvoicePayload, session = captureSession()): Promise<InvoiceData> {
  const account = requireAccount(session);
  const id = tempId();
  const entryId = tempId("ob");
  const now = new Date().toISOString();
  const lines = payload.items.map((line, index) => ({
    id: `${id}_line${index}`, invoice_id: id, inventory_item_id: line.inventory_item_id ?? null,
    size_label: line.size_label ?? null, description: line.description, quantity: line.quantity,
    unit_price: line.unit_price, line_total: money(Number(line.unit_price) * line.quantity),
  }));
  const subtotal = lines.reduce((s, line) => s + Number(line.line_total), 0);
  const total = Math.max(0, subtotal + Number(payload.tax ?? 0) + Number(payload.shipping ?? 0) - Number(payload.discount ?? 0));
  const invoice: InvoiceData = {
    id, user_id: account.ownerId, invoice_number: "", customer_name: payload.customer_name,
    customer_email: payload.customer_email ?? null, customer_phone: payload.customer_phone ?? null,
    customer_id: payload.customer_id ?? null, status: "draft", subtotal: money(subtotal),
    tax: money(Number(payload.tax ?? 0)), shipping: money(Number(payload.shipping ?? 0)),
    discount: money(Number(payload.discount ?? 0)), total: money(total), amount_paid: "0.00",
    balance_due: money(total), payments: [], stripe_payment_intent_id: null, notes: payload.notes ?? null,
    items: lines, created_at: now, updated_at: now, _pending: true,
  };
  return enqueue(account, {
    id: entryId, kind: "create_invoice", path: "/invoices", method: "POST", tempId: id,
    body: { ...payload, client_request_id: payload.client_request_id ?? entryId },
    createdAt: now, attempts: 0,
  }, (journal) => {
    journal.pendingInvoices.unshift(invoice);
    return invoice;
  });
}

function dropPendingInvoice(journal: Journal, temp: string) {
  journal.pendingInvoices = journal.pendingInvoices.filter((i) => i.id !== temp);
}

function referencesTemp(entry: OutboxEntry, temp: string): boolean {
  return entry.path === `/inventory/${temp}` || entry.path === `/inventory/${temp}/photos` || entry.body?.item_id === temp ||
    entry.body?.give?.some((line: CreateTradePayload["give"][number]) => line.item_id === temp) ||
    entry.body?.lines?.some((line: CreateSaleOrderPayload["lines"][number]) => line.item_id === temp) ||
    entry.body?.items?.some((line: CreateInvoicePayload["items"][number]) => line.inventory_item_id === temp);
}

/** Everything ahead of it has been sent, so an id still made up here will never become real. */
function needsMissingItem(entry: OutboxEntry): boolean {
  const { item_id, lines, give, items } = entry.body ?? {};
  const ids = [entry.path.split("/")[2], item_id, ...[...(lines ?? []), ...(give ?? [])].map(l => l.item_id), ...(items ?? []).map((l: { inventory_item_id?: string }) => l.inventory_item_id)];
  return ids.some(id => isTempId(id));
}

/** A failed head stays queued unless the server definitively rejected it. */
function isTransient(err: unknown): boolean {
  const status = (err as { status?: number } | null)?.status;
  return typeof status !== "number" || status === 401 || status === 408 || status === 429 || status >= 500;
}

// Do not let a new session for the same owner replay its predecessor's in-flight
// head concurrently. A different owner can drain independently.
const flushing = new Map<string, AccountContext>();

function stockChange(entry: OutboxEntry): StockChange | null {
  if (entry.kind === "create_invoice" || entry.kind === "item_photos") return null;
  if (entry.kind === "create_item") {
    return entry.localItem ? { kind: entry.kind, body: scanItem(entry.localItem) } : null;
  }
  if (entry.kind === "update_item") {
    if (entry.body.quantity == null) return null;
    return { kind: entry.kind, body: { item_id: entry.path.slice("/inventory/".length), quantity: entry.body.quantity } };
  }
  return { kind: entry.kind, body: entry.body };
}

function pendingStock(journal: Journal) {
  return journal.outbox.map(e => stockChange(applyRemap(e, journal.remap))).filter((c): c is StockChange => !!c);
}

function acknowledgeStock(journal: Journal, entry: OutboxEntry) {
  const change = stockChange(entry);
  if (!change) return;
  journal.scanRevision = (journal.scanRevision ?? 0) + 1;
  if (journal.scanBase) (journal.scanChanges ??= []).push(change);
}

/** An online change the server just accepted: keep the phone's scan index in step without a download. */
export async function noteStockChange(change: StockChange, session = captureSession()): Promise<void> {
  if (!session.ownerId) return;
  await updateJournal(requireAccount(session), journal => {
    journal.scanRevision = (journal.scanRevision ?? 0) + 1;
    if (journal.scanBase) (journal.scanChanges ??= []).push(change);
  });
  notifySync();
}

export function scanItem(item: InventoryItem): ScanItem {
  const { id, name, sku, upc, serial_number, size, color, status, quantity, buy_price, expected_sell_price } = item;
  return {
    id, name, sku, upc, serial_number, size, color, status, quantity, buy_price, expected_sell_price,
    rsq_code: null, levels: [], codes: [], sold: 0,
  };
}

export async function readScanChanges(account: AccountContext) {
  const journal = await readJournal(account);
  const pending = pendingStock(journal);
  return {
    base: journal.scanBase, revision: journal.scanRevision ?? 0,
    busy: pending.length > 0,
    changes: [...(journal.scanChanges ?? []), ...pending],
  };
}

// Compare and replace in the same storage transaction as outbox acknowledgments.
export async function acceptScanDownload(account: AccountContext, revision: number, base: ScanIndex) {
  const accepted = await updateJournal(account, journal => {
    if ((journal.scanRevision ?? 0) !== revision || journal.outbox.some(stockChange)) return false;
    journal.scanBase = base;
    journal.scanChanges = [];
    journal.scanRevision = revision + 1;
    return true;
  });
  if (accepted) notifySync();
  return accepted;
}

export async function recordStock(
  account: AccountContext, body: MovementPayload | CountPayload,
  send: (path: string, body: MovementPayload | CountPayload) => Promise<unknown>,
  networkError: (error: unknown) => boolean,
) {
  const count = "lines" in body;
  const entry: OutboxEntry = {
    kind: count ? "stock_count" : body.kind === "receive" ? "stock_receive" : "stock_move",
    path: count ? "/inventory/counts" : "/inventory/movements", method: "POST",
    id: tempId("ob"), body, attempts: 0, createdAt: new Date().toISOString(),
  };
  // Reserve the FIFO head before sending so concurrent appends cannot pass it.
  const direct = await updateJournal(account, journal => {
    const ids = count ? body.lines.map(l => l.item_id) : [body.item_id];
    const immediate = !journal.outbox.length && !ids.some(isTempId) && isOnline() && !flushing.has(account.ownerId);
    journal.outbox.push(entry);
    return immediate;
  });
  assertSession(account);
  if (!direct || flushing.has(account.ownerId)) {
    notifySync();
    if (isOnline()) await flushOutbox();
    assertSession(account);
    return { pending: true };
  }
  flushing.set(account.ownerId, account);
  notifySync();
  let drain = false;
  try {
    try {
      await send(entry.path, body);
    } catch (error) {
      assertSession(account);
      if (networkError(error)) {
        return { pending: true };
      }
      await updateJournal(account, journal => {
        journal.outbox = journal.outbox.filter(e => e.id !== entry.id);
        drain = journal.outbox.length > 0;
      });
      throw error;
    }
    await updateJournal(account, journal => {
      applyStockChange(journal.mirror, entry, false, journal);
      acknowledgeStock(journal, entry);
      if (journal.outbox[0]?.id !== entry.id) throw new Error("Stock request lost its queue position");
      journal.outbox.shift();
      journal.lastSync = new Date().toISOString();
      drain = journal.outbox.length > 0;
    });
    return { pending: false };
  } finally {
    flushing.delete(account.ownerId);
    notifySync();
    if (drain || !isCurrentSession(account)) flushInBackground();
  }
}

export async function flushOutbox(): Promise<void> {
  const session = captureSession();
  if (!session.ownerId || flushing.has(session.ownerId) || !isOnline()) return;
  const send = tryGetSender();
  if (!send) return;
  const account = requireAccount(session);
  flushing.set(account.ownerId, account);
  try {
    // Checkouts from before the app was closed go first, in the order they were made.
    if (Object.keys((await readJournal(account)).unanswered ?? {}).some(id => !sending.has(id))) {
      await updateJournal(account, (journal) => {
        for (const [id, entry] of Object.entries(journal.unanswered ?? {})) {
          if (sending.has(id)) continue;
          journal.outbox.push(entry);
          delete journal.unanswered![id];
        }
      });
    }
    while (isCurrentSession(account) && isOnline()) {
      const snapshot = await readJournal(account);
      assertSession(account);
      if (!snapshot.outbox.length) break;
      const entry = applyRemap(snapshot.outbox[0], snapshot.remap);
      let result: InventoryItem | undefined;
      try {
        if (needsMissingItem(entry)) throw Object.assign(new Error("Its item was never saved."), { status: 409 });
        const body = entry.kind === "item_photos" ? await withPhotos(entry.body) : entry.body;
        result = await send(entry.path, entry.method, body, account);
        assertSession(account);
        if (entry.kind === "create_item" && !result?.id) throw new Error("Missing created item ID");
      } catch (err) {
        if (!isCurrentSession(account)) break;
        const transient = isTransient(err);
        const message = String((err as { message?: unknown } | null)?.message ?? err);
        await updateJournal(account, (journal) => {
          const head = journal.outbox[0];
          if (head?.id !== entry.id) return;
          if (transient) {
            head.attempts += 1;
            head.lastError = message;
            return;
          }
          const rejected = [head, ...journal.outbox.slice(1).filter((other) =>
            head.kind === "create_item" && head.tempId && referencesTemp(other, head.tempId),
          )];
          const ids = new Set(rejected.map((other) => other.id));
          journal.outbox = journal.outbox.filter((other) => !ids.has(other.id));
          const failedAt = new Date().toISOString();
          for (const other of rejected) {
            journal.failed.push({
              id: other.id, kind: other.kind, message, createdAt: other.createdAt, failedAt,
              details: describe(applyRemap(other, journal.remap), journal), entry: other,
            });
            if (other.kind === "create_invoice" && other.tempId) dropPendingInvoice(journal, other.tempId);
          }
          journal.failed = journal.failed.slice(-200);
        });
        notifySync();
        if (transient) break;
        continue;
      }
      // Commit remap, mirror, and acknowledgment together. If storage rejects,
      // the existing journal is retained and the failure reaches the caller.
      await updateJournal(account, (journal) => {
        if (journal.outbox[0]?.id !== entry.id) return;
        if (entry.kind === "create_item" && entry.tempId && result?.id) {
          entry.localItem = result;
          journal.remap[entry.tempId] = result.id;
          journal.mirror[result.id] = result;
          for (const invoice of journal.pendingInvoices) {
            for (const line of invoice.items) {
              if (line.inventory_item_id === entry.tempId) line.inventory_item_id = result.id;
            }
          }
        } else if (entry.kind === "update_item" && result?.id) {
          journal.mirror[result.id] = result;
        } else if (entry.kind === "item_photos") {
          if (result?.id) journal.mirror[result.id] = result;
        } else if (entry.kind === "create_invoice" && entry.tempId) {
          dropPendingInvoice(journal, entry.tempId);
        } else {
          applyStockChange(journal.mirror, entry, false, journal);
        }
        acknowledgeStock(journal, entry);
        journal.outbox.shift();
        journal.lastSync = new Date().toISOString();
      });
      if (entry.kind === "item_photos") await dropPhotos(entry.body);
      notifySync();
    }
  } catch (error) {
    if (isCurrentSession(account)) throw error;
  } finally {
    flushing.delete(account.ownerId);
    const latest = captureSession();
    if (latest !== account && latest.ownerId === account.ownerId) flushInBackground();
  }
}

/** Automatic triggers retry later; the journal remains intact on I/O failure. */
export function flushInBackground(): void {
  void flushOutbox().catch(() => undefined);
}

export async function getFailedSyncs(): Promise<FailedSync[]> {
  const session = captureSession();
  if (!session.ownerId) return [];
  const journal = await readJournal(requireAccount(session));
  assertSession(session);
  return journal.failed;
}

/** The change in words, so nothing has to be remembered: "2 x Shirt, size M, $20.00". */
function describe(entry: OutboxEntry, journal: Journal): string[] {
  const nameOf = (id?: string) => {
    const waiting = [...journal.outbox, ...journal.failed.flatMap(f => f.entry ?? [])].find(e => e.tempId === id)?.localItem;
    return (id && (journal.mirror[id] ?? waiting)?.name) || "Item";
  };
  const line = (l: { item_id?: string; quantity?: number; size?: string; unit_price?: string; value?: string }) =>
    `${l.quantity ?? 1} x ${nameOf(l.item_id)}${l.size ? `, size ${l.size}` : ""}, $${l.unit_price ?? l.value ?? "0.00"}`;
  const { body } = entry;
  switch (entry.kind) {
    case "sale_order":
      return [
        ...body.lines.map(line),
        ...(body.discount_amount ? [`Discount $${body.discount_amount}`] : body.discount_percent ? [`Discount ${body.discount_percent}%`] : []),
        ...(body.tax_rate ? [`Tax ${body.tax_rate}%`] : []),
        `Paid: ${(body.payments ?? [{ method: body.method }]).map((p: { method: string; amount?: string }) => `${p.method}${p.amount ? ` $${p.amount}` : ""}`).join(", ")}`,
        ...(body.notes ? [body.notes] : []),
      ];
    case "quick_sale": return [`${nameOf(body.item_id)}, $${body.gross_amount}, ${body.method}`];
    case "trade": return [...body.give.map((l: CreateTradePayload["give"][number]) => `Gave ${line(l)}`),
      ...body.get.map((g: CreateTradePayload["get"][number]) => `Got ${g.name}, $${g.value}`), `Cash $${body.cash_amount}`];
    case "create_invoice": return [body.customer_name, ...body.items.map((l: CreateInvoicePayload["items"][number]) => `${l.quantity} x ${l.description}, $${l.unit_price}`)];
    case "create_item": return [`${body.quantity ?? 1} x ${body.name}${body.size ? `, size ${body.size}` : ""}`];
    case "update_item": case "item_photos": return [nameOf(entry.path.split("/")[2])];
    case "stock_count": return body.lines.map((l: CountPayload["lines"][number]) => `${nameOf(l.item_id)}: counted ${l.counted}`);
    default: return [`${body.quantity ?? 1} x ${nameOf(body.item_id)}`];
  }
}

/** Send a rejected change again, say after fixing the stock. The same request id, so never twice. */
export async function retryFailedSync(id: string): Promise<void> {
  await updateJournal(requireAccount(captureSession()), (journal) => {
    const failed = journal.failed.find(f => f.id === id);
    if (!failed?.entry) return;
    // A sale of a refused new item needs that item first.
    const parents = journal.failed.filter(f => f !== failed && f.entry?.tempId && f.entry.kind === "create_item" &&
      referencesTemp(applyRemap(failed.entry!, journal.remap), f.entry.tempId));
    const again = [...parents, failed];
    journal.failed = journal.failed.filter(f => !again.includes(f));
    for (const { entry } of again) journal.outbox.push({ ...entry!, attempts: 0 });
  });
  notifySync();
  flushInBackground();
}

export async function dismissFailedSync(id: string): Promise<void> {
  const dropped = await updateJournal(requireAccount(captureSession()), (journal) => {
    const failed = journal.failed.find(f => f.id === id);
    journal.failed = journal.failed.filter(f => f !== failed);
    return failed?.entry;
  });
  if (dropped?.kind === "item_photos") await dropPhotos(dropped.body);
  notifySync();
}

export async function cacheDashboard(data: Dashboard, session = captureSession()): Promise<void> {
  assertSession(session);
  if (session.ownerId) await writeAccountJSON(requireAccount(session), DASHBOARD, data);
}

export async function readCachedDashboard(session = captureSession()): Promise<Dashboard | null> {
  assertSession(session);
  return session.ownerId ? readAccountJSON<Dashboard | null>(requireAccount(session), DASHBOARD, () => null) : null;
}

export async function getSyncState(session = captureSession()): Promise<{ pending: number; failed: number; lastSync: string | null }> {
  assertSession(session);
  if (!session.ownerId) return { pending: 0, failed: 0, lastSync: null };
  const journal = await readJournal(requireAccount(session));
  assertSession(session);
  return { pending: journal.outbox.length, failed: journal.failed.length, lastSync: journal.lastSync };
}

export { isTempId };
