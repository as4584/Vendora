/**
 * Resqlo API Service
 *
 * Centralized HTTP client for communicating with the FastAPI backend.
 * All endpoints go through /api/v1/.
 */
import AsyncStorage from "@react-native-async-storage/async-storage";
import * as SecureStore from "expo-secure-store";
import { Platform } from "react-native";
import {
  isOnline,
  markReachable,
  setSender,
  noteStockChange,
  scanItem,
  cacheItemsFromServer,
  cacheItemFromServer,
  offlineListItems,
  offlineGetItem,
  queueCreateItem,
  queueUpdateItem,
  queueQuickSale,
  queueSaleOrder,
  queueTrade,
  flushInBackground,
  queueCreateInvoice,
  getPendingInvoices,
  getPendingInvoice,
  isTempId,
  cacheDashboard,
  readCachedDashboard,
  forgetCheckout, queuePhotos, rememberCheckout,
} from "./offline";
import type { SortKey } from "../utils/inventorySort";
import { isConMode } from "./conMode";
import { cachedComps } from "./compsCache";
import { accountKey, OfflineStorageError, readAccountJSON, tempId, writeAccountJSON } from "./offline/store";
import {
  assertSession, captureSession, replaceSession, requireAccount, SessionChangedError, type SessionContext,
} from "./session";

export const API_BASE_URL =
  process.env.EXPO_PUBLIC_API_BASE_URL || "https://vendora.lexmakesit.com/api/v1";

const TOKEN_KEY = "vendora_access_token";
const REFRESH_TOKEN_KEY = "vendora_refresh_token";
const ACTIVE_CREDENTIAL_KEY = "vendora_active_credentials";
// The legacy profile is readable only if its user ID matches the stored token.
const CACHED_USER_KEY = "vendora_cached_user";

async function secureStorageAvailable(): Promise<boolean> {
  return Platform.OS !== "web" && (await SecureStore.isAvailableAsync());
}

async function readSecret(key: string): Promise<string | null> {
  if (await secureStorageAvailable()) return SecureStore.getItemAsync(key);
  return AsyncStorage.getItem(key);
}

async function writeSecret(key: string, value: string): Promise<void> {
  if (await secureStorageAvailable()) {
    await SecureStore.setItemAsync(key, value, {
      keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY,
    });
    await AsyncStorage.removeItem(key);
    return;
  }
  await AsyncStorage.setItem(key, value);
}

async function deleteSecret(key: string): Promise<void> {
  if (await secureStorageAvailable()) await SecureStore.deleteItemAsync(key);
  await AsyncStorage.removeItem(key);
}

// ─── Global 401 handler ─────────────────────────────
// Set by AuthProvider so any expired-token API call auto-signs out.
type UnauthorizedHandler = () => void;
let _unauthorizedHandler: UnauthorizedHandler | null = null;

export function onUnauthorized(handler: UnauthorizedHandler | null): void {
  _unauthorizedHandler = handler;
}

// ─── Token Management ────────────────────────────────

// Reads cannot see a half-written token pair. Writes already in progress finish
// before a newer login/logout writes; delayed refreshes cannot reenter it.
let credentialTail: Promise<unknown> = Promise.resolve();
function serializeCredentials<T>(operation: () => Promise<T>): Promise<T> {
  const next = credentialTail.then(operation);
  credentialTail = next.catch(() => undefined);
  return next;
}
function withCredentials<T>(session: SessionContext, operation: () => Promise<T>): Promise<T> {
  return serializeCredentials(() => {
    assertSession(session);
    return operation();
  });
}

type Tokens = { accessToken: string | null; refreshToken: string | null };
type CredentialRef = { key: string } | { legacy: Tokens } | { empty: true };
const refs = new WeakMap<SessionContext, CredentialRef>();
const emptyTokens: Tokens = { accessToken: null, refreshToken: null };

// Each login stores an atomic pair under a unique key. The active pointer is
// only a startup default; a mounted session keeps its own reference. Refresh
// and logout touch only that key, even if another browser tab signs in.
async function getCredentialRef(session: SessionContext): Promise<CredentialRef> {
  const known = refs.get(session);
  if (known) return known;
  const active = await readSecret(ACTIVE_CREDENTIAL_KEY);
  const ref: CredentialRef = active
    ? { key: active }
    : { legacy: { accessToken: await readSecret(TOKEN_KEY), refreshToken: await readSecret(REFRESH_TOKEN_KEY) } };
  refs.set(session, ref);
  return ref;
}

async function readTokens(ref: CredentialRef): Promise<Tokens> {
  if ("legacy" in ref) return ref.legacy;
  if ("empty" in ref) return emptyTokens;
  const raw = await readSecret(ref.key);
  return raw ? JSON.parse(raw) as Tokens : emptyTokens;
}

async function getTokens(session: SessionContext): Promise<Tokens> {
  const tokens = await withCredentials(session, async () => readTokens(await getCredentialRef(session)));
  assertSession(session);
  if (session.ownerId && tokenIdentity(tokens.accessToken) !== session.ownerId) {
    void closeCredentials(session).catch(() => undefined);
    _unauthorizedHandler?.();
    throw new SessionChangedError();
  }
  return tokens;
}

export async function getToken(session = captureSession()): Promise<string | null> {
  return (await getTokens(session)).accessToken;
}

export async function getRefreshToken(session = captureSession()): Promise<string | null> {
  return (await getTokens(session)).refreshToken;
}

export function activateAccount(ownerId: string, expected: SessionContext): void {
  assertSession(expected);
  const ref = refs.get(expected);
  const active = replaceSession(ownerId);
  if (ref) refs.set(active, ref);
}

export async function setToken(token: string): Promise<void> {
  await setSession(token, null);
}

export async function setSession(accessToken: string, refreshToken: string | null, session = replaceSession()): Promise<void> {
  assertSession(session);
  const ref = { key: `vendora_credentials_${tempId("session")}` };
  refs.set(session, ref);
  await withCredentials(session, async () => {
    await writeSecret(ref.key, JSON.stringify({ accessToken, refreshToken }));
    assertSession(session);
    await writeSecret(ACTIVE_CREDENTIAL_KEY, ref.key);
  });
  assertSession(session);
}

async function updateTokens(session: SessionContext, tokens: Tokens): Promise<void> {
  await withCredentials(session, async () => {
    const ref = await getCredentialRef(session);
    assertSession(session);
    if ("key" in ref) {
      // Do not resurrect a token another tab has already logged out.
      if (!(await readSecret(ref.key))) throw new SessionChangedError();
      assertSession(session);
      await writeSecret(ref.key, JSON.stringify(tokens));
    } else if ("legacy" in ref) {
      // Preserve pre-upgrade startup while this legacy session is still active.
      if (await readSecret(TOKEN_KEY) === ref.legacy.accessToken) {
        assertSession(session);
        if (tokens.accessToken) await writeSecret(TOKEN_KEY, tokens.accessToken);
        if (tokens.refreshToken) await writeSecret(REFRESH_TOKEN_KEY, tokens.refreshToken);
      }
      ref.legacy = tokens;
    }
  });
  assertSession(session);
}

function closeCredentials(session: SessionContext): Promise<Tokens> {
  assertSession(session);
  const closed = replaceSession();
  refs.set(closed, { empty: true });
  return serializeCredentials(async () => {
    const ref = refs.get(session);
    if (!ref) return emptyTokens;
    const tokens = await readTokens(ref);
    if (session.ownerId && tokens.accessToken && tokenIdentity(tokens.accessToken) !== session.ownerId) return emptyTokens;
    if ("key" in ref) {
      await deleteSecret(ref.key);
    } else if ("legacy" in ref && tokens.accessToken && await readSecret(TOKEN_KEY) === tokens.accessToken) {
      // Never delete a different tab's upgraded bundle or active pointer.
      await Promise.all([deleteSecret(TOKEN_KEY), deleteSecret(REFRESH_TOKEN_KEY)]);
    }
    return tokens;
  });
}

export async function clearToken(expected = captureSession()): Promise<void> {
  await closeCredentials(expected);
}

/** Read only claims from a token already in local credential storage. The
 * server still validates signatures; this only associates an offline profile
 * with that stored session. Works even when the access token has expired. */
function tokenIdentity(token: string | null): string | null {
  if (!token) return null;
  const segment = token.split(".")[1];
  if (!segment || !/^[\w-]+$/.test(segment)) return null;
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
  let decoded = "";
  let bits = 0;
  let buffer = 0;
  for (const char of segment) {
    buffer = (buffer << 6) | alphabet.indexOf(char);
    bits += 6;
    if (bits >= 8) {
      bits -= 8;
      decoded += String.fromCharCode((buffer >> bits) & 255);
    }
  }
  try {
    const claims = JSON.parse(decoded);
    return typeof claims.sub === "string" ? claims.sub : null;
  } catch {
    return null;
  }
}

export async function getCachedUser(session = captureSession()): Promise<User | null> {
  const identity = tokenIdentity(await getToken(session));
  assertSession(session);
  if (!identity) return null;
  try {
    // The older profile carries a user ID, unlike the legacy device-global
    // journals. It is safe only if the stored token proves the same owner.
    const raw = (await AsyncStorage.getItem(accountKey(identity, "auth:profile")))
      || await AsyncStorage.getItem(CACHED_USER_KEY);
    assertSession(session);
    const user = raw ? JSON.parse(raw) as User : null;
    return user?.id === identity ? user : null;
  } catch {
    assertSession(session);
    return null;
  }
}

// ─── HTTP Helpers ────────────────────────────────────

// true = refreshed, false = server rejected the refresh token,
// null = couldn't reach the server (keep the session; it may still be valid).
let refreshInFlight: { session: SessionContext; result: Promise<boolean | null> } | null = null;

async function refreshAccessToken(session: SessionContext): Promise<boolean | null> {
  assertSession(session);
  if (refreshInFlight?.session === session) return refreshInFlight.result;
  const result = (async () => {
    const refreshToken = await getRefreshToken(session);
    assertSession(session);
    if (!refreshToken) return false;
    try {
      const response = await fetch(`${API_BASE_URL}/auth/refresh`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: refreshToken }),
      });
      assertSession(session);
      if (response.status === 401 || response.status === 403) return false;
      if (!response.ok) return null;
      const tokens = (await response.json()) as TokenResponse;
      assertSession(session);
      if (session.ownerId && tokenIdentity(tokens.access_token) !== session.ownerId) throw new SessionChangedError();
      await updateTokens(session, { accessToken: tokens.access_token, refreshToken: tokens.refresh_token });
      return true;
    } catch (error) {
      assertSession(session);
      if (error instanceof SessionChangedError) throw error;
      return null;
    }
  })();
  refreshInFlight = { session, result };
  try {
    return await result;
  } finally {
    if (refreshInFlight?.result === result) refreshInFlight = null;
  }
}

const PUBLIC_AUTH = new Set(["/auth/login", "/auth/register", "/auth/forgot-password", "/auth/reset-password"]);

class ConnectionError extends Error {}

