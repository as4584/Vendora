import React from "react";
import { fireEvent, render, waitFor } from "@testing-library/react-native";
import * as api from "../services/api";
import AddCosts from "../app/(tabs)/inventory/add-costs";

jest.mock("expo-router", () => ({
  useLocalSearchParams: () => ({ field: "price" }),
  useRouter: () => ({ back: jest.fn() }),
  useFocusEffect: (cb: () => void) => { const R = require("react"); R.useEffect(cb, []); },
}));
jest.mock("../services/api", () => ({ listItems: jest.fn(), updateItem: jest.fn() }));

it("copies estimates on request and saves only selected prices", async () => {
  const estimate = { low: "20.00", high: "35.00", value: "28.00" };
  (api.listItems as jest.Mock).mockResolvedValue({ items: [
    { id: "a", name: "Lamp", estimate },
    { id: "b", name: "Desk", estimate: { ...estimate, value: "30" } },
    { id: "c", name: "Mug" },
  ], total: 3 });
  (api.updateItem as jest.Mock).mockResolvedValue({});
  const screen = render(<AddCosts />);
  await screen.findByText("Lamp");
  const box = (name: string) => screen.getByLabelText("Price for " + name);
  expect(box("Lamp").props.value).toBe("");
  fireEvent.press(screen.getByLabelText("Use Est. $20 to $35 for Lamp"));
  expect(box("Lamp").props.value).toBe("28.00");
  expect(box("Desk").props.value).toBe("");
  fireEvent.changeText(box("Lamp"), "17");
  fireEvent.press(screen.getByText("Fill all with estimates"));
  expect(box("Lamp").props.value).toBe("17");
  expect(box("Desk").props.value).toBe("30");
  expect(box("Mug").props.value).toBe("");
  expect(api.updateItem).not.toHaveBeenCalled();
  fireEvent.press(screen.getByText("Save 2 prices"));
  await waitFor(() => expect(api.updateItem).toHaveBeenCalledTimes(2));
  expect(api.updateItem).toHaveBeenCalledWith("b", { expected_sell_price: "30" });
});
