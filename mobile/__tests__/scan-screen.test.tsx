import React from "react";
import { act, fireEvent, render, waitFor } from "@testing-library/react-native";
import * as service from "../services/scanInventory";
import { takeNewItem } from "../services/newItem";

const mockPush = jest.fn();
let mockParams: Record<string, string> = { id: "b" };
jest.mock("expo-router", () => ({
  useRouter: () => ({ push: mockPush }),
  useLocalSearchParams: () => mockParams,
  useFocusEffect: (fn: () => void) => jest.requireActual("react").useEffect(fn, [fn]),
}));
jest.mock("expo-camera", () => ({ useCameraPermissions: () => [{ granted: false }, jest.fn()] }));
jest.mock("../services/sounds", () => ({ playSound: jest.fn() }));
jest.mock("../services/scanInventory");
let mockOnline = false;
jest.mock("../services/offline", () => ({ ...jest.requireActual("../services/offline"), isOnline: () => mockOnline }));
const mockResolve = jest.fn();
jest.mock("../services/smartScan", () => ({ resolveScan: (...a: unknown[]) => mockResolve(...a), isLabelReaderAvailable: () => false }));
const mockShoot = jest.fn();
jest.mock("../utils/takePhoto", () => ({ takeItemPhoto: () => mockShoot(), photoError: (e: Error) => e.message }));
const shelf = { id: "b", code: "A01-B2", units: 5, products: 1 };
const item = { id: "i", name: "Shirt", quantity: 5, levels: [], sold: 2 };
const mock = service as jest.Mocked<typeof service>;
beforeEach(() => {
  jest.clearAllMocks();
  mock.refreshScanIndex.mockResolvedValue(true);
  mock.listLocations.mockResolvedValue([shelf] as any);
  mock.lookupScan.mockImplementation(async code => ({ code, item: code === "i" ? item : null,
    kind: code === "i" ? "item" : "location", location: code === "i" ? null : shelf } as any));
});
import Scan from "../app/(tabs)/inventory/scan";
const mockUpload = jest.fn();
jest.mock("../services/api", () => ({ getItem: async () => ({}), uploadItemPhotos: (...a: unknown[]) => mockUpload(...a) }));

it("rejects a product as destination, retries once and reverses the saved move", async () => {
  mock.recordMovement.mockRejectedValueOnce(new Error("Try again")).mockResolvedValue({ pending: true });
  const s = render(<Scan />);
  const scan = (code: string) => {
    const input = s.getByLabelText("Barcode");
    fireEvent.changeText(input, code);
    fireEvent(input, "submitEditing", { nativeEvent: { text: code } });
  };
  scan("i");
  fireEvent.press(await s.findByText("Put on a shelf"));
  scan("i");
  await s.findByText("That is a product. Scan the shelf.");
  expect(mock.recordMovement).not.toHaveBeenCalled();
  scan("b");
  fireEvent.press(await s.findByText("Confirm"));
  fireEvent.press(await s.findByText("Try again").then(() => s.getByText("Confirm")));
  await s.findByText("Moved 5 to A01-B2");
  expect(mock.recordMovement.mock.calls[0][0]).toEqual(mock.recordMovement.mock.calls[1][0]);
  fireEvent.press(s.getByText("Undo"));
  await waitFor(() => expect(mock.recordMovement).toHaveBeenLastCalledWith(expect.objectContaining({
    from_location_id: "b", to_location_id: null, quantity: 5,
  })));
});
it("receives stock without a shelf and opens a scanned shelf", async () => {
  mock.recordMovement.mockResolvedValue({ pending: true });
  const s = render(<Scan />);
  fireEvent(s.getByLabelText("Barcode"), "submitEditing", { nativeEvent: { text: "i" } });
  fireEvent.press(await s.findByText("Add inventory"));
  fireEvent.changeText(s.getByLabelText("Quantity for Shirt"), "7");
  fireEvent.press(s.getByText("Confirm"));
  await s.findByText("Saved on this phone, will sync");
  expect(mock.recordMovement).toHaveBeenCalledWith(expect.objectContaining({
    kind: "receive", quantity: 7, from_location_id: null, to_location_id: null,
  }));
  fireEvent(s.getByLabelText("Barcode"), "submitEditing", { nativeEvent: { text: "b" } });
  await waitFor(() => expect(mockPush).toHaveBeenCalledWith({ pathname: "/inventory/location", params: { id: "b" } }));
});