export async function request<T>(
  path: string,
  options: RequestInit = {},
  allowRefresh = true,
  session = captureSession(),
): Promise<T> {
  const publicAuth = PUBLIC_AUTH.has(path);
  const token = publicAuth ? null : await getToken(session);
  assertSession(session);
  const isFormData =
    typeof FormData !== "undefined" && options.body instanceof FormData;
  const headers: Record<string, string> = {
    ...(options.headers as Record<string, string>),
  };
  if (!isFormData && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
  }

  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, { ...options, headers });
  } catch (error) {
    assertSession(session);
    throw new ConnectionError(error instanceof Error ? error.message : "Network request failed.");
  }
  markReachable();
  assertSession(session);

  if (response.status === 401 && token && !publicAuth) {
    if (allowRefresh && (!path.startsWith("/auth/") || path === "/auth/me")) {
      // A parallel request may already have finished rotating this token.
      const latestToken = await getToken(session);
      assertSession(session);
      const refreshed = latestToken !== token || await refreshAccessToken(session);
      assertSession(session);
      if (refreshed) return request<T>(path, options, false, session);
      if (refreshed === null) {
        throw new ConnectionError("Could not reach Resqlo. Check your connection.");
      }
    }
    // Invalidate immediately; no old callback may clear or sign out a new user.
    const cleared = clearToken(session);
    _unauthorizedHandler?.();
    try {
      await cleared;
    } catch {
      // The in-process session is already invalidated, even if storage failed.
    }
    throw new ApiError("Your session expired. Please sign in again.", 401);
  }

  const contentType = response.headers.get("content-type");
  const isJson = contentType && contentType.includes("application/json");
  let responseText: string;
  try {
    responseText = await response.text();
  } catch (error) {
    assertSession(session);
    if (!response.ok) throw new ApiError(`Request failed (${response.status})`, response.status);
    throw new ConnectionError(error instanceof Error ? error.message : "Could not read the response.");
  }
  assertSession(session);
  let data: any;

  if (isJson) {
    try {
      data = responseText ? JSON.parse(responseText) : {};
    } catch (e) {
      console.error("Failed to parse JSON response:", e);
      if (!response.ok) throw new ApiError(`Request failed (${response.status})`, response.status);
      throw new ConnectionError("Invalid JSON response from server");
    }
  } else {
    // Non-JSON response (e.g. 500 HTML error or 404 text)
    if (!response.ok) {
      throw new ApiError(responseText || `Request failed (${response.status})`, response.status);
    }
    // If OK but not JSON (e.g. text/csv, 204 empty), return text content
    return responseText as unknown as T;
  }

  if (!response.ok) {
    const message =
      typeof data.detail === "string"
        ? data.detail
        : data?.detail?.message || `Request failed (${response.status})`;
    throw new ApiError(message, response.status, data?.detail);
  }

  if (options.method && options.method !== "GET" && STOCK_CHANGED_ELSEWHERE.test(`${options.method} ${path}`)) {
    stockListeners.forEach((listener) => listener());
  }
  return data as T;
}

// Writes whose full effect only the server knows (new IDs, refunds, imports). Sales and
// edits are applied to the phone's scan index directly, so they never cost a download.
const STOCK_CHANGED_ELSEWHERE = /^DELETE \/inventory|^POST \/(inventory|trades)$|\/refund|\/bulk-|import|\/status$|\/barcodes?|barcode-rules|\/sync|\/restocks?(\/|$)|\/identifier$|\/units|\/restore$/;
const stockListeners = new Set<() => void>();
export function onStockChangedElsewhere(listener: () => void): () => void {
  stockListeners.add(listener);
  return () => { stockListeners.delete(listener); };
}

export class ApiError extends Error {
  status: number;
  detail: any;
  constructor(message: string, status: number, detail?: any) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

// ─── Offline wiring ──────────────────────────────────
export function isNetworkError(e: unknown): boolean {
  return e instanceof ConnectionError;
}

async function bestEffortCache(session: SessionContext, persist: () => Promise<void>): Promise<void> {
  try {
    await persist();
  } catch (error) {
    if (!(error instanceof OfflineStorageError)) throw error;
  }
  assertSession(session);
}

// Let the offline sync runner replay queued mutations through the authed client.
setSender((path, method, body, session) =>
  request(path, {
    method,
    body: body != null ? JSON.stringify(body) : undefined,
  }, true, session),
);

// ─── Auth Endpoints ──────────────────────────────────

export interface User {
  id: string;
  email: string;
  business_name: string | null;
  profile_picture: string | null;  // base64 data URL (business icon)
  business_address: string | null;
  business_phone: string | null;
  invoice_accent_color: string | null;  // hex, e.g. #3B7BDB
  /** Default sales tax percent for checkout, e.g. "6.625". */
  sales_tax_rate?: string | null;
  /** When the current show began (end-of-show summary counts from it). */
  show_started_at?: string | null;
  subscription_tier: string;
  is_partner: boolean;
  created_at: string;
  updated_at: string;
}

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
}

export async function register(
  email: string,
  password: string,
  businessName?: string
): Promise<User> {
  return request<User>("/auth/register", {
    method: "POST",
    body: JSON.stringify({
      email,
      password,
      business_name: businessName || null,
    }),
  });
}

export async function login(
  email: string,
  password: string
): Promise<TokenResponse> {
  return request<TokenResponse>("/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
  });
}

export async function logoutSession(pushToken?: string | null): Promise<void> {
  const { refreshToken, accessToken } = await closeCredentials(captureSession());
  // Only the credentials captured from the closed session may be used for
  // remote cleanup. Neither response is allowed to alter a newer session.
  if (accessToken && pushToken) {
    try {
      await fetch(`${API_BASE_URL}/devices/push-token/remove`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${accessToken}` },
        body: JSON.stringify({ token: pushToken }),
      });
    } catch {
      // Best effort.
    }
  }
  if (refreshToken) {
    try {
      await fetch(`${API_BASE_URL}/auth/logout`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: refreshToken }),
      });
    } catch {
      // Local credential removal remains authoritative when offline.
    }
  }
}

export async function deleteAccount(password: string): Promise<{ message: string }> {
  return request<{ message: string }>("/auth/account", {
    method: "DELETE",
    body: JSON.stringify({ password, confirmation: "DELETE" }),
  });
}

export async function requestPasswordReset(
  email: string
): Promise<{ message: string }> {
  return request<{ message: string }>("/auth/forgot-password", {
    method: "POST",
    body: JSON.stringify({ email }),
  });
}

export async function resetPassword(
  token: string,
  password: string
): Promise<{ message: string }> {
  return request<{ message: string }>("/auth/reset-password", {
    method: "POST",
    body: JSON.stringify({ token, password }),
  });
}

export async function getMe(session = captureSession()): Promise<User> {
  const user = await request<User>("/auth/me", {}, true, session);
  assertSession(session);
  if (typeof user?.id === "string") {
    await withCredentials(session, async () => {
      const identity = tokenIdentity((await readTokens(await getCredentialRef(session))).accessToken);
      assertSession(session);
      if (identity && user.id === identity) {
        await AsyncStorage.setItem(accountKey(identity, "auth:profile"), JSON.stringify(user)).catch(() => undefined);
      }
    });
  }
  assertSession(session);
  return user;
}

export interface ProfilePatch {
  business_name?: string | null;
  profile_picture?: string | null;
  business_address?: string | null;
  business_phone?: string | null;
  invoice_accent_color?: string | null;
  sales_tax_rate?: string | null;
}

export async function updateProfile(
  businessNameOrPatch?: string | null | ProfilePatch,
  profilePicture?: string | null
): Promise<User> {
  // Back-compatible: (businessName, profilePicture) OR a partial patch object.
  const body: ProfilePatch =
    businessNameOrPatch && typeof businessNameOrPatch === "object"
      ? businessNameOrPatch
      : { business_name: businessNameOrPatch as string | null | undefined, profile_picture: profilePicture };
  return request<User>("/auth/profile", { method: "PATCH", body: JSON.stringify(body) });
}

export interface InvoicePdfResponse {
  pdf_base64: string;
  filename: string;
}

export async function exportInvoicePdf(
  invoiceId: string
): Promise<InvoicePdfResponse> {
  return request<InvoicePdfResponse>(`/invoices/${invoiceId}/pdf`);
}

// ─── Inventory Endpoints ─────────────────────────────

/** A single size/quantity pair for clothing variants. */
export interface SizeVariant {
  size: string;
  quantity: number;
}

export interface EstimateOption {
  id: string;
  title: string;
  image_url: string | null;
  price: string | null;
}

export interface InventoryItem {
  /** Each single one has its own number. */
  track_units?: boolean;
  estimate_options?: EstimateOption[] | null;
  estimate_hint?: string | null;
  estimate?: {
    source_name?: string | null;
    sources?: { name: string; price: string; url: string | null; date: string | null }[] | null;
    matched_title?: string | null;
    matched_image?: string | null;
    low: string;
    high: string;
    value: string;
    listing_count: number;
    kind: "active_asks" | "sold" | "store" | "market" | "retail";
    checked_at: string;
  } | null;
  id: string;
  user_id: string;
  name: string;
  category: string | null;
  sku: string | null;
  upc: string | null;
  size: string | null;
  color: string | null;
  condition: string | null;
  serial_number: string | null;
  custom_attributes: Record<string, any> | null;
  buy_price: string | null;
  expected_sell_price: string | null;
  actual_sell_price: string | null;
  platform: string | null;
  status: string;
  photo_front_url: string | null;
  photo_back_url: string | null;
  quantity: number;
  vendor_name: string | null;
  notes: string | null;
  source: string | null;
  external_id: string | null;
  created_at: string;
  updated_at: string;
  /** Local-only: set on records created/edited offline and awaiting sync. */
  _pending?: boolean;
}

export interface InventoryActivityEntry {
  id: string;
  inventory_item_id: string;
  delta_quantity: number;
  quantity_after: number;
  event_type: string;
  source_type: string | null;
  source_id: string | null;
  created_at: string;
}

export interface PaginatedItems {
  items: InventoryItem[];
  total: number;
  page: number;
  per_page: number;
  pages: number;
}

export interface CreateItemPayload {
  /** The same id again returns the item already made. */
  client_request_id?: string;
  name: string;
  category?: string;
  sku?: string;
  upc?: string;
  size?: string;
  color?: string;
  condition?: string;
  serial_number?: string;
  custom_attributes?: Record<string, any>;
  buy_price?: string;
  expected_sell_price?: string;
  actual_sell_price?: string;
  platform?: string;
  quantity?: number;
  vendor_name?: string;
  notes?: string;
}

export interface ListItemsParams {
  page?: number;
  perPage?: number;
  q?: string;
  status?: string;
  source?: string;
  availableOnly?: boolean;
  /** Exact barcode match (scan to sell). */
  upc?: string;
  /** Sort menu order; server default is newest. */
  sort?: SortKey;
  /** Only items with no buy price. */
  missingCost?: boolean;
  missingPrice?: boolean;
  needsMatch?: boolean;
}

export async function listItems(
  pageOrParams: number | ListItemsParams = 1,
  perPage = 20
): Promise<PaginatedItems> {
  const session = captureSession();
  let page: number;
  let params: ListItemsParams;

  if (typeof pageOrParams === "number") {
    page = pageOrParams;
    params = { page, perPage };
  } else {
    params = pageOrParams;
    page = params.page ?? 1;
    perPage = params.perPage ?? 20;
  }

  const normalized: ListItemsParams = { ...params, page, perPage };

  const qs = new URLSearchParams();
  qs.set("page", String(page));
  qs.set("per_page", String(perPage));
  if (params.q) qs.set("q", params.q);
  if (params.status) qs.set("status", params.status);
  if (params.source) qs.set("source", params.source);
  if (params.availableOnly) qs.set("available_only", "true");
  if (params.upc) qs.set("upc", params.upc);
  if (params.missingCost) qs.set("missing_cost", "true");
  if (params.needsMatch) qs.set("needs_match", "true");
  if (params.missingPrice) qs.set("missing_price", "true");
  if (params.sort && params.sort !== "newest") qs.set("sort", params.sort);

  if (!isOnline()) return offlineListItems(normalized, session);
  try {
    const res = await request<PaginatedItems>(`/inventory?${qs.toString()}`, {}, true, session);
    await bestEffortCache(session, () => cacheItemsFromServer(res.items, session));
    assertSession(session);
    return res;
  } catch (e) {
    if (isNetworkError(e)) return offlineListItems(normalized, session);
    throw e;
  }
}

export async function answerEstimate(id: string, optionId: string | null): Promise<InventoryItem> {
  const session = captureSession();
  if (!isOnline()) throw new Error("Offline");
  const item = await request<InventoryItem>(`/inventory/${id}/estimate/answer`, {
    method: "POST",
    body: JSON.stringify({ option_id: optionId }),
  }, true, session);
  await bestEffortCache(session, () => cacheItemFromServer(item, session));
  assertSession(session);
  return item;
}

export async function getItem(id: string): Promise<InventoryItem> {
  const session = captureSession();
  if (!isOnline() || isTempId(id)) {
    const cached = await offlineGetItem(id, session);
    assertSession(session);
    if (cached) return cached;
  }
  try {
    const item = await request<InventoryItem>(`/inventory/${id}`, {}, true, session);
    await bestEffortCache(session, () => cacheItemFromServer(item, session));
    assertSession(session);
    return item;
  } catch (e) {
    if (isNetworkError(e)) {
      const cached = await offlineGetItem(id, session);
      assertSession(session);
      if (cached) return cached;
    }
    throw e;
  }
}

export interface LastSale {
  unit_price: string;
  sold_at: string;
  quantity: number;
  /** this_item, or the same product sold as another item (SKU, then name). */
  match: "this_item" | "same_sku" | "same_name";
}

/** What this product last sold for (your own sales). null if never, or offline. */
export async function getLastSale(id: string): Promise<LastSale | null> {
  if (!isOnline() || isTempId(id)) return null;
  try {
    const sale = await request<LastSale | null>(`/inventory/${id}/last-sale`);
    // Only trust a real price and date; anything else (old server, proxy page) means "unknown".
    const valid =
      !!sale && typeof sale === "object" && !Number.isNaN(Number(sale.unit_price)) && Number(sale.unit_price) > 0 &&
      !Number.isNaN(new Date(sale.sold_at).getTime());
    return valid ? sale : null;
  } catch {
    return null;
  }
}

export async function getItemActivity(
  id: string,
  limit = 25
): Promise<InventoryActivityEntry[]> {
  return request<InventoryActivityEntry[]>(`/inventory/${id}/activity?limit=${limit}`);
}

export async function createItem(
  payload: CreateItemPayload
): Promise<InventoryItem> {
  const session = captureSession();
  payload = { ...payload, client_request_id: payload.client_request_id ?? requestKey("item") };
  if (!isOnline()) return queueCreateItem(payload, session);
  try {
    const item = await request<InventoryItem>("/inventory", {
      method: "POST",
      body: JSON.stringify(payload),
    }, true, session);
    await bestEffortCache(session, () => cacheItemFromServer(item, session));
    await bestEffortCache(session, () => noteStockChange({ kind: "create_item", body: scanItem(item) }, session));
    assertSession(session);
    return item;
  } catch (e) {
    if (isNetworkError(e)) return queueCreateItem(payload, session);
    throw e;
  }
}

export type UpdateItemPayload = Partial<CreateItemPayload> & {
  /** Stock the user saw when editing began; the server applies only their change. */
  expected_quantity?: number;
  /** The same for sizes. */
  expected_variants?: SizeVariant[];
};

export async function updateItem(
  id: string,
  payload: UpdateItemPayload
): Promise<InventoryItem> {
  const session = captureSession();
  if (payload.quantity != null || payload.custom_attributes?.variants) {
    payload = { ...payload, client_request_id: payload.client_request_id ?? requestKey("edit") };
  }
  if (!isOnline()) return queueUpdateItem(id, payload, session);
  try {
    const item = await request<InventoryItem>(`/inventory/${id}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }, true, session);
    await bestEffortCache(session, () => cacheItemFromServer(item, session));
    if (payload.quantity != null) {
      await bestEffortCache(session, () =>
        noteStockChange({ kind: "update_item", body: { item_id: id, quantity: item.quantity } }, session));
    }
    assertSession(session);
    return item;
  } catch (e) {
    if (isNetworkError(e)) return queueUpdateItem(id, payload, session);
    throw e;
  }
}

