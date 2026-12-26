import React from "react";
import { act, fireEvent, render } from "@testing-library/react-native";
import AddCosts from "../app/(tabs)/inventory/add-costs";
import IdentifyItems from "../app/(tabs)/inventory/match";
import * as api from "../services/api";

let mockFocus: () => void;
jest.mock("@expo/vector-icons", () => ({ Ionicons: () => null }));
jest.mock("expo-router", () => ({
  useRouter: () => ({}),
  useLocalSearchParams: () => ({ field: "price" }),
  useFocusEffect: (cb: () => void) => {
    mockFocus = cb;
    require("react").useEffect(cb, [cb]);
  },
}));
jest.mock("../services/api", () => ({ listItems: jest.fn(), answerEstimate: jest.fn(), updateItem: jest.fn() }));

beforeEach(() => jest.resetAllMocks());

it("drops stale single and bulk estimates but saves a hand-typed price after refocus", async () => {
  const items = ["Cloud shoe", "Lake shoe", "Hill shoe"].map(name => ({
    id: name, name, size: "9", estimate: { low: "20", high: "35", value: "28.00" },
  }));
  (api.listItems as jest.Mock)
    .mockResolvedValueOnce({ items, total: 3 })
    .mockResolvedValueOnce({ items: items.map(i => ({ ...i, size: "11", estimate: null })), total: 3 })
    .mockResolvedValue({ items: [], total: 0 });
  const screen = render(<AddCosts />);
  fireEvent.press(await screen.findByLabelText("Use Est. $20 to $35 for Cloud shoe"));
  fireEvent.press(screen.getByText("Fill all with estimates"));
  const price = (name: string) => screen.getByLabelText("Price for " + name);
  fireEvent.changeText(price("Hill shoe"), "29");
  fireEvent.changeText(price("Hill shoe"), "28.00");
  await act(async () => { mockFocus(); });
  expect(price("Cloud shoe")).toHaveDisplayValue("");
  expect(price("Lake shoe")).toHaveDisplayValue("");
  expect(price("Hill shoe")).toHaveDisplayValue("28.00");
  await act(async () => { fireEvent.press(screen.getByText("Save 1 price")); });
  expect((api.updateItem as jest.Mock).mock.calls).toEqual([["Hill shoe", { expected_sell_price: "28" }]]);
});

it("does not carry an estimate onto a renamed product after refocus", async () => {
  (api.listItems as jest.Mock)
    .mockResolvedValueOnce({ items: [{ id: "a", name: "Lamp", estimate: {
      low: "20", high: "35", value: "28.00",
    } }], total: 1 })
    .mockResolvedValueOnce({ items: [{ id: "a", name: "Desk", estimate: null }], total: 1 });
  const screen = render(<AddCosts />);
  fireEvent.press(await screen.findByText("Fill all with estimates"));
  expect(screen.getByLabelText("Price for Lamp").props.value).toBe("28.00");
  await act(async () => { mockFocus(); });
  expect((await screen.findByLabelText("Price for Desk")).props.value).toBe("");
});

it("keeps a different size in the queue after answering", async () => {
  const options = [{ id: "one", title: "Blue", image_url: null, price: null }];
  const shoe = { id: "a", name: "Pegasus", size: "9", estimate_options: options };
  (api.listItems as jest.Mock).mockResolvedValue({
    items: [shoe, { ...shoe, id: "b", size: "11" }], pages: 1,
  });
  (api.answerEstimate as jest.Mock).mockResolvedValue({ ...shoe, estimate_options: null });
  const screen = render(<IdentifyItems />);
  await screen.findByText("2 left");
  await act(async () => { fireEvent.press(screen.getByLabelText("Blue")); });
  expect(screen.getByText("1 left")).toBeTruthy();
});
