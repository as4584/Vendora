/** Photos taken without signal wait on the phone and follow their item, whatever happens in between. */
const mockFiles = new Map<string, string>();
let mockRoot = "file:///app-1/";
jest.mock("expo-file-system/legacy", () => ({
  get documentDirectory() { return mockRoot; },
  makeDirectoryAsync: jest.fn(async () => undefined),
  writeAsStringAsync: jest.fn(async (path: string, data: string) => { mockFiles.set(path, data); }),
  readAsStringAsync: jest.fn(async (path: string) => {
    if (!mockFiles.has(path)) throw new Error("gone");
    return mockFiles.get(path);
  }),
  deleteAsync: jest.fn(async (path: string) => {
    for (const key of [...mockFiles.keys()]) if (key.startsWith(path)) mockFiles.delete(key);
  }),
}));

import AsyncStorage from "@react-native-async-storage/async-storage";
import { Platform } from "react-native";
import * as offline from "../services/offline";
import { dropAllPhotos, keepPhoto } from "../services/offline/photos";
import { eraseAccountData } from "../services/offline/store";
import { setSender } from "../services/offline/sender";
import { replaceSession } from "../services/session";

const send = jest.fn();
const settle = () => new Promise((resolve) => setTimeout(resolve, 50));

beforeEach(async () => {
  await AsyncStorage.clear();
  mockFiles.clear();
  mockRoot = "file:///app-1/";
  replaceSession("shop");
  send.mockReset().mockRejectedValue(new Error("no signal"));
  setSender(send);
});

it("goes up after its new item, under the item's real id, even when an app update moved the files", async () => {
  const item = await offline.queueCreateItem({ name: "Cap" } as never);
  await offline.queuePhotos(item.id, "data:image/jpeg;base64,FRONT", null);
  await settle();
  expect([...mockFiles.values()]).toEqual(["FRONT"]);
  const stored = (await AsyncStorage.getItem("account:v1:shop:offline:journal"))!;
  expect(stored).not.toContain("FRONT"); // the journal stays small
  expect((await offline.offlineGetItem(item.id))?.photo_front_url).toMatch(/^file:\/\/\/app-1\/pending-photos\/shop\//);

  for (const [path, data] of [...mockFiles]) { mockFiles.delete(path); mockFiles.set(path.replace("app-1", "app-2"), data); }
  mockRoot = "file:///app-2/";
  send.mockReset().mockResolvedValue({ id: "real", name: "Cap" });
  await offline.flushOutbox();
  expect(send.mock.calls.map(([path, method]) => `${method} ${path}`)).toEqual(["POST /inventory", "PATCH /inventory/real/photos"]);
  expect(send.mock.calls[1][2]).toEqual({ photo_front: "data:image/jpeg;base64,FRONT", photo_back: null });
  expect(mockFiles.size).toBe(0);
  await expect(offline.getSyncState()).resolves.toMatchObject({ pending: 0, failed: 0 });
});

it("a photo that is gone does not hold up the sales behind it", async () => {
  await offline.queuePhotos("i", "data:image/jpeg;base64,X", null);
  await settle();
  mockFiles.clear();
  send.mockReset().mockResolvedValue({});
  await offline.flushOutbox();
  expect(send.mock.calls[0][2]).toEqual({ photo_front: null, photo_back: null });
  await expect(offline.getSyncState()).resolves.toMatchObject({ pending: 0 });
});

it("removing a rejected photo removes its file", async () => {
  send.mockRejectedValue(Object.assign(new Error("Too big"), { status: 413 }));
  await offline.queuePhotos("i", "data:image/jpeg;base64,X", null);
  await offline.flushOutbox();
  const [failed] = await offline.getFailedSyncs();
  expect(failed).toMatchObject({ kind: "item_photos", message: "Too big" });
  expect(mockFiles.size).toBe(1);
  await offline.dismissFailedSync(failed.id);
  expect(mockFiles.size).toBe(0);
});

it("a deleted account leaves nothing behind, and other accounts keep theirs", async () => {
  await keepPhoto("shop", "data:image/jpeg;base64,A");
  await keepPhoto("other", "data:image/jpeg;base64,B");
  await AsyncStorage.setItem("account:v1:shop:x", "1");
  await AsyncStorage.setItem("account:v1:other:x", "1");
  await dropAllPhotos("shop");
  await eraseAccountData("shop");
  expect([...mockFiles.values()]).toEqual(["B"]);
  expect((await AsyncStorage.getAllKeys()).filter((key) => !key.includes("offline"))).toEqual(["account:v1:other:x"]);
});

it("keeps the picture itself in a browser, where there are no files", async () => {
  const os = Object.getOwnPropertyDescriptor(Platform, "OS")!;
  Object.defineProperty(Platform, "OS", { configurable: true, value: "web" });
  try {
    await expect(keepPhoto("shop", "data:image/jpeg;base64,A")).resolves.toBe("data:image/jpeg;base64,A");
  } finally {
    Object.defineProperty(Platform, "OS", os);
  }
});

it("takes turns with other browser tabs", async () => {
  const names: string[] = [];
  const nav = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: {
    locks: { request: (name: string, work: () => Promise<unknown>) => { names.push(name); return work(); } },
  } });
  try {
    await offline.rememberCheckout({ lines: [], method: "cash", client_request_id: "a" } as never);
    await offline.forgetCheckout("a");
  } finally {
    if (nav) Object.defineProperty(globalThis, "navigator", nav);
  }
  expect(new Set(names)).toEqual(new Set(["account:v1:shop:offline:journal"]));
});
