/**
 * Offline changes the server permanently rejects (4xx) must not vanish:
 * they're recorded for the user, their optimistic effects are undone, and
 * anything that depends on a rejected offline-created item is pulled too.
 */
let AsyncStorage: any;

const OUTBOX = "outbox";
const MIRROR = "mirror";
const FAILED = "failed";

function apiError(status: number, message: string) {
  return Object.assign(new Error(message), { status });
}

const JOURNAL_KEY = "account:v1:seller:offline:journal";
async function read(key: string) {
  return JSON.parse((await AsyncStorage.getItem(JOURNAL_KEY)) ?? "null")?.[key] ?? null;
}

async function seed(key: string, value: string) {
  const prior = JSON.parse((await AsyncStorage.getItem(JOURNAL_KEY)) ?? "null");
  await AsyncStorage.setItem(JOURNAL_KEY, JSON.stringify({
    mirror: {}, outbox: [], remap: {}, pendingInvoices: [], failed: [], lastSync: null,
    ...prior, [key]: JSON.parse(value),
  }));
}

describe("offline outbox rejections", () => {
  beforeEach(async () => {
    jest.resetModules();
    AsyncStorage = require("@react-native-async-storage/async-storage").default;
    await AsyncStorage.clear();
    require("../services/session").replaceSession("seller");
  });

  it("records a rejected quick sale and restores the mirrored stock", async () => {
    await seed(MIRROR, JSON.stringify({
      item1: { id: "item1", quantity: 1, status: "in_stock" },
    }));
    await seed(OUTBOX, JSON.stringify([
      { id: "ob_1", kind: "quick_sale", path: "/transactions", method: "POST",
        body: { item_id: "item1", quantity: 1 }, createdAt: "t", attempts: 0 },
    ]));
    const sender = require("../services/offline/sender");
    sender.setSender(jest.fn().mockRejectedValue(apiError(409, "Only 0 unit(s) available.")));
    const offline = require("../services/offline/inventory");

    await offline.flushOutbox();

    expect(await read(OUTBOX)).toEqual([]);
    const failed = await read(FAILED);
    expect(failed).toHaveLength(1);
    expect(failed[0]).toMatchObject({ id: "ob_1", kind: "quick_sale", message: "Only 0 unit(s) available." });
    expect((await read(MIRROR)).item1).toMatchObject({ quantity: 1, status: "in_stock" });
    await expect(offline.getSyncState()).resolves.toMatchObject({ pending: 0, failed: 1 });
  });

  it("pulls dependents of a rejected offline-created item and keeps others", async () => {
    await seed(OUTBOX, JSON.stringify([
      { id: "ob_c", kind: "create_item", path: "/inventory", method: "POST",
        body: { name: "" }, tempId: "local_x", createdAt: "t", attempts: 0 },
      { id: "ob_u", kind: "update_item", path: "/inventory/local_x", method: "PUT",
        body: {}, createdAt: "t", attempts: 0 },
      { id: "ob_s", kind: "quick_sale", path: "/transactions", method: "POST",
        body: { item_id: "local_x" }, createdAt: "t", attempts: 0 },
      { id: "ob_other", kind: "quick_sale", path: "/transactions", method: "POST",
        body: { item_id: "real1" }, createdAt: "t", attempts: 0 },
    ]));
    const send = jest.fn()
      .mockRejectedValueOnce(apiError(422, "Name is required"))
      .mockResolvedValue({});
    require("../services/offline/sender").setSender(send);
    const offline = require("../services/offline/inventory");

    await offline.flushOutbox();

    // Only the independent sale reached the server after the rejection.
    expect(send).toHaveBeenCalledTimes(2);
    expect(send).toHaveBeenLastCalledWith("/transactions", "POST", { item_id: "real1" }, expect.objectContaining({ ownerId: "seller" }));
    expect((await read(FAILED)).map((f: any) => f.id)).toEqual(["ob_c", "ob_u", "ob_s"]);
    expect((await read(MIRROR)).local_x).toBeUndefined();
    expect(await read(OUTBOX)).toEqual([]);
  });

  it("keeps transient failures queued instead of recording them", async () => {
    await seed(OUTBOX, JSON.stringify([
      { id: "ob_t", kind: "quick_sale", path: "/transactions", method: "POST",
        body: {}, createdAt: "t", attempts: 0 },
    ]));
    require("../services/offline/sender").setSender(jest.fn().mockRejectedValue(apiError(503, "down")));
    const offline = require("../services/offline/inventory");

    await offline.flushOutbox();

    expect(await read(OUTBOX)).toHaveLength(1);
    expect(await read(FAILED)).toEqual([]);
  });

  it("keeps a rejected sale whole, sends it again after the fix, and removes it only by choice", async () => {
    await seed(MIRROR, JSON.stringify({ item1: { id: "item1", name: "Shirt", quantity: 2, status: "active" } }));
    const send = jest.fn().mockRejectedValue(apiError(409, "Only 0 available."));
    require("../services/offline/sender").setSender(send);
    const offline = require("../services/offline/inventory");
    await offline.queueSaleOrder({
      lines: [{ item_id: "item1", quantity: 2, unit_price: "20.00", size: "M" }], method: "cash", tax_rate: "7", client_request_id: "sale-1",
    });
    await offline.flushOutbox();
    const [failed] = await offline.getFailedSyncs();
    expect(failed.details).toEqual(["2 x Shirt, size M, $20.00", "Tax 7%", "Paid: cash"]);

    send.mockResolvedValue({});
    await offline.retryFailedSync(failed.id);
    await new Promise((resolve) => setTimeout(resolve, 50)); // it goes by itself
    expect(send.mock.calls.at(-1)[2]).toMatchObject({ client_request_id: "sale-1" });
    await expect(offline.getSyncState()).resolves.toMatchObject({ pending: 0, failed: 0 });

    await seed(FAILED, JSON.stringify([{ id: "x" }, { id: "y" }]));
    await offline.dismissFailedSync("x");
    expect(await read(FAILED)).toEqual([{ id: "y" }]);
  });

  it("says what was in every kind of change", async () => {
    await seed(MIRROR, JSON.stringify({ i: { id: "i", name: "Shirt", quantity: 9 } }));
    const entry = (kind: string, body: object, path = "/x") => ({ id: kind, kind, path, method: "POST", body, createdAt: "t", attempts: 0 });
    await seed(OUTBOX, JSON.stringify([
      entry("quick_sale", { item_id: "i", gross_amount: "5.00", method: "cash" }),
      entry("trade", { give: [{ item_id: "i", value: "9.00" }], get: [{ name: "Hat", value: "4.00" }], cash_amount: "5.00" }),
      entry("create_invoice", { customer_name: "Sam", items: [{ description: "Shirt", quantity: 1, unit_price: "5.00" }] }),
      entry("create_item", { name: "Cap", size: "L" }),
      entry("update_item", { name: "x" }, "/inventory/i"),
      entry("stock_count", { lines: [{ item_id: "i", counted: 3, expected: 9 }] }),
      entry("stock_receive", { item_id: "i", quantity: 4 }),
      entry("item_photos", { photo_front: "data:x", photo_back: null }, "/inventory/i/photos"),
    ]));
    require("../services/offline/sender").setSender(jest.fn().mockRejectedValue(apiError(422, "No")));
    const offline = require("../services/offline/inventory");
    await offline.flushOutbox();
    const said = Object.fromEntries((await offline.getFailedSyncs()).map((f: any) => [f.kind, f.details]));
    expect(said).toEqual({
      quick_sale: ["Shirt, $5.00, cash"], trade: ["Gave 1 x Shirt, $9.00", "Got Hat, $4.00", "Cash $5.00"],
      create_invoice: ["Sam", "1 x Shirt, $5.00"], create_item: ["1 x Cap, size L"], update_item: ["Shirt"],
      stock_count: ["Shirt: counted 3"], stock_receive: ["4 x Shirt"], item_photos: ["Shirt"],
    });
    await offline.dismissFailedSync("item_photos");
    expect(await offline.getFailedSyncs()).toHaveLength(7);
  });

  it("sends a checkout again after the app was closed before its answer came", async () => {
    let offline = require("../services/offline/inventory");
    await offline.rememberCheckout({ lines: [], method: "cash", client_request_id: "sale-2" });
    const send = jest.fn().mockResolvedValue({});
    require("../services/offline/sender").setSender(send);
    await offline.flushOutbox();
    expect(send).not.toHaveBeenCalled(); // still waiting for its own answer

    jest.resetModules(); // the app starts again
    const saved = await AsyncStorage.getItem(JOURNAL_KEY);
    AsyncStorage = require("@react-native-async-storage/async-storage").default;
    await AsyncStorage.setItem(JOURNAL_KEY, saved);
    require("../services/session").replaceSession("seller");
    require("../services/offline/sender").setSender(send);
    offline = require("../services/offline/inventory");
    await offline.flushOutbox();
    expect(send).toHaveBeenCalledTimes(1);
    expect(send.mock.calls[0][2]).toMatchObject({ client_request_id: "sale-2" });
    expect(await read("unanswered")).toEqual({});
  });

  it("trying a dependent change again brings its new item along, and never blocks what follows", async () => {
    const send = jest.fn().mockRejectedValue(apiError(403, "Free plan is full"));
    require("../services/offline/sender").setSender(send);
    const offline = require("../services/offline/inventory");
    const item = await offline.queueCreateItem({ name: "Cap", quantity: 3 });
    await offline.queueSaleOrder({ lines: [{ item_id: item.id, quantity: 1, unit_price: "9.00" }], method: "cash" });
    await offline.flushOutbox();
    const failed = await offline.getFailedSyncs();
    expect(failed.map((f: any) => f.kind)).toEqual(["create_item", "sale_order"]);
    expect(failed[1].details).toEqual(["1 x Cap, $9.00", "Paid: cash"]);

    send.mockReset().mockResolvedValue({ id: "real" });
    await offline.retryFailedSync(failed[1].id);
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(send.mock.calls.map(([path]: any) => path)).toEqual(["/inventory", "/transactions/order"]);
    expect(send.mock.calls[1][2].lines[0].item_id).toBe("real");

    // Its item was removed from the list: the sale is refused again, and later sales still go.
    await seed(FAILED, JSON.stringify([{ ...failed[1], entry: { ...failed[1].entry, body: { lines: [{ item_id: "local_gone" }], method: "cash" } } }]));
    send.mockClear();
    await offline.retryFailedSync(failed[1].id);
    await offline.queueSaleOrder({ lines: [{ item_id: "x", quantity: 1, unit_price: "1.00" }], method: "cash" });
    await offline.flushOutbox();
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(send).toHaveBeenCalledTimes(1);
    await expect(offline.getSyncState()).resolves.toMatchObject({ pending: 0, failed: 1 });
  });
});