export async function deleteItem(id: string): Promise<void> {
  return request<void>(`/inventory/${id}`, { method: "DELETE" });
}

export interface BulkDeleteResult {
  deleted: number;
  source_removed: number;
  source_unsupported: number;
  source_note: string;
}

export async function bulkDeleteItems(
  itemIds: string[],
  deleteFromSource = false
): Promise<BulkDeleteResult> {
  return request<BulkDeleteResult>("/inventory/bulk-delete", {
    method: "POST",
    body: JSON.stringify({ item_ids: itemIds, delete_from_source: deleteFromSource }),
  });
}

export interface BulkUpdatePayload {
  list_price?: { mode: "set" | "percent" | "amount"; value: number };
  buy_price?: number;
  category?: string;
  platform?: string;
  status?: "in_stock" | "listed";
}

export interface BulkUpdateResult {
  updated: number;
  skipped: { id: string; reason: string }[];
}

export async function bulkUpdateItems(
  itemIds: string[],
  changes: BulkUpdatePayload
): Promise<BulkUpdateResult> {
  return request<BulkUpdateResult>("/inventory/bulk-update", {
    method: "POST",
    body: JSON.stringify({ item_ids: itemIds, ...changes }),
  });
}

export async function updateItemStatus(
  id: string,
  status: string
): Promise<InventoryItem> {
  return request<InventoryItem>(`/inventory/${id}/status`, {
    method: "PATCH",
    body: JSON.stringify({ status }),
  });
}

/**
 * Upload front and/or back photos for an inventory item (base64 data URLs).
 * Without signal, or when the upload is cut off, they wait on this phone and go up later.
 */
export async function uploadItemPhotos(
  id: string,
  photoFront?: string | null,
  photoBack?: string | null
): Promise<InventoryItem | null> {
  const session = captureSession();
  const later = async () => { await queuePhotos(id, photoFront, photoBack, session); return null; };
  if (isTempId(id) || !isOnline()) return later();
  try {
    return await request<InventoryItem>(`/inventory/${id}/photos`, {
      method: "PATCH",
      body: JSON.stringify({ photo_front: photoFront ?? null, photo_back: photoBack ?? null }),
    }, true, session);
  } catch (e) {
    if (isNetworkError(e) || (e as { status?: number }).status! >= 500) return later();
    throw e;
  }
}

export interface ImportPreviewRow {
  /** Import row id; target of updateInventoryImportRow. */
  id: string | null;
  row_number: number;
  action: string | null;
  inventory_item_id: string | null;
  mapped_data: Record<string, any> | null;
  match_key: string | null;
  match_value: string | null;
  error_message: string | null;
}

export interface InventoryImportPreview {
  job_id: string;
  status: string;
  filename: string | null;
  detected_mapping: Record<string, string>;
  rows: ImportPreviewRow[];
  total_rows: number;
  rows_to_create: number;
  rows_to_update: number;
  rows_to_skip: number;
  rows_errored: number;
}

export interface InventoryImportCommit {
  job_id: string;
  status: string;
  rows_created: number;
  rows_updated: number;
  rows_skipped: number;
  rows_errored: number;
}

export interface InventoryImportIssue {
  row: number;
  message: string;
}

export interface InventoryImportResult {
  dry_run: boolean;
  rows_seen: number;
  rows_importable: number;
  created: number;
  updated: number;
  skipped: number;
  errors: InventoryImportIssue[];
  warnings: InventoryImportIssue[];
  sample_items: Record<string, any>[];
}

export async function previewInventoryImport(
  formData: FormData
): Promise<InventoryImportPreview> {
  return request<InventoryImportPreview>("/inventory/imports/preview", {
    method: "POST",
    body: formData,
  });
}

/**
 * Preview a spreadsheet too big for one request: upload it in chunks, then
 * build the preview server-side. A failed chunk is retried, and the server
 * ignores a chunk it already has, so a flaky connection can't corrupt it.
 */
export async function previewInventoryImportChunked(
  file: { uri: string; name: string; size: number },
  readChunk: (uri: string, offset: number, length: number) => Promise<string>,
  onProgress?: (fraction: number) => void,
  onPhotos?: (done: number, total: number) => void,
  pollMs = 1000
): Promise<InventoryImportPreview> {
  const started = await request<{ upload_id: string; chunk_bytes: number }>("/inventory/imports/uploads", {
    method: "POST",
    body: JSON.stringify({ filename: file.name, size: file.size }),
  });
  const chunkBytes = started.chunk_bytes;
  const total = Math.max(1, Math.ceil(file.size / chunkBytes));
  for (let index = 0; index < total; index += 1) {
    const data = await readChunk(file.uri, index * chunkBytes, chunkBytes);
    const send = () =>
      request(`/inventory/imports/uploads/${started.upload_id}`, {
        method: "PUT",
        body: JSON.stringify({ index, data }),
      });
    try {
      await send();
    } catch (error) {
      if (error instanceof ApiError && error.status < 500) throw error;
      await send();
    }
    onProgress?.((index + 1) / total);
  }
  const finished = await request<InventoryImportPreview | { job_id: string; status: "pending" }>(
    `/inventory/imports/uploads/${started.upload_id}/preview`,
    { method: "POST", body: JSON.stringify({ filename: file.name }) }
  );
  if (finished.status !== "pending") return finished as InventoryImportPreview;
  return waitForImportPreview(finished.job_id, onPhotos, pollMs);
}

export async function previewInventoryImportFromLink(
  url: string,
  onPhotos?: (done: number, total: number) => void,
  pollMs = 1000
): Promise<InventoryImportPreview> {
  let job: { job_id: string; status: "pending" };
  try {
    job = await request("/inventory/imports/link", {
      method: "POST",
      body: JSON.stringify({ url }),
    });
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 405)) {
      throw new ApiError("Spreadsheet link previews are unavailable. Please update and try again.", error.status);
    }
    throw error;
  }
  return waitForImportPreview(job.job_id, onPhotos, pollMs);
}

