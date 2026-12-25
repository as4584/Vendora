/** The phone's stock picture must follow online activity too, or a later offline count corrects twice. */
import storage from "@react-native-async-storage/async-storage";
import { AppState } from "react-native";
import * as api from "../services/api";
import { captureSession, replaceSession } from "../services/session";
import { flushOutbox, getSyncState } from "../services/offline";
import {
  createLocation, createLocationGrid, deleteLocation, generateIdentifiers, getLocation, getScanIndex, keepScanIndexFresh,
  listLocations, locationLabelsUrl, lookupScan, productLabelsUrl, recordCount, recordMovement, refreshScanIndex,
} from "../services/scanInventory";

let mockOnline = true;
const mockNet = new Set<(on: boolean) => void>();
jest.mock("../services/offline/net", () => ({
  isOnline: () => mockOnline, markReachable: jest.fn(), initNetwork: () => () => {},
  subscribeNetwork: (cb: (on: boolean) => void) => { mockNet.add(cb); return () => mockNet.delete(cb); },
}));

const shirt = {
  id: "x", name: "Shirt", rsq_code: "RSQ-000001", sku: "TSH", upc: null, serial_number: null, size: null, color: null,
  status: "in_stock", quantity: 7, sold: 0, buy_price: null, expected_sell_price: null, codes: [],
  levels: [{ location_id: "a", quantity: 5 }],
};
const index = {
  generated_at: "", rules: [], items: [shirt],
  locations: [
    { id: "b", code: "A01-A10", name: null, barcode: "RSL-222222", units: 0, products: 0 },
    { id: "a", code: "A01-A2", name: null, barcode: "RSL-111111", units: 5, products: 1 },
  ],
};
let reply: (path: string, init: RequestInit) => [number, unknown] | Error;
const calls: { path: string; method: string; body: any }[] = [];
const downloads = () => calls.filter(c => c.path === "/inventory/scan-index").length;
const settle = () => new Promise(r => setTimeout(r, 20));

beforeEach(async () => {
  await storage.clear();
  mockOnline = true;
  calls.length = 0;
  await api.setSession(`x.${Buffer.from(JSON.stringify({ sub: "seller" })).toString("base64url")}.x`, null);
  api.activateAccount("seller", captureSession());
  reply = path => path === "/inventory/scan-index" ? [200, index] : [200, {}];
  global.fetch = jest.fn(async (url: string, init: RequestInit = {}) => {
    const path = url.slice(url.indexOf("/api/v1") + 7);
    calls.push({ path, method: init.method ?? "GET", body: init.body ? JSON.parse(init.body as string) : null });
    const out = reply(path, init);
    if (out instanceof Error) throw out;
    return { ok: out[0] < 400, status: out[0], headers: { get: () => "application/json" }, text: async () => JSON.stringify(out[1]) };
  }) as any;
  await refreshScanIndex();
});
const now = async () => (await getScanIndex())!.items.find(i => i.id === "x")!;

test("an online sale updates the phone's shelf picture, even if signal drops right after", async () => {
  await api.createTransaction({ item_id: "x", quantity: 3 } as any);
  mockOnline = false;
  expect(await now()).toMatchObject({ quantity: 4, sold: 3, levels: [{ location_id: "a", quantity: 4 }] });
});

test("online checkout, trade, edit and new item are all reflected", async () => {
  await api.createSaleOrder({ lines: [{ item_id: "x", quantity: 1 }] } as any);
  expect((await now()).quantity).toBe(6);
  await api.createTrade({ give: [{ item_id: "x", quantity: 1, value: "1" }], get: [], cash_amount: "0" });
  expect((await now()).quantity).toBe(5);
  reply = () => [200, { ...shirt, quantity: 2 }];
  await api.updateItem("x", { quantity: 9 });
  expect(await now()).toMatchObject({ quantity: 2, levels: [{ quantity: 2 }] }); // the server's number, not ours
  reply = () => [200, { ...shirt, id: "new", sku: "NEW-1", levels: undefined, codes: undefined }];
  await api.createItem({ name: "New" } as any);
  mockOnline = false;
  expect((await lookupScan("NEW-1")).item?.id).toBe("new");
});

test("a failed online sale changes nothing", async () => {
  reply = () => [409, { detail: "Out of stock" }];
  await expect(api.createTransaction({ item_id: "x", quantity: 3 } as any)).rejects.toThrow("Out of stock");
  expect((await now()).quantity).toBe(7);
});

test("the same move is sent with the same id after a dropped answer, and counted once here", async () => {
  reply = () => new Error("dropped");
  const move = { kind: "move" as const, item_id: "x", from_location_id: "a", to_location_id: "b", quantity: 2 };
  expect(await recordMovement(move)).toEqual({ pending: true });
  expect(await refreshScanIndex()).toBe(false);
  reply = () => [200, { duplicate: true }];
  await flushOutbox();
  const sent = calls.filter(c => c.path === "/inventory/movements");
  expect(sent).toHaveLength(2);
  expect(sent[0].body.client_request_id).toBe(sent[1].body.client_request_id);
  expect((await now()).levels).toEqual([{ location_id: "a", quantity: 3 }, { location_id: "b", quantity: 2 }]);
  expect((await getSyncState()).pending).toBe(0);
});