describe("scanning, step by step", () => {
  const sounds = jest.requireMock("../services/sounds").playSound as jest.Mock;
  const other = { id: "a", code: "A01-A1", units: 3, products: 1 };
  const shelved = { ...item, name: "Mug", levels: [{ location_id: "a", quantity: 3 }] };
  const typed = (s: ReturnType<typeof render>) => (code: string) =>
    fireEvent(s.getByLabelText("Barcode"), "submitEditing", { nativeEvent: { text: code } });
  beforeEach(() => {
    mock.listLocations.mockResolvedValue([other, shelf] as any);
    mock.recordMovement.mockReset().mockResolvedValue({ pending: false });
    mock.lookupScan.mockImplementation(async code => {
      if (code === "boom") throw new Error("Server is down");
      return { code, kind: "unknown", matched_by: null, item: code === "m" ? shelved : null,
        location: [other, shelf].find(l => l.id === code) ?? null } as any;
    });
  });

  it("moves part of a shelf to another shelf by scanning", async () => {
    const s = render(<Scan />);
    typed(s)("m");
    await s.findByText("A01-A1: 3");
    expect(s.getByText("Not on a shelf: 2")).toBeTruthy();
    fireEvent.press(s.getByText(/^Put on a/));
    typed(s)("a"); // the shelf it is already on
    await s.findByText("Choose a different shelf.");
    typed(s)("zzz");
    await s.findByText("Shelf not found.");
    typed(s)("a01-b2"); // typing the shelf's name works like scanning it
    await s.findByText("To A01-B2");
    fireEvent.press(s.getByLabelText("Decrease Mug"));
    fireEvent.press(s.getByText("Confirm"));
    await s.findByText("Moved 2 to A01-B2");
    expect(mock.recordMovement).toHaveBeenCalledWith(expect.objectContaining({
      kind: "move", item_id: "i", from_location_id: "a", to_location_id: "b", quantity: 2 }));
  });

  it("never offers more than the chosen source holds", async () => {
    const s = render(<Scan />);
    typed(s)("m");
    fireEvent.press(await s.findByText("Put on another shelf"));
    fireEvent.press(s.getByText("Not on a shelf (2)"));
    fireEvent.press(s.getByText("A01-A1"));
    fireEvent.changeText(s.getByLabelText("Quantity for Mug"), "99");
    fireEvent.press(s.getByText("Confirm"));
    await waitFor(() => expect(mock.recordMovement).toHaveBeenCalledWith(expect.objectContaining({
      from_location_id: null, to_location_id: "a", quantity: 2 })));
  });

  it("only beeps for a scan that worked", async () => {
    const s = render(<Scan />);
    typed(s)("boom");
    await s.findByText("Server is down");
    expect(sounds).not.toHaveBeenCalled();
    typed(s)("m");
    await s.findByText("Product identified");
    expect(sounds).toHaveBeenCalledTimes(1);
    fireEvent.press(s.getByText("Sell it"));
    expect(mockPush).toHaveBeenLastCalledWith({ pathname: "/inventory/sale", params: { add: "i", at: expect.any(String) } });
    fireEvent.press(s.getByText("Add inventory"));
    fireEvent.press(s.getByText("Cancel"));
    fireEvent.press(s.getByText("Scan the next one"));
    expect(s.queryByText("Product identified")).toBeNull();
    expect(mock.recordMovement).not.toHaveBeenCalled();
  });
});
it("a size label shows that size, and every action keeps it", async () => {
  const shoe = { ...item, id: "s", name: "Runner", sizes: [{ size: "10", quantity: 0, codes: [] }, { size: "11", quantity: 2, codes: [] }] };
  mock.lookupScan.mockResolvedValue({ code: "HR-11", kind: "item", item: shoe, size: "11", location: null, matched_by: "linked" } as any);
  const s = render(<Scan />);
  fireEvent(s.getByLabelText("Barcode"), "submitEditing", { nativeEvent: { text: "HR-11" } });
  expect(await s.findByText("Left in 11")).toBeTruthy();
  expect(s.getByText("HR-11")).toBeTruthy();
  expect(s.queryByText("See every single one")).toBeNull();
  fireEvent.press(s.getByText("Sell it"));
  expect(mockPush).toHaveBeenLastCalledWith({ pathname: "/inventory/sale", params: { add: "s", size: "11", at: expect.any(String) } });
  fireEvent.press(s.getByText("Print label"));
  expect(mockPush).toHaveBeenLastCalledWith({ pathname: "/inventory/label", params: { id: "s", size: "11" } });
  fireEvent.press(s.getByText("Add inventory"));
  expect(mockPush).toHaveBeenLastCalledWith({ pathname: "/inventory/restock", params: { id: "s", size: "11" } });
  mock.lookupScan.mockResolvedValue({ code: "HR-10", kind: "item", item: shoe, size: "10", location: null, matched_by: "linked" } as any);
  fireEvent.press(s.getByText("Scan the next one"));
  fireEvent(s.getByLabelText("Barcode"), "submitEditing", { nativeEvent: { text: "HR-10" } });
  expect(await s.findByText("Left in 10")).toBeTruthy();
  expect(s.getByText("Sell it").parent?.parent?.props.accessibilityState?.disabled ?? true).toBeTruthy();
});
it("a sticker that already sold is a warning, not a green check", async () => {
  mock.lookupScan.mockResolvedValue({ code: "RSN-000005", kind: "item", item, location: null, matched_by: "unit", unit: { code: "RSN-000005", size_key: "", status: "sold" } } as any);
  const s = render(<Scan />);
  fireEvent(s.getByLabelText("Barcode"), "submitEditing", { nativeEvent: { text: "RSN-000005" } });
  expect(await s.findByText("This one already sold")).toBeTruthy();
  expect(s.queryByText("Product identified")).toBeNull();
  mockPush.mockClear();
  fireEvent.press(s.getByText("Sell it"));
  expect(mockPush).not.toHaveBeenCalled();
  fireEvent.press(s.getByText("See every single one"));
  expect(mockPush).toHaveBeenCalledWith({ pathname: "/inventory/units", params: { id: "i" } });
});