export interface ImportJobStatus {
  id: string;
  status: "pending" | "previewed" | "committed" | "failed";
  progress?: { done: number; total: number } | null;
  error?: string | null;
}

/** Poll the background job and retry interrupted reads without starting a new import. */
export async function waitForImportPreview(
  jobId: string,
  onPhotos?: (done: number, total: number) => void,
  pollMs = 1000
): Promise<InventoryImportPreview> {
  const session = captureSession();
  const pause = () => new Promise((resolve) => setTimeout(resolve, pollMs));
  async function read<T>(path: string): Promise<T> {
    for (let retries = 0; ; retries += 1) {
      try {
        return await request<T>(path, {}, true, session);
      } catch (error) {
        // The import keeps running on the server, so ride out a dropped connection or a restarting server.
        const passing = isNetworkError(error) || (error instanceof ApiError && error.status >= 502);
        if (!passing || retries >= 8) throw error;
        await new Promise((resolve) => setTimeout(resolve, pollMs * Math.min(retries + 1, 5)));
      }
    }
  }

  for (;;) {
    const job = await read<ImportJobStatus>(`/inventory/imports/${jobId}`);
    if (job.status === "failed") throw new ApiError(job.error || "Couldn't read this spreadsheet.", 400);
    if (job.status !== "pending") break;
    if (job.progress) onPhotos?.(job.progress.done, job.progress.total);
    await pause();
  }
  return read<InventoryImportPreview>(`/inventory/imports/${jobId}/preview`);
}

export function getInventoryImportPreview(jobId: string): Promise<InventoryImportPreview> {
  return request<InventoryImportPreview>(`/inventory/imports/${jobId}/preview`);
}

export async function importInventoryFile(
  file: { uri: string; name: string; mimeType?: string },
  dryRun = false
): Promise<InventoryImportResult> {
  const formData = new FormData();
  formData.append("file", {
    uri: file.uri,
    name: file.name,
    type: file.mimeType || "text/csv",
  } as any);

  return request<InventoryImportResult>(
    `/inventory/import/file?dry_run=${dryRun ? "true" : "false"}`,
    {
      method: "POST",
      body: formData,
    }
  );
}

export type SalesPlatform = "poshmark" | "mercari" | "whatnot" | "depop" | "other_csv";

export interface SalesImportResult {
  platform: SalesPlatform;
  dry_run: boolean;
  columns: Record<string, string>;
  rows: number;
  new_sales: number;
  duplicates: number;
  imported: number;
  gross_total: string;
  fee_total: string;
  missing_dates: number;
  errors: { row: number; reason: string }[];
}

/** Preview (dryRun) or import sales from a marketplace sales-report CSV. */
export async function importSalesCsv(
  file: { uri: string; name: string; mimeType?: string },
  platform: SalesPlatform,
  dryRun: boolean
): Promise<SalesImportResult> {
  const formData = new FormData();
  if (Platform.OS === "web") {
    const blob = await fetch(file.uri).then((response) => response.blob());
    formData.append("file", blob, file.name);
  } else {
    formData.append("file", { uri: file.uri, name: file.name, type: file.mimeType || "text/csv" } as any);
  }
  return request<SalesImportResult>(
    `/transactions/import/sales?platform=${platform}&dry_run=${dryRun ? "true" : "false"}&${ownClock()}`,
    { method: "POST", body: formData }
  );
}

export type ImportRowEditableField =
  | "name" | "category" | "sku" | "upc" | "size" | "color" | "condition" | "quantity"
  | "buy_price" | "expected_sell_price" | "notes";

