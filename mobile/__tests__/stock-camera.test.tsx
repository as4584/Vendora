/** A camera reports the same label many times a second; one look must be one scan. */
import React from "react";
import { act, fireEvent, render, waitFor } from "@testing-library/react-native";
import * as service from "../services/scanInventory";

let mockGranted = true;
let mockFrame: (e: { data: string }) => void = () => {};
const mockRequest = jest.fn();
const mockPush = jest.fn();
let mockSheet: any;
jest.mock("expo-camera", () => ({
  useCameraPermissions: () => [{ granted: mockGranted }, mockRequest],
  CameraView: (p: any) => { mockFrame = p.onBarcodeScanned; return null; },
}));
jest.mock("expo-router", () => ({
  useRouter: () => ({ push: mockPush }),
  useFocusEffect: (fn: () => void) => jest.requireActual("react").useEffect(fn, [fn]),
}));
jest.mock("../services/sounds", () => ({ playSound: jest.fn() }));
jest.mock("../components/ScannerOverlay", () => ({ ScannerOverlay: () => null }));
jest.mock("../services/scanInventory");
jest.mock("../services/api", () => ({ getItem: async () => ({ photo_front_url: "https://img.test/a.jpg" }) }));
jest.mock("../components/UnknownBarcodeSheet", () => ({ UnknownBarcodeSheet: (p: any) => { mockSheet = p; return null; } }));
import { CodeReader, Quantity } from "../components/StockControls";
import Scan from "../app/(tabs)/inventory/scan";

const mock = service as jest.Mocked<typeof service>;
beforeEach(() => {
  jest.clearAllMocks();
  mockGranted = true;
  mock.refreshScanIndex.mockResolvedValue(true);
  mock.listLocations.mockResolvedValue([]);
});

it("sends one scan while the label stays in view, and reads the next label", async () => {
  const onCode = jest.fn(async (_: string) => true);
  render(<CodeReader hint="Scan" onCode={onCode} />);
  await act(async () => { for (let i = 0; i < 30; i++) mockFrame({ data: "RSQ-000001" }); });
  await act(async () => { for (let i = 0; i < 30; i++) mockFrame({ data: "RSQ-000001" }); });
  expect(onCode).toHaveBeenCalledTimes(1);
  await act(async () => mockFrame({ data: "RSL-ABCDEF" }));
  expect(onCode.mock.calls.map(c => c[0])).toEqual(["RSQ-000001", "RSL-ABCDEF"]);
});

it("asks for the camera, and typing still works without it", async () => {
  mockGranted = false;
  const onCode = jest.fn(async (_: string) => { throw new Error("x"); });
  const s = render(<CodeReader hint="Scan" onCode={onCode} />);
  fireEvent.press(s.getByText("Enable camera"));
  expect(mockRequest).toHaveBeenCalled();
  fireEvent.changeText(s.getByLabelText("Barcode"), " A1 ");
  await act(async () => { fireEvent(s.getByLabelText("Barcode"), "submitEditing", { nativeEvent: { text: " A1 " } }); });
  expect(onCode).toHaveBeenCalledWith("A1");
});

it("quantity stays within what the shelf holds", () => {
  const onChange = jest.fn();
  const s = render(<Quantity name="Mug" value={2} min={1} max={3} onChange={onChange} />);
  const box = s.getByLabelText("Quantity for Mug");
  fireEvent.changeText(box, "50");
  expect(onChange).toHaveBeenLastCalledWith(3);
  fireEvent.changeText(box, "abc");
  expect(onChange).toHaveBeenCalledTimes(1);
  fireEvent.changeText(box, "");
  expect(onChange).toHaveBeenLastCalledWith(1);
  fireEvent(box, "blur");
  expect(box.props.value).toBe("2");
  fireEvent.press(s.getByLabelText("Increase Mug"));
  expect(onChange).toHaveBeenLastCalledWith(3);
});

it("an unknown barcode can be linked, added or turned into a rule", async () => {
  mock.lookupScan.mockResolvedValueOnce({ code: "999", kind: "unknown", matched_by: null, item: null, location: null });
  const s = render(<Scan />);
  await act(async () => mockFrame({ data: "999" }));
  expect(mockSheet.code).toBe("999");
  mock.lookupScan.mockResolvedValue({ code: "999", kind: "item", matched_by: "linked", location: null,
    item: { id: "i", name: "Mug", quantity: 1, levels: [], sold: 0 } } as any);
  await act(async () => mockSheet.onLinked({ id: "i", upc: null }));
  await waitFor(() => expect(s.getByText("Product identified")).toBeTruthy());
  expect(s.getByLabelText("Product photo").props.source.uri).toBe("https://img.test/a.jpg");
  act(() => mockSheet.onAddNew("999"));
  expect(mockPush).toHaveBeenLastCalledWith({ pathname: "/inventory/add", params: { upc: "999" } });
  act(() => mockSheet.onMakeRule("999"));
  expect(mockPush).toHaveBeenLastCalledWith({ pathname: "/settings/barcode-rules", params: { sample: "999" } });
  act(() => mockSheet.onClose());
});