test("stays fresh on launch, reconnect, return to the app and after changes made elsewhere", async () => {
  let foreground: (s: string) => void = () => {};
  const remove = jest.fn();
  jest.spyOn(AppState, "addEventListener").mockImplementation(((_: string, cb: any) => { foreground = cb; return { remove }; }) as any);
  let clock = 1_000_000;
  jest.spyOn(Date, "now").mockImplementation(() => clock);
  let before = downloads();
  const stop = keepScanIndexFresh(10);
  await settle();
  expect(downloads()).toBe(before + 1);
  foreground("background");
  foreground("active"); // just refreshed: don't download again
  await settle();
  expect(downloads()).toBe(before + 1);
  clock += 5 * 60_000;
  foreground("active");
  await settle();
  expect(downloads()).toBe(before + 2);
  mockNet.forEach(cb => cb(false));
  mockNet.forEach(cb => cb(true));
  await settle();
  expect(downloads()).toBe(before + 3);
  await api.refundTransaction("t"); // several at once cost one download
  await api.deleteItem("x");
  await new Promise(r => setTimeout(r, 60));
  expect(downloads()).toBe(before + 4);
  await api.createTransaction({ item_id: "x", quantity: 1 } as any); // already applied locally: no download at the counter
  await new Promise(r => setTimeout(r, 60));
  expect(downloads()).toBe(before + 4);
  stop();
  expect(remove).toHaveBeenCalled();
  await api.deleteItem("x");
  await new Promise(r => setTimeout(r, 60));
  expect(downloads()).toBe(before + 4);
  jest.restoreAllMocks();
});

test("label links ask for the scannable label, not the price tag", () => {
  const product = new URL(productLabelsUrl(["x", "y"], "large", true));
  expect(Object.fromEntries(product.searchParams)).toEqual({ ids: "x,y", layout: "large", per_unit: "true", style: "inventory" });
  expect(new URL(locationLabelsUrl(["a"], "sheet")).pathname).toMatch(/\/inventory\/locations\/labels\.pdf$/);
});

test("shelves: natural order, contents, and online-only changes", async () => {
  expect((await listLocations()).map(l => l.code)).toEqual(["A01-A2", "A01-A10"]);
  expect((await getLocation("a"))?.items).toEqual([{ item: expect.objectContaining({ id: "x" }), quantity: 5 }]);
  expect((await getLocation("b"))?.items).toEqual([]);
  expect(await getLocation("nope")).toBeNull();
  await createLocation("C1", "Back room");
  await createLocationGrid("D", 2, 3);
  await generateIdentifiers(["x"]);
  await deleteLocation("b");
  expect(calls.filter(c => !c.path.endsWith("scan-index")).map(c => [c.method, c.path, c.body])).toEqual([
    ["POST", "/inventory/locations", { code: "C1", name: "Back room" }],
    ["POST", "/inventory/locations/bulk", { prefix: "D", rows: 2, columns: 3 }],
    ["POST", "/inventory/identifiers/generate", { item_ids: ["x"] }],
    ["DELETE", "/inventory/locations/b", null],
  ]);
});

test("asks the server only for codes the phone doesn't know", async () => {
  reply = () => [200, { code: "ZZZ", kind: "item", matched_by: "sku", item: shirt, location: null }];
  const before = calls.length;
  expect((await lookupScan("rsq-000001")).matched_by).toBe("rsq_code");
  expect((await lookupScan("RSL-111111")).matched_by).toBe("location_barcode");
  expect((await lookupScan("a01-a2")).matched_by).toBe("location_code");
  expect(calls.length).toBe(before);
  expect((await lookupScan("ZZZ")).item?.id).toBe("x");
  reply = () => new Error("dropped");
  expect((await lookupScan("ZZZ")).kind).toBe("unknown");
  reply = () => [500, { detail: "Broken" }];
  await expect(lookupScan("ZZZ")).rejects.toThrow("Broken");
  await expect(refreshScanIndex()).rejects.toThrow("Broken");
  mockOnline = false;
  expect(await refreshScanIndex()).toBe(false);
  await recordCount({ location_id: "a", lines: [{ item_id: "x", counted: 4, expected: 5 }] });
  expect((await now()).quantity).toBe(6);
});

test("signed out: nothing to look at", async () => {
  replaceSession();
  expect(await getScanIndex()).toBeNull();
  expect((await lookupScan("RSQ-000001")).kind).toBe("unknown");
});

test("work that failed to send while 'online' retries, backing off, until it lands", async () => {
  const { initOfflineSync } = jest.requireActual("../services/offline");
  const move = { kind: "move" as const, item_id: "x", from_location_id: "a", to_location_id: "b", quantity: 2 };
  const tries = () => calls.filter(c => c.path === "/inventory/movements").length;
  reply = () => new Error("dropped");
  const stop = initOfflineSync({ retryMs: 10 });
  expect(await recordMovement(move)).toEqual({ pending: true });
  await new Promise(r => setTimeout(r, 200));
  const failed = tries();
  expect(failed).toBeGreaterThan(2);
  expect(failed).toBeLessThan(9); // backs off instead of hammering
  reply = () => [200, {}];
  await new Promise(r => setTimeout(r, 400));
  expect((await getSyncState()).pending).toBe(0);
  const landed = tries();
  await new Promise(r => setTimeout(r, 100));
  expect(tries()).toBe(landed);
  stop();
});
