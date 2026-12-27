import React from "react";
import { fireEvent, render, waitFor } from "@testing-library/react-native";
import * as service from "../services/scanInventory";

const mockPush = jest.fn();
const mockBack = jest.fn();
jest.mock("expo-router", () => ({
  useRouter: () => ({ push: mockPush, back: mockBack }),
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
jest.mock("../services/api", () => ({ getItem: jest.fn().mockRejectedValue(new Error("Offline")), getToken: async () => "token" }));
jest.mock("../utils/fileActions", () => ({ downloadAndShareRemote: jest.fn() }));
import Locations from "../app/(tabs)/inventory/locations";
import Location from "../app/(tabs)/inventory/location";

it("previews the rack and prints selected shelves", async () => {
  const s = render(<Locations />);
  fireEvent.press(await s.findByText("Add a rack"));
  expect(s.getByText("A01-A1 to A01-C3, 9 shelves")).toBeTruthy();
  fireEvent.press(s.getByText("Cancel"));
  fireEvent.press(s.getByLabelText("Select A01-B2"));
  fireEvent.press(s.getByText("Print labels"));
  await waitFor(() => expect(mock.locationLabelsUrl).toHaveBeenCalledWith(["b"], "large"));
});

it("reviews the difference against the initial shelf level", async () => {
  mock.getLocation.mockResolvedValue({ location: shelf, items: [{ item, quantity: 5 }] } as any);
  mock.recordCount.mockResolvedValue({ pending: true });
  const s = render(<Location />);
  fireEvent.press(await s.findByText("Count this shelf"));
  fireEvent.changeText(await s.findByLabelText("Quantity for Shirt"), "3");
  fireEvent.press(s.getByText("Review count"));
  expect(s.getByTestId("item-thumb-empty")).toBeTruthy();
  expect(s.getByText(/Shirt.*-2/)).toBeTruthy();
  fireEvent.press(s.getByText("Save count"));
  await waitFor(() => expect(mock.recordCount).toHaveBeenCalledWith({
    location_id: "b", client_request_id: expect.any(String), lines: [{ item_id: "i", expected: 5, counted: 3 }],
  }));
});

it("counts from fresh numbers, adds a found product, and keeps the same id on retry", async () => {
  mock.getLocation.mockResolvedValueOnce({ location: shelf, items: [{ item, quantity: 5 }] } as any)
    .mockResolvedValue({ location: shelf, items: [{ item, quantity: 4 }] } as any);
  mock.recordCount.mockReset().mockRejectedValueOnce(new Error("Try again")).mockResolvedValue({ pending: false });
  mock.lookupScan.mockImplementation(async code => {
    if (code === "boom") throw new Error("Server is down");
    return { item: code === "h" ? { ...item, id: "h", name: "Hat" } : code === "i" ? item : null } as any;
  });
  const s = render(<Location />);
  const before = mock.refreshScanIndex.mock.calls.length;
  fireEvent.press(await s.findByText("Count this shelf"));
  await s.findByText("Expected: 4");
  expect(mock.refreshScanIndex.mock.calls.length).toBeGreaterThan(before);
  const scan = (code: string) => fireEvent(s.getByLabelText("Barcode"), "submitEditing", { nativeEvent: { text: code } });
  scan("boom");
  await s.findByText("Server is down");
  scan("?");
  await s.findByText("Scan a product to count it.");
  scan("h");
  await s.findByText("Expected: 0");
  scan("i"); // already listed: found, not added twice
  await waitFor(() => expect(s.getAllByText(/^Expected/)).toHaveLength(2));
  fireEvent.press(s.getByText("Review count"));
  expect(s.getByText("Hat: 0 to 1 (+1)")).toBeTruthy();
  fireEvent.press(s.getByText("Edit count"));
  fireEvent.press(s.getByText("Review count"));
  fireEvent.press(s.getByText("Save count"));
  await s.findByText("Try again");
  fireEvent.press(s.getByText("Save count"));
  await s.findByText("Count saved");
  expect(mock.recordCount.mock.calls[0]).toEqual(mock.recordCount.mock.calls[1]);
  expect(mock.recordCount.mock.calls[0][0].lines).toEqual([
    { item_id: "h", expected: 0, counted: 1 }, { item_id: "i", expected: 4, counted: 4 }]);
});

it("deletes only an empty shelf, and handles one deleted elsewhere", async () => {
  const alert = jest.spyOn(jest.requireActual("react-native").Alert, "alert").mockImplementation(() => {});
  mock.getLocation.mockReset().mockResolvedValue({ location: { ...shelf, units: 0 }, items: [] } as any);
  mock.deleteLocation.mockRejectedValueOnce(new Error("Move the stock first"));
  const s = render(<Location />);
  fireEvent.press(await s.findByText("Delete shelf"));
  const confirm = (alert.mock.calls[0][2] as any)[1];
  confirm.onPress();
  await s.findByText("Move the stock first");
  confirm.onPress();
  await waitFor(() => expect(mockBack).toHaveBeenCalled());
  mock.getLocation.mockResolvedValue(null);
  fireEvent.press(s.getByText("Count this shelf"));
  await s.findByText("This shelf was deleted.");
});

it("creates racks and shelves, searches and opens", async () => {
  mock.createLocationGrid.mockResolvedValue({ created: [shelf], skipped: ["A01-A1"] } as any);
  mock.createLocation.mockRejectedValueOnce(new Error("Shelf already exists")).mockResolvedValue(shelf as any);
  const s = render(<Locations />);
  fireEvent.press(await s.findByText("Add a rack"));
  fireEvent.changeText(s.getByLabelText("Rack name"), "b2");
  fireEvent.changeText(s.getByLabelText("How many rows?"), "99");
  fireEvent.press(s.getByText("Create rack"));
  expect(mock.createLocationGrid).not.toHaveBeenCalled();
  fireEvent.changeText(s.getByLabelText("How many rows?"), "2");
  fireEvent.changeText(s.getByLabelText("How many across?"), "4");
  fireEvent.press(s.getByText("Create rack"));
  await s.findByText("1 added, 1 already there");
  expect(mock.createLocationGrid).toHaveBeenCalledWith("B2", 2, 4);
  fireEvent.press(s.getByText("Add a shelf"));
  fireEvent.changeText(s.getByLabelText("Shelf code"), "back");
  fireEvent.press(s.getByText("Save shelf"));
  await s.findByText("Shelf already exists");
  fireEvent.press(s.getByText("Save shelf"));
  await waitFor(() => expect(mock.createLocation).toHaveBeenCalledTimes(2));
  fireEvent.changeText(await s.findByLabelText("Search shelves"), "nope");
  expect(s.getByText("No shelves match.")).toBeTruthy();
  fireEvent.changeText(s.getByLabelText("Search shelves"), "b2");
  fireEvent.press(s.getByLabelText("Open A01-B2"));
  expect(mockPush).toHaveBeenLastCalledWith({ pathname: "/inventory/location", params: { id: "b" } });
});

it("picks a label size and clears or cancels cleanly", async () => {
  const s = render(<Locations />);
  fireEvent.press(await s.findByLabelText("Select A01-B2"));
  fireEvent.press(s.getByText(/Full page/));
  fireEvent.press(s.getByText("Print labels"));
  await waitFor(() => expect(mock.locationLabelsUrl).toHaveBeenCalledWith(["b"], "sheet"));
  fireEvent.press(await s.findByText("Clear selection"));
  expect(s.queryByText("Print labels")).toBeNull();
  fireEvent.press(s.getByLabelText("Select A01-B2"));
  fireEvent.press(s.getByLabelText("Select A01-B2"));
  expect(s.queryByText("Print labels")).toBeNull();
});

it("cancelling a count saves nothing", async () => {
  mock.getLocation.mockReset().mockResolvedValue({ location: shelf, items: [{ item, quantity: 5 }] } as any);
  mock.recordCount.mockReset();
  const s = render(<Location />);
  fireEvent.press(await s.findByText("Count this shelf"));
  fireEvent.press(await s.findByLabelText("Decrease Shirt"));
  fireEvent.press(s.getByText("Cancel"));
  expect(s.getByText("Shirt: 5")).toBeTruthy();
  expect(mock.recordCount).not.toHaveBeenCalled();
});
