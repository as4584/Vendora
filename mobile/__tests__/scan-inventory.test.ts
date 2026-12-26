import storage from "@react-native-async-storage/async-storage";
import { replaceSession } from "../services/session";
import { request } from "../services/api";
import {
  cacheItemsFromServer, flushOutbox, getFailedSyncs, getSyncState, offlineGetItem, queueCreateItem, setSender,
} from "../services/offline";
import { getScanIndex, lookupScan, recordCount, recordMovement, refreshScanIndex } from "../services/scanInventory";

jest.mock("../services/api", () => ({ request: jest.fn(), isNetworkError: (e: Error) => e.message === "offline" }));
jest.mock("../services/offline/net", () => ({ isOnline: () => true }));
const api = request as jest.Mock;
const receive = { kind: "receive" as const, item_id: "x", quantity: 3, from_location_id: null, to_location_id: "a" };
const base = {
  items: [{ id: "x", quantity: 2, levels: [], codes: [] }],
  locations: [{ id: "a", code: "A1", barcode: "RSL-111111" }], rules: [],
};
beforeEach(async () => {
  await storage.clear();
  replaceSession("seller");
  api.mockReset().mockResolvedValue(base);
  await refreshScanIndex();
});

test("cold lookup and repeated scans of 5000 stored items", async () => {
  api.mockResolvedValueOnce({ ...base, items: Array.from({ length: 5000 }, (_, i) => ({
    ...base.items[0], id: String(i), sku: "SKU" + i,
  })) });
  expect(await refreshScanIndex()).toBe(true);
  replaceSession("other");
  expect(await getScanIndex()).toBeNull();
  replaceSession("seller");
  const start = Date.now();
  for (let i = 0; i < 100; i++) expect((await lookupScan("SKU" + (4999 - i))).item?.id).toBe(String(4999 - i));
  expect(Date.now() - start).toBeLessThan(1000);
});

test("network retries preserve identity and FIFO overlays survive acknowledgment", async () => {
  await cacheItemsFromServer(base.items as Parameters<typeof cacheItemsFromServer>[0]);
  const send = jest.fn().mockRejectedValue(new Error("offline"));
  setSender(send);
  api.mockRejectedValueOnce(new Error("offline"));
  expect(await recordMovement(receive)).toEqual({ pending: true });
  const body = JSON.parse(api.mock.calls[1][1].body);
  expect(body.client_request_id).toBeTruthy();
  await recordCount({ location_id: "a", lines: [{ item_id: "x", counted: 1, expected: 3 }] });
  expect(await refreshScanIndex()).toBe(false);
  expect((await offlineGetItem("x"))?.quantity).toBe(3);
  send.mockResolvedValue({});
  await flushOutbox();
  expect(send.mock.calls[0][2]).toEqual(body);
  expect((await getScanIndex())?.items[0].quantity).toBe(3);
  expect((await offlineGetItem("x"))?.quantity).toBe(3);
});

test("direct writes invalidate overlapping downloads and rejections propagate", async () => {
  let finish!: (value: typeof base) => void;
  const download = new Promise(resolve => { finish = resolve; });
  api.mockReturnValueOnce(download).mockResolvedValueOnce({});
  const refresh = refreshScanIndex();
  await new Promise(resolve => setTimeout(resolve, 0));
  expect(api).toHaveBeenCalledTimes(2);
  await recordMovement(receive);
  finish(base);
  expect(await refresh).toBe(false);
  api.mockRejectedValueOnce(Object.assign(new Error("conflict"), { status: 409 }));
  await expect(recordMovement(receive)).rejects.toThrow("conflict");
  expect((await getScanIndex())?.items[0].quantity).toBe(5);
  expect((await getSyncState()).pending).toBe(0);
  api.mockResolvedValueOnce({ ...base, items: [{ ...base.items[0], quantity: 5 }] });
  expect(await refreshScanIndex()).toBe(true);
  expect((await getScanIndex())?.items[0].quantity).toBe(5);
});

test("temporary ids follow creation through both movement and count replay", async () => {
  const local = await queueCreateItem({ name: "hat", quantity: 0 });
  const send = jest.fn().mockRejectedValue(new Error("offline"));
  setSender(send);
  await recordMovement({ ...receive, item_id: local.id });
  await recordCount({ location_id: "a", lines: [{ item_id: local.id, counted: 2, expected: 3 }] });
  expect((await offlineGetItem(local.id))?.quantity).toBe(2);
  send.mockClear().mockResolvedValueOnce({ ...local, id: "real" }).mockResolvedValue({});
  await flushOutbox();
  expect(send.mock.calls[1][2].item_id).toBe("real");
  expect(send.mock.calls[2][2].lines[0].item_id).toBe("real");
  expect((await offlineGetItem("real"))?.quantity).toBe(2);
});

test("rejected creation drops dependent scans and reports every failure", async () => {
  const local = await queueCreateItem({ name: "hat" });
  setSender(jest.fn().mockRejectedValue(new Error("offline")));
  await recordMovement({ ...receive, item_id: local.id });
  await recordCount({ location_id: "a", lines: [{ item_id: local.id, counted: 2, expected: 3 }] });
  setSender(jest.fn().mockRejectedValue({ status: 422 }));
  await flushOutbox();
  expect((await getFailedSyncs()).map(e => e.kind)).toEqual(["create_item", "stock_receive", "stock_count"]);
  expect((await getSyncState()).pending).toBe(0);
});

test("an unresolved local id never goes over the wire", async () => {
  const send = jest.fn().mockResolvedValue({});
  setSender(send);
  await recordMovement({ ...receive, item_id: "local_missing" });
  await flushOutbox();
  expect(send).not.toHaveBeenCalled();
  // Kept where the seller can see it, not stuck in front of everything after it.
  await expect(getSyncState()).resolves.toMatchObject({ pending: 0, failed: 1 });
});