it("something new goes straight to its details, filled in, and there are ways in without a barcode", async () => {
  mock.lookupScan.mockResolvedValue({ code: "NEW", kind: "unknown", item: null, location: null, matched_by: null } as any);
  mock.listLocations.mockResolvedValue([]);
  mockResolve.mockResolvedValueOnce({ fields: { name: "Dunk" } }).mockRejectedValueOnce(new Error("offline"));
  const s = render(<Scan />);
  const type = (text: string) => fireEvent(s.getByLabelText("Barcode"), "submitEditing", { nativeEvent: { text } });
  type("NEW");
  await waitFor(() => expect(mockPush).toHaveBeenCalledWith("/inventory/new"));
  expect(takeNewItem()).toEqual({ upc: "NEW", fields: { name: "Dunk" } });
  expect(takeNewItem()).toBeNull();
  fireEvent.press(s.getByLabelText("Type it in"));
  expect(takeNewItem()).toEqual({});
  fireEvent.press(s.getByLabelText("Google Sheet or Excel"));
  expect(mockPush).toHaveBeenLastCalledWith("/inventory/import");
  mockShoot.mockResolvedValueOnce(null).mockResolvedValueOnce({ photo: "data:x", fields: { brand: "Nike" } }).mockRejectedValueOnce(new Error("Allow the camera"));
  const photo = () => act(async () => { fireEvent.press(s.getByLabelText("Take a photo")); });
  mockPush.mockClear();
  await photo();
  expect(mockPush).not.toHaveBeenCalled();
  await photo();
  expect(takeNewItem()).toEqual({ photo: "data:x", fields: { brand: "Nike" } });
  await photo();
  expect(s.getByText("Allow the camera")).toBeTruthy();
});
it("a product with no picture asks for one, and shelves stay out of the way when there are none", async () => {
  mock.listLocations.mockResolvedValue([]);
  const s = render(<Scan />);
  fireEvent(s.getByLabelText("Barcode"), "submitEditing", { nativeEvent: { text: "i" } });
  await s.findByText("Product identified");
  expect(s.queryByText(/shelf/)).toBeNull();
  mockShoot.mockRejectedValueOnce(new Error("No camera")).mockResolvedValueOnce(null).mockResolvedValueOnce({ photo: "data:p", fields: {} });
  for (let i = 0; i < 3; i++) await act(async () => { fireEvent.press(s.getByLabelText("Add a photo")); });
  expect(mockUpload).toHaveBeenCalledWith("i", "data:p", null);
  expect(s.getByLabelText("Product photo")).toBeTruthy();
});
it("the scan button starts over; coming back does not", async () => {
  mockParams = { new: "1" };
  const s = render(<Scan />);
  fireEvent(s.getByLabelText("Barcode"), "submitEditing", { nativeEvent: { text: "i" } });
  await s.findByText("Product identified");
  s.rerender(<Scan />);
  expect(s.getByText("Product identified")).toBeTruthy();
  mockParams = { new: "2" };
  s.rerender(<Scan />);
  expect(s.queryByText("Product identified")).toBeNull();
  await act(async () => {});
});