/** Edit (data) or discard/restore (skip) one previewed import row. Validated server-side. */
export async function updateInventoryImportRow(
  jobId: string,
  rowId: string,
  body: { data?: Partial<Record<ImportRowEditableField, string | number | null>>; skip?: boolean }
): Promise<ImportPreviewRow> {
  return request<ImportPreviewRow>(`/inventory/imports/${jobId}/rows/${rowId}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });
}

export async function commitInventoryImport(
  jobId: string
): Promise<InventoryImportCommit> {
  return request<InventoryImportCommit>(`/inventory/imports/${jobId}/commit`, {
    method: "POST",
  });
}

// ─── Barcode control ───────────────────────────────────

export interface BarcodeResolution {
  code: string;
  matched_by: "label" | "linked" | "upc" | "sku" | null;
  rule_name: string | null;
  item: InventoryItem | null;
  /** The exact size the label is for. */
  size?: string | null;
  /** The one physical unit whose own sticker this is. */
  unit?: string | null;
  /** Why that unit can't be sold, like when it already was. */
  unit_problem?: string | null;
}

export interface BarcodeRuleInput {
  name: string;
  prefix?: string | null;
  suffix?: string | null;
  min_length?: number | null;
  max_length?: number | null;
  strip_prefix?: boolean;
  strip_suffix?: boolean;
  slice_start?: number | null;
  slice_length?: number | null;
  lookup_field?: "auto" | "sku" | "upc" | "linked";
  enabled?: boolean;
}

export interface BarcodeRule extends Required<BarcodeRuleInput> {
  id: string;
  position: number;
}

export interface LinkedBarcode {
  code: string;
  inventory_item_id: string;
}

/** What a scanned code means for this seller: label QR, rules, links, UPC, SKU. */
export async function resolveBarcode(code: string): Promise<BarcodeResolution> {
  return request<BarcodeResolution>(`/scan/resolve?code=${encodeURIComponent(code)}`);
}

export async function listBarcodeRules(): Promise<BarcodeRule[]> {
  return request<BarcodeRule[]>("/scan/rules");
}

export async function createBarcodeRule(body: BarcodeRuleInput): Promise<BarcodeRule> {
  return request<BarcodeRule>("/scan/rules", { method: "POST", body: JSON.stringify(body) });
}

export async function updateBarcodeRule(id: string, body: BarcodeRuleInput): Promise<BarcodeRule> {
  return request<BarcodeRule>(`/scan/rules/${id}`, { method: "PUT", body: JSON.stringify(body) });
}

export async function deleteBarcodeRule(id: string): Promise<void> {
  await request<void>(`/scan/rules/${id}`, { method: "DELETE" });
}

export async function reorderBarcodeRules(ids: string[]): Promise<BarcodeRule[]> {
  return request<BarcodeRule[]>("/scan/rules/order", { method: "POST", body: JSON.stringify({ ids }) });
}

export async function listItemBarcodes(itemId: string): Promise<LinkedBarcode[]> {
  return request<LinkedBarcode[]>(`/inventory/${itemId}/barcodes`);
}

/** Teach Resqlo that a store's own barcode means this item. */
export async function linkBarcode(itemId: string, code: string, replace = false): Promise<LinkedBarcode> {
  return request<LinkedBarcode>(`/inventory/${itemId}/barcodes`, {
    method: "POST",
    body: JSON.stringify({ code, replace }),
  });
}

export async function unlinkBarcode(itemId: string, code: string): Promise<void> {
  await request<void>(`/inventory/${itemId}/barcodes/${encodeURIComponent(code)}`, { method: "DELETE" });
}

export interface CatalogProduct {
  rq_code: string;
  style_code: string;
  size: string | null;
  name: string;
  brand: string | null;
  category: string | null;
  color: string | null;
  times_confirmed: number;
}

export interface CatalogStats {
  products: number;
  styles: number;
  barcodes: number;
}

/** The item's Resqlo code: one code per product (style + size), the same in every store. */
export async function getResqloCode(itemId: string): Promise<CatalogProduct> {
  return request<CatalogProduct>(`/inventory/${itemId}/rq-code`, { method: "POST" });
}

export async function lookupCatalog(code: string): Promise<CatalogProduct> {
  return request<CatalogProduct>(`/catalog/${encodeURIComponent(code)}`);
}

export async function getCatalogStats(): Promise<CatalogStats> {
  return request<CatalogStats>("/catalog/stats");
}

// Catalog admin: fix wrong entries in the shared Resqlo catalog.
export interface AdminCatalogProduct extends CatalogProduct {
  barcodes: string[];
}

export interface AdminCatalogUpdate {
  name: string;
  style_code: string;
  size: string | null;
  brand: string | null;
  category: string | null;
  color: string | null;
}

/** Whether this account may fix the shared catalog. False when offline or on error. */
export async function isCatalogAdmin(): Promise<boolean> {
  try {
    return (await request<{ admin: boolean }>("/catalog/admin/access")).admin;
  } catch {
    return false;
  }
}

export async function searchCatalogAdmin(q: string): Promise<AdminCatalogProduct[]> {
  return request<AdminCatalogProduct[]>(`/catalog/admin/products?q=${encodeURIComponent(q)}`);
}

export async function updateCatalogProduct(rqCode: string, body: AdminCatalogUpdate): Promise<AdminCatalogProduct> {
  return request<AdminCatalogProduct>(`/catalog/admin/products/${encodeURIComponent(rqCode)}`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

export async function deleteCatalogProduct(rqCode: string): Promise<void> {
  await request<void>(`/catalog/admin/products/${encodeURIComponent(rqCode)}`, { method: "DELETE" });
}

export async function unlinkCatalogBarcode(code: string): Promise<void> {
  await request<void>(`/catalog/admin/barcodes/${encodeURIComponent(code)}`, { method: "DELETE" });
}

// ─── Transaction Endpoints ───────────────────────────

export interface Transaction {
  id: string;
  user_id: string;
  item_id: string | null;
  invoice_id: string | null;
  method: string;
  status: string;
  gross_amount: string;
  fee_amount: string;
  net_amount: string;
  quantity: number;
  external_reference_id: string | null;
  notes: string | null;
  is_refund: boolean;
  original_transaction_id: string | null;
  /** Shared by every line of one multi-item checkout. */
  order_id?: string | null;
  /** Order discount allocated to this line (gross_amount is already after it). */
  discount_amount?: string;
  /** Sales tax collected on this line; not revenue, not profit. */
  tax_amount?: string;
  variant_size?: string | null;
  /** Cost of goods frozen on the sale (refunds carry negative cost). */
  cost_amount?: string | null;
  created_at: string;
  updated_at: string;
}

export interface SaleOrderLine {
  item_id: string;
  quantity: number;
  /** Agreed price per unit (after haggling), as "0.00". */
  unit_price: string;
  /** Size variant sold, for items with custom_attributes.variants. */
  size?: string;
  /** Numbers scanned off single units. */
  units?: string[];
}

export interface PaymentPart {
  method: string;
  amount: string;
}

export interface CreateSaleOrderPayload {
  lines: SaleOrderLine[];
  /** One method for the whole total, OR `payments` (parts summing to the total). */
  method?: string;
  payments?: PaymentPart[];
  fee_amount?: string;
  discount_amount?: string;
  discount_percent?: string;
  /** Sales tax percent, e.g. "6.625". */
  tax_rate?: string;
  notes?: string;
  /** Idempotency key reused by the first POST and the offline outbox. */
  client_request_id?: string;
  /** The buyer, picked at checkout. */
  customer_id?: string;
}

export interface SaleOrder {
  order_id: string;
  subtotal_amount?: string;
  discount_amount?: string;
  /** Revenue after discount, excluding tax. */
  gross_amount: string;
  tax_amount?: string;
  /** What the customer paid (gross + tax). */
  total_amount?: string;
  payments?: PaymentPart[];
  created_at?: string;
  fee_amount: string;
  net_amount: string;
  transactions: Transaction[];
  /** True when queued on the device and not yet confirmed by the server. */
  pending?: boolean;
}

export interface PaginatedTransactions {
  items: Transaction[];
  total: number;
  page: number;
  per_page: number;
  pages: number;
}

export interface CreateTransactionPayload {
  item_id?: string;
  method: string;
  gross_amount: string;
  fee_amount?: string;
  quantity?: number;
  external_reference_id?: string;
  notes?: string;
  /** Idempotency key reused by the first POST and the offline outbox. */
  client_request_id?: string;
}

/** Con Mode: the receipt comes from the local journal; the send happens right after. */
async function instant<T>(queued: Promise<T>): Promise<T> {
  const result = await queued;
  flushInBackground();
  return result;
}

export async function createTransaction(
  payload: CreateTransactionPayload
): Promise<Transaction> {
  const session = captureSession();
  const body = { ...payload, client_request_id: payload.client_request_id ?? requestKey("sale") };
  if (!isOnline()) return queueQuickSale(body, session);
  if (isConMode()) return instant(queueQuickSale(body, session));
  try {
    const sale = await request<Transaction>("/transactions", {
      method: "POST",
      body: JSON.stringify(body),
    }, true, session);
    await bestEffortCache(session, () => noteStockChange({ kind: "quick_sale", body }, session));
    return sale;
  } catch (e) {
    if (isNetworkError(e)) return queueQuickSale(body, session);
    throw e;
  }
}

/** Take a whole sale back, every line or none. Safe to repeat after a lost reply. */
export async function undoSaleOrder(orderId: string): Promise<SaleOrder> {
  return request<SaleOrder>(`/transactions/order/${orderId}/undo`, { method: "POST", body: "{}" });
}

/** Record a multi-item checkout all-or-nothing (queued as one unit offline). */
export async function createSaleOrder(payload: CreateSaleOrderPayload): Promise<SaleOrder> {
  const session = captureSession();
  const body = { ...payload, client_request_id: payload.client_request_id ?? requestKey("order") };
  if (!isOnline()) return queueSaleOrder(body, session);
  if (isConMode()) return instant(queueSaleOrder(body, session));
  await bestEffortCache(session, () => rememberCheckout(body, session));
  try {
    const order = await request<SaleOrder>("/transactions/order", {
      method: "POST",
      body: JSON.stringify(body),
    }, true, session);
    await bestEffortCache(session, () => noteStockChange({ kind: "sale_order", body }, session));
    return order;
  } catch (e) {
    if (isNetworkError(e)) return await queueSaleOrder(body, session);
    throw e;
  } finally {
    await bestEffortCache(session, () => forgetCheckout(body.client_request_id, session));
  }
}

export interface TradeGivePayload { item_id: string; quantity?: number; size?: string; value: string }
export interface TradeGetPayload {
  name: string; size?: string; upc?: string; sku?: string; category?: string; condition?: string;
  value: string; list_price?: string;
}
export type TradeCashMethod = "cash" | "card" | "venmo" | "cashapp" | "paypal" | "zelle" | "other";
export interface CreateTradePayload {
  give: TradeGivePayload[];
  get: TradeGetPayload[];
  /** + they pay me, - I pay them. */
  cash_amount: string;
  cash_method?: TradeCashMethod;
  notes?: string;
  customer_id?: string;
  client_request_id?: string;
}
export interface Trade {
  id: string;
  order_id: string;
  value_out: string;
  value_in: string;
  cash_amount: string;
  cash_method: string | null;
  profit: string | null;
  transaction_ids: string[];
  received_item_ids: string[];
  created_at: string | null;
  /** Saved on this phone, waiting to sync. */
  pending?: boolean;
}

/** Record a trade; offline (or on a dropped connection) it is queued and synced later. */
export async function createTrade(payload: CreateTradePayload): Promise<Trade> {
  const session = captureSession();
  const body = { ...payload, client_request_id: payload.client_request_id ?? requestKey("trade") };
  if (!isOnline()) return queueTrade(body, session);
  try {
    const trade = await request<Trade>("/trades", { method: "POST", body: JSON.stringify(body) }, true, session);
    await bestEffortCache(session, () => noteStockChange({ kind: "trade", body }, session));
    return trade;
  } catch (e) {
    if (isNetworkError(e)) return queueTrade(body, session);
    throw e;
  }
}

export async function listTrades(limit = 50): Promise<Trade[]> {
  return request<Trade[]>(`/trades?limit=${limit}`);
}

export async function listTransactions(
  pageOrParams: number | { page?: number; perPage?: number; itemId?: string } = 1,
  perPage = 20
): Promise<PaginatedTransactions> {
  let page = 1;
  let itemId: string | undefined;
  if (typeof pageOrParams === "number") {
    page = pageOrParams;
  } else {
    page = pageOrParams.page ?? 1;
    perPage = pageOrParams.perPage ?? 20;
    itemId = pageOrParams.itemId;
  }

  const qs = new URLSearchParams();
  qs.set("page", String(page));
  qs.set("per_page", String(perPage));
  if (itemId) qs.set("item_id", itemId);
  return request<PaginatedTransactions>(`/transactions?${qs.toString()}`);
}

export async function refundTransaction(
  id: string,
  reason?: string,
  /** Rung up by mistake: its fee goes away too. */
  undo = false,
): Promise<Transaction> {
  return request<Transaction>(`/transactions/${id}/refund`, {
    method: "POST",
    body: JSON.stringify({ reason: reason || null, ...(undo ? { undo } : {}) }),
  });
}

// ─── Dashboard Endpoints ─────────────────────────────

export interface Dashboard {
  estimated_value?: string | number;
  items_estimated?: number;
  items_to_match?: number;
  revenue_today: string;
  revenue_week: string;
  revenue_month: string;
  net_profit_today: string;
  net_profit_week: string;
  net_profit_month: string;
  net_profit_all_time: string;
  total_inventory_value: string;
  total_expected_value: string;
  potential_profit: string;
  total_items: number;
  items_in_stock: number;
  items_listed: number;
  items_sold: number;
  /** Absent from an older server or a cached copy. */
  units_in_stock?: number;
  items_missing_price?: number;
  items_missing_cost?: number;
  total_transactions: number;
  total_refunds: number;
}

/** So "today", a month and a tax year start at the seller's own midnight. */
export function ownClock(): string {
  let zone = "";
  try {
    zone = Intl.DateTimeFormat().resolvedOptions().timeZone ?? "";
  } catch {
    // An engine without time zones: the server falls back to UTC.
  }
  return new URLSearchParams({ tz: zone }).toString();
}

export async function getDashboard(): Promise<Dashboard> {
  const session = captureSession();
  if (!isOnline()) {
    const cached = await readCachedDashboard(session);
    assertSession(session);
    if (cached) return cached;
  }
  try {
    const d = await request<Dashboard>(`/dashboard?${ownClock()}`, {}, true, session);
    await bestEffortCache(session, () => cacheDashboard(d, session));
    assertSession(session);
    return d;
  } catch (e) {
    if (isNetworkError(e)) {
      const cached = await readCachedDashboard(session);
      assertSession(session);
      if (cached) return cached;
    }
    throw e;
  }
}

// ─── Invoice Endpoints ───────────────────────────────

export interface InvoiceItem {
  id: string;
  invoice_id: string;
  inventory_item_id: string | null;
  size_label: string | null;
  description: string;
  quantity: number;
  unit_price: string;
  line_total: string;
}

export interface InvoiceData {
  id: string;
  user_id: string;
  /** Per-seller sequence, fixed at creation. */
  number?: number;
  /** Display form, e.g. "INV0042". */
  invoice_number?: string;
  customer_name: string;
  customer_email: string | null;
  customer_phone?: string | null;
  customer_id?: string | null;
  status: string;
  subtotal: string;
  tax: string;
  shipping: string;
  discount: string;
  total: string;
  stripe_payment_intent_id: string | null;
  notes: string | null;
  items: InvoiceItem[];
  /** Sum of recorded payments (decimal string). */
  amount_paid?: string;
  /** total - amount_paid (decimal string). */
  balance_due?: string;
  payments?: InvoicePayment[];
  created_at: string;
  updated_at: string;
  /** Local-only: created offline, waiting for the server to assign a number. */
  _pending?: boolean;
}

export type InvoicePaymentMethod =
  | "cash"
  | "card"
  | "zelle"
  | "venmo"
  | "cashapp"
  | "paypal"
  | "stripe"
  | "other";

export interface InvoicePayment {
  id: string;
  invoice_id: string;
  amount: string;
  method: InvoicePaymentMethod | string;
  note: string | null;
  created_at: string;
}

export interface RecordInvoicePaymentPayload {
  amount: string;
  method: InvoicePaymentMethod;
  note?: string;
  client_request_id?: string;
}

export interface PaginatedInvoices {
  items: InvoiceData[];
  total: number;
  page: number;
  per_page: number;
  pages: number;
}

export interface CreateInvoicePayload {
  customer_name: string;
  customer_email?: string;
  customer_phone?: string;
  /** Pick an existing customer; otherwise the server matches or creates one. */
  customer_id?: string;
  items: {
    inventory_item_id?: string;
    size_label?: string;
    description: string;
    quantity: number;
    unit_price: string;
  }[];
  tax?: string;
  shipping?: string;
  discount?: string;
  notes?: string;
  /** Idempotency key; set automatically so a retried create never duplicates. */
  client_request_id?: string;
}

function requestKey(prefix: string): string {
  return `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
}

/** Create an invoice; queued in the outbox when offline (shows as Pending sync). */
export async function createInvoice(
  payload: CreateInvoicePayload
): Promise<InvoiceData> {
  const session = captureSession();
  const body = { ...payload, client_request_id: payload.client_request_id ?? requestKey("inv") };
  if (!isOnline()) return queueCreateInvoice(body, session);
  try {
    return await request<InvoiceData>("/invoices", {
      method: "POST",
      body: JSON.stringify(body),
    }, true, session);
  } catch (e) {
    // Same key on replay: if the first POST did land, the server returns it.
    if (isNetworkError(e)) return queueCreateInvoice(body, session);
    throw e;
  }
}

/** Record a partial or full payment. Online only: the balance must be checked
 * against the server's ledger, and offline invoices have no server id yet. */
export async function recordInvoicePayment(
  invoiceId: string,
  payload: RecordInvoicePaymentPayload
): Promise<InvoiceData> {
  if (isTempId(invoiceId)) {
    throw new Error("This invoice is still waiting to sync. Record the payment once it has an invoice number.");
  }
  return request<InvoiceData>(`/invoices/${invoiceId}/payments`, {
    method: "POST",
    body: JSON.stringify({ ...payload, client_request_id: payload.client_request_id ?? requestKey("pay") }),
  });
}

export async function listInvoices(
  pageOrParams:
    | number
    | { page?: number; perPage?: number; status?: string; inventoryItemId?: string } = 1,
  perPage = 20
): Promise<PaginatedInvoices> {
  const session = captureSession();
  let page = 1;
  let status: string | undefined;
  let inventoryItemId: string | undefined;
  if (typeof pageOrParams === "number") {
    page = pageOrParams;
  } else {
    page = pageOrParams.page ?? 1;
    perPage = pageOrParams.perPage ?? 20;
    status = pageOrParams.status;
    inventoryItemId = pageOrParams.inventoryItemId;
  }

  const qs = new URLSearchParams();
  qs.set("page", String(page));
  qs.set("per_page", String(perPage));
  if (status) qs.set("status", status);
  if (inventoryItemId) qs.set("inventory_item_id", inventoryItemId);
  // Offline-created invoices lead the unfiltered first page until they sync.
  const showPending = page === 1 && !status && !inventoryItemId;
  const pending = showPending ? await getPendingInvoices(session) : [];
  assertSession(session);
  const offlinePage = (): PaginatedInvoices => ({
    items: pending,
    total: pending.length,
    page,
    per_page: perPage,
    pages: pending.length ? 1 : 0,
  });
  if (!isOnline()) return offlinePage();
  try {
    const res = await request<PaginatedInvoices>(`/invoices?${qs.toString()}`, {}, true, session);
    assertSession(session);
    if (!pending.length) return res;
    return { ...res, items: [...pending, ...res.items], total: res.total + pending.length };
  } catch (e) {
    assertSession(session);
    if (isNetworkError(e)) return offlinePage();
    throw e;
  }
}

export async function getInvoice(id: string): Promise<InvoiceData> {
  const session = captureSession();
  if (isTempId(id)) {
    const local = await getPendingInvoice(id, session);
    assertSession(session);
    if (local) return local;
    throw new Error("This invoice has synced or was removed. Pull to refresh.");
  }
  return request<InvoiceData>(`/invoices/${id}`, {}, true, session);
}

export async function updateInvoiceStatus(
  id: string,
  status: string
): Promise<InvoiceData> {
  return request<InvoiceData>(`/invoices/${id}/status`, {
    method: "PATCH",
    body: JSON.stringify({ status }),
  });
}
// ─── Feature Flags ───────────────────────────────────

export interface FeatureFlags {
  tier: string;
  is_partner: boolean;
  features: Record<string, boolean>;
}

export interface TierInfo {
  name: string;
  price: number;
  item_limit: number | null;
  features: string[];
}

export interface TiersResponse {
  tiers: { free: TierInfo; pro: TierInfo };
  partner_addon: { price: number; requires: string; features: string[] };
}

export interface SubscriptionStatus {
  tier: string;
  is_partner: boolean;
  status: string;
  current_period_end: string | null;
  managed_billing: boolean;
  provider?: "stripe" | "apple" | null;
  /** Set while an early free user still has Pro price tools for free. */
  pricing_grace_until?: string | null;
}

export async function getSubscriptionStatus(): Promise<SubscriptionStatus> {
  return request<SubscriptionStatus>("/subscriptions/me");
}

// App Store Guideline 3.1.1: the iOS app sells digital subscriptions only via
// Apple in-app purchase. These Stripe entry points are web/Android only and
// refuse to run on iOS even if some screen calls them by mistake.
export const STRIPE_BLOCKED_ON_IOS = "Subscriptions on iPhone and iPad are handled through the App Store.";

function assertNotIOS(): void {
  if (Platform.OS === "ios") throw new Error(STRIPE_BLOCKED_ON_IOS);
}

export async function createSubscriptionCheckout(plan: "pro" | "partner"): Promise<{ checkout_url: string; session_id: string }> {
  assertNotIOS();
  return request("/subscriptions/checkout", { method: "POST", body: JSON.stringify({ plan }) });
}

export async function createBillingPortal(): Promise<{ portal_url: string }> {
  assertNotIOS();
  return request("/subscriptions/portal", { method: "POST" });
}

export async function submitSupportRequest(subject: string, message: string): Promise<{
  id: string;
  status: string;
  priority: string;
  email_queued: boolean;
}> {
  return request("/support", { method: "POST", body: JSON.stringify({ subject, message }) });
}

// ─── Export ──────────────────────────────────────────

export async function exportInventoryWarehouseCSV(): Promise<string> {
  return request<string>("/export/inventory?template=warehouse");
}

export async function exportTransactionsCSV(): Promise<string> {
  return request<string>("/export/transactions");
}

/** Absolute URL for a checkout's branded PDF receipt (needs the auth header). */
export function orderReceiptPdfUrl(orderId: string): string {
  return `${API_BASE_URL}/transactions/order/${encodeURIComponent(orderId)}/receipt.pdf`;
}

export interface TaxTotals {
  gross_sales: string;
  refunds: string;
  fees: string;
  cost_of_goods: string;
  net_profit: string;
  sales_count: number;
}

export interface TaxSummary extends TaxTotals {
  year: number;
  sales_missing_cost: number;
  by_month: (TaxTotals & { month: number })[];
  by_channel: (TaxTotals & { channel: string; label: string })[];
}

/** Year-end profit and loss by month and sales channel (Pro). */
export async function getTaxSummary(year: number): Promise<TaxSummary> {
  return request<TaxSummary>(`/export/tax-summary?year=${year}&${ownClock()}`);
}

/** Absolute URL for the year's tax pack CSV (Pro). */
export function taxPackCsvUrl(year: number): string {
  return `${API_BASE_URL}/export/tax-pack?year=${year}&${ownClock()}`;
}

/** Absolute URL for the styled .xlsx export with embedded item photos (Pro). */
export function exportInventoryXlsxUrl(): string {
  return `${API_BASE_URL}/export/inventory?format=xlsx`;
}

// ─── Public Seller Page ──────────────────────────────

export interface SellerProfile {
  seller: {
    id: string;
    business_name: string;
    is_partner: boolean;
    verified: boolean;
    member_since: string | null;
  };
  stats: {
    total_items: number;
    items_sold: number;
    total_transactions: number;
  };
  listings: {
    id: string;
    name: string;
    category: string | null;
    size: string | null;
    color: string | null;
    condition: string | null;
    price: string | null;
    photo_front_url?: string | null; status: string;
  }[];
  disclaimer: string;
}

export async function getSellerProfile(
  userId: string
): Promise<SellerProfile> {
  return request<SellerProfile>(`/sellers/${userId}`);
}

// ─── Market Price + Pricing ──────────────────────────

export interface MarketPriceSource {
  source: string;
  price: number | null;
  label: string;
  low?: number;
  high?: number;
  avg?: number;
  count?: number;
}

export interface MarketPriceResult {
  query: string;
  upc: string | null;
  product_info: {
    title: string | null;
    brand: string | null;
    description: string | null;
    image_url: string | null;
    lowest_price: number | null;
    highest_price: number | null;
  } | null;
  sources: MarketPriceSource[];
  internal_history: {
    avg_sold_price: number | null;
    sample_count: number;
  };
}

export interface PricingSuggestion {
  item_id: string;
  suggested_price: number | null;
  reason: string;
  confidence: "high" | "medium" | "low";
  basis: string;
}

export async function getMarketPrice(
  query: string,
  upc?: string
): Promise<MarketPriceResult> {
  const params = new URLSearchParams({ query });
  if (upc) params.append("upc", upc);
  return request<MarketPriceResult>(`/inventory/market-price?${params}`);
}

export async function getPricingSuggestion(
  itemId: string
): Promise<PricingSuggestion> {
  return request<PricingSuggestion>(`/inventory/${itemId}/pricing-suggestion`);
}

export interface AdvancedAnalytics {
  period_days: number;
  revenue: string;
  net: string;
  average_order_value: string;
  sell_through_rate: string;
  daily: { date: string; revenue: string; net: string; transactions: number }[];
  categories: { category: string; revenue: string; units_sold: number }[];
}

// ─── End-of-show summary ─────────────────────────────

export interface ShowSummary {
  since: string;
  until: string;
  show_started_at: string | null;
  orders: number;
  units_sold: number;
  units_refunded: number;
  subtotal: string;
  discounts: string;
  net_sales: string;
  tax_collected: string;
  fees: string;
  refunds: string;
  refunded_tax: string;
  refund_count: number;
  cost_of_goods: string;
  sales_missing_cost: number;
  profit: string;
  collected: string;
  payments: { method: string; collected: string; refunded: string; net: string; count: number }[];
  top_items: { item_id: string; name: string; units: number; revenue: string }[];
}

export async function getShowSummary(
  params: { since?: string; until?: string; tzOffsetMinutes?: number } = {},
): Promise<ShowSummary> {
  const qs = new URLSearchParams();
  if (params.since) qs.set("since", params.since);
  if (params.until) qs.set("until", params.until);
  // Date.getTimezoneOffset(): the server then starts "today" at the seller's local midnight.
  if (params.tzOffsetMinutes !== undefined) qs.set("tz_offset_minutes", String(params.tzOffsetMinutes));
  const query = qs.toString();
  return request<ShowSummary>(`/dashboard/show-summary${query ? `?${query}` : ""}`);
}

/** Mark the show as started (now by default); the summary counts from then. */
export async function startShow(startedAt?: string): Promise<ShowSummary> {
  return request<ShowSummary>("/dashboard/show-start", {
    method: "PUT",
    body: JSON.stringify(startedAt ? { started_at: startedAt } : {}),
  });
}

export async function endShow(): Promise<void> {
  await request<void>("/dashboard/show-start", { method: "DELETE" });
}

export async function getAdvancedAnalytics(days = 30): Promise<AdvancedAnalytics> {
  return request<AdvancedAnalytics>(`/dashboard/advanced?days=${days}&${ownClock()}`);
}

// ─── Lightspeed Integration ──────────────────────────

export interface LightspeedStatus {
  connected: boolean;
  account_id: string | null;
  expires_at: string | null;
  last_synced_at: string | null;
}

export async function getLightspeedStatus(): Promise<LightspeedStatus> {
  return request<LightspeedStatus>("/integrations/lightspeed/status");
}

/** "?platform=web" on web so the OAuth callback answers with a popup page, not vendora://. */
export function connectPlatformQuery(): string {
  return Platform.OS === "web" ? "?platform=web" : "";
}

export async function getLightspeedConnectUrl(): Promise<{ authorization_url: string }> {
  return request<{ authorization_url: string }>(`/integrations/lightspeed/connect${connectPlatformQuery()}`);
}

export async function triggerLightspeedSync(): Promise<{
  status: string;
  run_id: string;
  items_imported: number;
  items_updated: number;
  items_skipped: number;
  transactions_imported: number;
  transactions_updated: number;
  errors_count: number;
}> {
  return request("/integrations/lightspeed/sync", { method: "POST" });
}

export async function pushLightspeedInventory(): Promise<{ status: string; items_created: number; items_updated: number; errors_count: number }> {
  return request("/integrations/lightspeed/push", { method: "POST" });
}

export async function pushItemToLightspeed(itemId: string): Promise<{ status: string; items_created: number; items_updated: number; errors_count: number }> {
  return request(`/integrations/lightspeed/items/${itemId}/push`, { method: "POST" });
}

export async function disconnectLightspeed(): Promise<{ disconnected: boolean; links_retained: number }> {
  return request("/integrations/lightspeed", { method: "DELETE" });
}

// ─── Square Integration ───────────────────────────────

export interface SquareStatus {
  connected: boolean;
  merchant_id: string | null;
  location_id: string | null;
  last_synced_at: string | null;
}

export async function getSquareStatus(): Promise<SquareStatus> {
  return request<SquareStatus>("/integrations/square/status");
}

export async function connectSquare(body: {
  access_token: string;
  merchant_id?: string;
  location_id?: string;
}): Promise<{ message: string; merchant_id: string | null; location_id: string | null }> {
  return request("/integrations/square/connect", { method: "POST", body: JSON.stringify(body) });
}

export async function triggerSquareSync(): Promise<{
  status: string;
  run_id: string;
  items_imported: number;
  items_updated: number;
  items_skipped: number;
  transactions_imported: number;
  transactions_updated: number;
  errors_count: number;
}> {
  return request("/integrations/square/sync", { method: "POST" });
}

// ─── Clover Integration ───────────────────────────────

export interface CloverStatus {
  connected: boolean;
  merchant_id: string | null;
  last_synced_at: string | null;
}

export async function getCloverStatus(): Promise<CloverStatus> {
  return request<CloverStatus>("/integrations/clover/status");
}

export async function connectClover(body: {
  merchant_id: string;
  access_token: string;
}): Promise<{ message: string; merchant_id: string }> {
  return request("/integrations/clover/connect", { method: "POST", body: JSON.stringify(body) });
}

export async function triggerCloverSync(): Promise<{
  status: string;
  run_id: string;
  items_imported: number;
  items_updated: number;
  items_skipped: number;
  transactions_imported: number;
  transactions_updated: number;
  errors_count: number;
}> {
  return request("/integrations/clover/sync", { method: "POST" });
}

// ─── eBay Integration ─────────────────────────────────

export interface EbayStatus {
  connected: boolean;
  account_id: string | null;
  expires_at: string | null;
  last_synced_at: string | null;
  /** False when the connection predates listing permissions: reconnect to list. */
  can_list?: boolean;
  environment?: string;
}

/** Register this device for eBay sale alerts. */
export async function registerPushToken(token: string, platform: string): Promise<void> {
  await request<void>("/devices/push-token", { method: "POST", body: JSON.stringify({ token, platform }) });
}

export async function unregisterPushToken(token: string): Promise<void> {
  await request<void>("/devices/push-token/remove", { method: "POST", body: JSON.stringify({ token }) });
}

export async function getEbayStatus(): Promise<EbayStatus> {
  return request<EbayStatus>("/integrations/ebay/status");
}

export async function getEbayConnectUrl(): Promise<{ authorization_url: string }> {
  return request<{ authorization_url: string }>(`/integrations/ebay/connect${connectPlatformQuery()}`);
}

export async function triggerEbaySync(): Promise<{
  status: string;
  run_id: string;
  items_imported: number;
  items_updated: number;
  items_skipped: number;
  transactions_imported: number;
  transactions_updated: number;
  errors_count: number;
}> {
  return request("/integrations/ebay/sync", { method: "POST" });
}

export async function disconnectEbay(): Promise<{ disconnected: boolean; links_retained: number }> {
  return request("/integrations/ebay", { method: "DELETE" });
}

// ─── StockX ───────────────────────────────────────────
// Money fields arrive as decimal strings; null means StockX returned nothing.

export interface StockxStatus {
  configured: boolean;
  connected: boolean;
  account_id: string | null;
  expires_at: string | null;
  matched_items: number;
  open_listings: number;
  outbox_errors: number;
}

export interface StockxCandidate {
  product_id: string;
  title: string;
  style_id: string | null;
  brand: string | null;
  colorway: string | null;
  score: number;
}

export interface StockxLink { product_id: string | null; variant_id: string | null; size: string | null }

export interface StockxListing {
  id: string;
  inventory_item_id: string;
  product_id: string;
  variant_id: string;
  size: string | null;
  listing_id: string | null;
  amount: string;
  currency_code: string;
  status: "pending" | "active" | "inactive" | "deleted" | "sold" | "failed";
  last_error: string | null;
}

export interface StockxItem { links: StockxLink[]; listings: StockxListing[] }

export interface StockxMarket {
  product_id: string;
  variant_id: string;
  size: string | null;
  currency_code: string;
  lowest_ask: string | null;
  highest_bid: string | null;
  last_sale: string | null;
  fetched_at: string;
  stale: boolean;
}


const SX = "/integrations/stockx";

export const getStockxStatus = () => request<StockxStatus>(`${SX}/status`);
export const getStockxConnectUrl = () => request<{ authorization_url: string }>(`${SX}/connect${connectPlatformQuery()}`);
export const disconnectStockx = () => request<{ disconnected: boolean; links_retained: number }>(SX, { method: "DELETE" });
export const syncStockx = () => request<{ transactions_imported: number; outbox_processed: number }>(`${SX}/sync`, { method: "POST" });
export const getStockxItem = (itemId: string) => request<StockxItem>(`${SX}/items/${itemId}`);
export const getStockxMatch = (itemId: string) =>
  request<{ best: StockxCandidate | null; shortlist: StockxCandidate[] }>(`${SX}/items/${itemId}/match`);
export const confirmStockxMatch = (itemId: string, productId: string, sizes: Record<string, string> = {}) =>
  request<StockxItem>(`${SX}/items/${itemId}/match`, { method: "POST", body: JSON.stringify({ product_id: productId, sizes }) });
export const getStockxMarket = (itemId: string) => request<StockxMarket[]>(`${SX}/items/${itemId}/market`);
export const getStockxQuote = (query: string, size?: string | null) => {
  const params = new URLSearchParams({ query });
  if (size) params.set("size", size);
  return request<{ product: StockxCandidate | null; variant_id: string | null; market: StockxMarket | null }>(`${SX}/quote?${params.toString()}`);
};
export const placeStockxAsk = (itemId: string, variantId: string, amount: string) =>
  request<StockxListing>(`${SX}/items/${itemId}/listings`, { method: "POST", body: JSON.stringify({ variant_id: variantId, amount }) });
export const updateStockxAsk = (listingId: string, amount: string) =>
  request<StockxListing>(`${SX}/listings/${listingId}`, { method: "PATCH", body: JSON.stringify({ amount }) });
export const removeStockxAsk = (listingId: string) => request<StockxListing>(`${SX}/listings/${listingId}`, { method: "DELETE" });

export type EbayListingStatus = "draft" | "active" | "ended" | "sold" | "error";

export interface EbayListing {
  item_id: string | null;
  listed: boolean;
  status: EbayListingStatus | null;
  offer_id: string | null;
  listing_id: string | null;
  url: string | null;
  /** Decimal string, e.g. "250.00". */
  price: string | null;
  quantity: number | null;
  sku: string | null;
}

export interface EbayListingInput {
  item_id: string;
  price: string;
  quantity?: number;
  title?: string;
  condition?: string;
  category_id?: string;
  postal_code?: string;
}

export async function getEbayListing(itemId: string): Promise<EbayListing> {
  return request<EbayListing>(`/integrations/ebay/listings/${encodeURIComponent(itemId)}`);
}

export type EbayPolicySummary = { id: string; name: string; label: string; created?: boolean };

export interface EbayPolicyOverview {
  opted_in: boolean;
  marketplace_id: string;
  policies: Record<"fulfillment" | "payment" | "return", EbayPolicySummary | null>;
  missing: string[];
  ready: boolean;
}

export interface EbayPolicySetupInput {
  free_shipping?: boolean;
  flat_shipping_cost?: string;
  returns_accepted?: boolean;
}

export interface EbayPolicySetupResult {
  opt_in: "already" | "opted_in";
  marketplace_id: string;
  policies: Record<string, EbayPolicySummary>;
  ready: boolean;
}

export async function getEbayPolicies(): Promise<EbayPolicyOverview> {
  return request<EbayPolicyOverview>("/integrations/ebay/policies");
}

export async function setupEbayPolicies(input: EbayPolicySetupInput = {}): Promise<EbayPolicySetupResult> {
  return request<EbayPolicySetupResult>("/integrations/ebay/policies/setup", {
    method: "POST",
    body: JSON.stringify(input),
  });
}

export async function createEbayListing(input: EbayListingInput): Promise<EbayListing> {
  return request<EbayListing>("/integrations/ebay/listings", { method: "POST", body: JSON.stringify(input) });
}

export async function updateEbayListing(
  itemId: string,
  changes: { price?: string; quantity?: number },
): Promise<EbayListing> {
  return request<EbayListing>(`/integrations/ebay/listings/${encodeURIComponent(itemId)}`, {
    method: "PATCH",
    body: JSON.stringify(changes),
  });
}

export async function endEbayListing(itemId: string): Promise<EbayListing> {
  return request<EbayListing>(`/integrations/ebay/listings/${encodeURIComponent(itemId)}`, { method: "DELETE" });
}

export interface EbayComps {
  query: string;
  /** "sold" only when the keyset has Marketplace Insights; otherwise asking prices. */
  kind: "sold" | "active_asks";
  label: string;
  count: number;
  summary: { low: string; median: string; high: string } | null;
  items: { title: string | null; price: string; condition: string | null; url: string | null; image_url: string | null; sold_date: string | null }[];
}

export interface EbayTraffic {
  listing_id: string | null;
  available: boolean;
  views: number | null;
  impressions: number | null;
  click_through_rate: string | null;
  conversion_rate: string | null;
  sales: number | null;
  watchers: number | null;
  day: string | null;
  /** Gentle hint when views are high and sales are zero. */
  price_hint: string | null;
  /** e.g. "48 views · 3 watchers · 0 sales" */
  summary: string | null;
}

export async function getEbayTraffic(itemId: string, refresh = false): Promise<EbayTraffic> {
  return request<EbayTraffic>(`/integrations/ebay/listings/${encodeURIComponent(itemId)}/traffic${refresh ? "?refresh=true" : ""}`);
}

export async function getEbayOfferEligibility(itemId: string): Promise<{ listing_id: string | null; eligible: boolean; message: string | null }> {
  return request(`/integrations/ebay/listings/${encodeURIComponent(itemId)}/offers/eligibility`);
}

export interface EbayOfferInput {
  price?: string;
  discount_percent?: number;
  duration_days?: number;
  message?: string;
}

export async function sendEbayOffer(itemId: string, input: EbayOfferInput): Promise<{ listing_id: string; offers_sent: number; offer_ids: string[] }> {
  return request(`/integrations/ebay/listings/${encodeURIComponent(itemId)}/offers`, { method: "POST", body: JSON.stringify(input) });
}

export interface EbayPayout {
  payout_id: string;
  amount: string;
  currency: string;
  status: string | null;
  payout_date: string | null;
  transaction_count: number | null;
  ebay_net: string | null;
  resqlo_net: string | null;
  difference: string | null;
  orders_matched: number;
  orders_missing: number;
  reconciled: boolean;
}

export interface EbayOrderFees {
  order_id: string;
  transaction_id: string | null;
  gross: string | null;
  final_value_fee: string;
  ad_fee: string;
  shipping_label: string;
  other_fees: string;
  total_fees: string;
  net: string | null;
  payout_id: string | null;
}

export async function syncEbayFinances(): Promise<{ orders_with_fees: number; transactions_updated: number; payouts: number }> {
  return request("/integrations/ebay/finances/sync", { method: "POST" });
}

export async function listEbayPayouts(): Promise<EbayPayout[]> {
  return request<EbayPayout[]>("/integrations/ebay/payouts");
}

export async function listEbayFees(): Promise<EbayOrderFees[]> {
  return request<EbayOrderFees[]>("/integrations/ebay/fees");
}

export async function getItemEbayComps(itemId: string): Promise<EbayComps> {
  return cachedComps(`item:${itemId}`, () => request<EbayComps>(`/inventory/${encodeURIComponent(itemId)}/ebay-comps`),
    { preferCache: isConMode() });
}

export async function searchEbayComps(q: string): Promise<EbayComps> {
  const key = q.trim().toLowerCase();
  return cachedComps(`q:${key}`, () => request<EbayComps>(`/integrations/ebay/comps?q=${encodeURIComponent(q)}`),
    { preferCache: isConMode() });
}

/** One shared marketplace write job (StockX ask removal, eBay quantity push). */
export interface OutboxJob {
  id: string;
  provider: "stockx" | "ebay" | string;
  action: string;
  inventory_item_id: string | null;
  item_name: string | null;
  status: "pending" | "processing" | "done" | "failed";
  attempts: number;
  max_attempts: number;
  next_attempt_at: string | null;
  last_error: string | null;
  completed_at: string | null;
  created_at: string;
}

/** Jobs that are not done and have an error (all providers) unless onlyErrors is false. */
export async function listOutboxJobs(onlyErrors = true): Promise<OutboxJob[]> {
  return request<OutboxJob[]>(`/integrations/outbox${onlyErrors ? "" : "?only_errors=false"}`);
}

export async function retryOutboxJob(jobId: string): Promise<OutboxJob> {
  return request<OutboxJob>(`/integrations/outbox/${encodeURIComponent(jobId)}/retry`, { method: "POST" });
}

// ─── Provider Health ──────────────────────────────────

export interface ProviderHealthEntry {
  provider: string;
  last_run_at: string | null;
  last_run_status: string | null;
  failed_runs_24h: number;
  open_issues_count: number;
}

export async function getProviderHealth(): Promise<{ providers: ProviderHealthEntry[] }> {
  return request<{ providers: ProviderHealthEntry[] }>("/integrations/health");
}

export interface ProviderSyncRun {
  id: string;
  provider: string;
  user_id: string;
  account_id: string | null;
  started_at: string;
  completed_at: string | null;
  status: string;
  trigger_type: string;
  items_imported: number;
  items_updated: number;
  items_skipped: number;
  transactions_imported: number;
  transactions_updated: number;
  errors_count: number;
  error_message: string | null;
}

export interface ReconciliationIssue {
  id: string;
  provider: string;
  user_id: string;
  inventory_item_id: string | null;
  sync_run_id: string | null;
  external_id: string | null;
  issue_type: string;
  severity: string;
  status: string;
  details: Record<string, any> | null;
  detected_at: string;
  resolved_at: string | null;
  resolution_note: string | null;
}

export async function listSyncRuns(params?: {
  provider?: string;
  limit?: number;
}): Promise<ProviderSyncRun[]> {
  const qs = new URLSearchParams();
  if (params?.provider) qs.set("provider", params.provider);
  if (params?.limit) qs.set("limit", String(params.limit));
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return request<ProviderSyncRun[]>(`/integrations/sync-runs${suffix}`);
}

export async function retrySyncRun(runId: string): Promise<{
  message: string;
  new_run_id: string;
  status: string;
  items_imported: number;
  items_updated: number;
  errors_count: number;
}> {
  return request(`/integrations/sync-runs/${runId}/retry`, { method: "POST" });
}

export async function listReconciliationIssues(params?: {
  provider?: string;
  status?: string;
  limit?: number;
}): Promise<ReconciliationIssue[]> {
  const qs = new URLSearchParams();
  if (params?.provider) qs.set("provider", params.provider);
  if (params?.status) qs.set("status", params.status);
  if (params?.limit) qs.set("limit", String(params.limit));
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return request<ReconciliationIssue[]>(`/integrations/reconciliation-issues${suffix}`);
}

export async function updateReconciliationIssue(
  issueId: string,
  body: { status: "resolved" | "dismissed"; resolution_note?: string }
): Promise<ReconciliationIssue> {
  return request<ReconciliationIssue>(`/integrations/reconciliation-issues/${issueId}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });
}

// ─── App Health ──────────────────────────────────────────

// ─── Customers ───────────────────────────────────────

export interface Customer {
  id: string;
  name: string;
  email: string | null;
  phone: string | null;
  address: string | null;
  tax_exempt: boolean;
  notes: string | null;
  order_count: number;
  /** Decimal string: invoice payments + checkout totals, minus refunds. */
  total_spent: string;
  last_purchase_at: string | null;
  created_at: string;
}

export interface CustomerInvoiceSummary {
  id: string;
  invoice_number: string;
  status: string;
  total: string;
  amount_paid: string;
  created_at: string;
}

export interface CustomerOrderSummary {
  order_id: string | null;
  transaction_id: string;
  total: string;
  item_count: number;
  refunded: boolean;
  created_at: string;
}

export interface CustomerDetail extends Customer {
  invoices: CustomerInvoiceSummary[];
  orders: CustomerOrderSummary[];
}

export interface CustomerInput {
  name?: string;
  email?: string;
  phone?: string;
  address?: string;
  tax_exempt?: boolean;
  notes?: string;
}

/** Customer list; offline searches use only this account's last full list. */
export async function listCustomers(q?: string): Promise<Customer[]> {
  const session = captureSession();
  const term = q?.trim();
  const path = term ? `/customers?q=${encodeURIComponent(term)}` : "/customers";
  try {
    const page = await request<{ items: Customer[]; total: number }>(path, {}, true, session);
    assertSession(session);
    if (!term && session.ownerId) {
      await bestEffortCache(session, () => writeAccountJSON(requireAccount(session), "offline:customers", page.items));
    }
    assertSession(session);
    return page.items;
  } catch (e) {
    assertSession(session);
    if (isNetworkError(e) && session.ownerId) {
      let cached: Customer[] | null;
      try {
        cached = await readAccountJSON<Customer[] | null>(requireAccount(session), "offline:customers", () => null);
      } catch (error) {
        if (error instanceof OfflineStorageError) throw e;
        throw error;
      }
      assertSession(session);
      if (cached) {
        const needle = (term || "").toLowerCase();
        return needle
          ? cached.filter((c) => [c.name, c.email || "", c.phone || ""].some((v) => v.toLowerCase().includes(needle)))
          : cached;
      }
    }
    throw e;
  }
}

export async function getCustomer(id: string): Promise<CustomerDetail> {
  return request<CustomerDetail>(`/customers/${encodeURIComponent(id)}`);
}

export async function createCustomer(body: CustomerInput & { name: string }): Promise<Customer> {
  return request<Customer>("/customers", { method: "POST", body: JSON.stringify(body) });
}

export async function updateCustomer(id: string, body: CustomerInput): Promise<Customer> {
  return request<Customer>(`/customers/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(body) });
}

