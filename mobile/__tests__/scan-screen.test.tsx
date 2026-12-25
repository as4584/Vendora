import React from "react";
import { fireEvent, render, waitFor } from "@testing-library/react-native";
import * as service from "../services/scanInventory";

const mockPush = jest.fn();
jest.mock("expo-router", () => ({
  useRouter: () => ({ push: mockPush }),
  useLocalSearchParams: () => ({ id: "b" }),
  useFocusEffect: (fn: () => void) => jest.requireActual("react").useEffect(fn, [fn]),
}));
jest.mock("expo-camera", () => ({ useCameraPermissions: () => [{ granted: false }, jest.fn()] }));
jest.mock("../services/sounds", () => ({ playSound: jest.fn() }));
jest.mock("../services/scanInventory");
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
jest.mock("../services/api", () => ({ getItem: async () => ({}) }));
jest.mock("../components/UnknownBarcodeSheet", () => ({ UnknownBarcodeSheet: () => null }));

it("rejects a product as destination, retries once and reverses the saved move", async () => {
  mock.recordMovement.mockRejectedValueOnce(new Error("Try again")).mockResolvedValue({ pending: true });
  const s = render(<Scan />);
  const scan = (code: string) => {
    const input = s.getByLabelText("Barcode");
    fireEvent.changeText(input, code);
    fireEvent(input, "submitEditing", { nativeEvent: { text: code } });
  };
  scan("i");
  fireEvent.press(await s.findByText("Move"));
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
  fireEvent.press(await s.findByText("Receive stock"));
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
    expect(s.getByText("Not shelved: 2")).toBeTruthy();
    fireEvent.press(s.getByText("Move"));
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
    fireEvent.press(await s.findByText("Move"));
    fireEvent.press(s.getByText("Not shelved (2)"));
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
    fireEvent.press(s.getByText("Sell item"));
    expect(mockPush).toHaveBeenLastCalledWith({ pathname: "/inventory/sale", params: { add: "i" } });
    fireEvent.press(s.getByText("Receive stock"));
    fireEvent.press(s.getByText("Cancel"));
    fireEvent.press(s.getByText("Scan next product"));
    expect(s.queryByText("Product identified")).toBeNull();
    expect(mock.recordMovement).not.toHaveBeenCalled();
  });
});