it("the full page is one tap away, and numbered items list every one", async () => {
  mock.lookupScan.mockResolvedValue({ code: "i", kind: "item", item: { ...item, units: [{ code: "RSN-000001", size_key: "", status: "in_stock" }] }, location: null, matched_by: "sku" } as any);
  mockOnline = true;
  const s = render(<Scan />);
  fireEvent(s.getByLabelText("Barcode"), "submitEditing", { nativeEvent: { text: "i" } });
  fireEvent.press(await s.findByText("Open the full page"));
  expect(mockPush).toHaveBeenLastCalledWith({ pathname: "/inventory/[id]", params: { id: "i" } });
  fireEvent.press(s.getByText("See every single one"));
  expect(mockPush).toHaveBeenLastCalledWith({ pathname: "/inventory/units", params: { id: "i" } });
  fireEvent.press(s.getByText("Print label"));
  expect(mockPush).toHaveBeenLastCalledWith({ pathname: "/inventory/label", params: { id: "i" } });
  fireEvent.press(s.getByText("Add inventory"));
  expect(mockPush).toHaveBeenLastCalledWith({ pathname: "/inventory/restock", params: { id: "i" } });
  mockOnline = false;
});
it("shows the latest count after coming back, without scanning again", async () => {
  let focus = () => {};
  const router = jest.requireMock("expo-router");
  const plain = router.useFocusEffect;
  router.useFocusEffect = (fn: () => void) => { focus = fn; plain(fn); };
  const s = render(<Scan />);
  fireEvent(s.getByLabelText("Barcode"), "submitEditing", { nativeEvent: { text: "i" } });
  await s.findByText("Product identified");
  mock.lookupScan.mockResolvedValue({ code: "i", kind: "item", item: { ...item, quantity: 41 }, location: null, matched_by: "sku" } as any);
  await act(async () => focus());
  expect(await s.findByText("41")).toBeTruthy();
  router.useFocusEffect = plain;
});