export async function disconnectSquare(): Promise<{ disconnected: boolean; links_retained: number }> {
  return request("/integrations/square", { method: "DELETE" });
}

export async function disconnectClover(): Promise<{ disconnected: boolean; links_retained: number }> {
  return request("/integrations/clover", { method: "DELETE" });
}

// ─── Google Sheets sync ───────────────────────────────
// The linked sheet is the source of truth; the app reads and writes it.

export interface GoogleSheetLink {
  spreadsheet_id: string;
  title: string | null;
  url: string | null;
  tab: string;
  source_of_truth: boolean;
  archive_missing: boolean;
  last_synced_at: string | null;
  last_error: string | null;
  mapped_columns: string[];
}

export interface GoogleSheetsStatus {
  configured: boolean;
  /** The seller can pick one of their own existing sheets (Google Picker). */
  picker_available?: boolean;
  connected: boolean;
  email: string | null;
  sheet: GoogleSheetLink | null;
  pending_pushes: number;
  failed_pushes: number;
}

export interface GoogleSheetsSyncResult {
  run_id: string | null;
  created: number;
  updated: number;
  archived: number;
  appended: number;
  conflicts: number;
  note: string | null;
  pushes_processed: number;
}

const GS = "/integrations/google";

export const getGoogleSheetsStatus = () => request<GoogleSheetsStatus>(`${GS}/status`);
export const getGoogleConnectUrl = (platform: "web" | "native") =>
  request<{ authorization_url: string }>(`${GS}/connect?platform=${platform}`);
/** One-off page where the seller picks their own existing sheet with Google's picker. */
export const getGooglePickerUrl = (platform: "web" | "native") =>
  request<{ picker_url: string }>(`${GS}/picker?platform=${platform}`);
export const disconnectGoogle = () => request<{ disconnected: boolean }>(GS, { method: "DELETE" });
export const createGoogleSheet = () =>
  request<GoogleSheetsStatus>(`${GS}/sheet/create`, { method: "POST", body: JSON.stringify({}) });
export const linkGoogleSheet = (url: string) =>
  request<GoogleSheetsStatus>(`${GS}/sheet/link`, { method: "POST", body: JSON.stringify({ url }) });
export const updateGoogleSheetSettings = (settings: { source_of_truth?: boolean; archive_missing?: boolean }) =>
  request<GoogleSheetsStatus>(`${GS}/sheet`, { method: "PATCH", body: JSON.stringify(settings) });
export const unlinkGoogleSheet = () => request<GoogleSheetsStatus>(`${GS}/sheet`, { method: "DELETE" });
export const syncGoogleSheets = () => request<GoogleSheetsSyncResult>(`${GS}/sync`, { method: "POST" });

export interface Savings {
  since: string;
  minutes_saved: number;
  items_imported: number;
  sales_imported: number;
  stock_updates: number;
  fees_tracked: string;
  minutes_per_item: number;
  minutes_per_sale: number;
  minutes_per_stock_update: number;
}

/** Work Resqlo's integrations did for the seller this month. */
export async function getSavings(): Promise<Savings> {
  return request<Savings>(`/dashboard/savings?${ownClock()}`);
}

export interface AgingStock {
  days: number;
  count: number;
  items: { id: string; name: string; expected_sell_price: string | null; buy_price: string | null; photo_front_url?: string | null; days_old: number }[];
}

/** In-stock/listed items that have sat unsold the longest. */
export async function getAgingStock(days = 60): Promise<AgingStock> {
  return request<AgingStock>(`/inventory/aging?days=${days}`);
}
