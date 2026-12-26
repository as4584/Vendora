import { Alert, Linking } from "react-native";
import { fireEvent, render, waitFor } from "@testing-library/react-native";
import { PriceSources } from "../components/PriceSources";

const source = { name: "TCGplayer", price: "20.50", date: "2026-12-25", url: "https://example.com/card" };

afterEach(() => jest.restoreAllMocks());

it("shows five prices and opens only secure links", () => {
  const open = jest.spyOn(Linking, "openURL").mockResolvedValue(true);
  const sources = [source, ...[null, "http://example.com", "javascript:void(0)", null, null].map((url, i) => ({
    ...source, name: `Store ${i}`, url,
  }))];
  const s = render(<PriceSources sources={sources} />);
  s.getByText("Where this price comes from");
  expect(s.getAllByText("Updated Dec 25")).toHaveLength(5);
  fireEvent.press(s.getByLabelText("Show all"));
  s.getByText("Store 4 · $20.50");
  expect(s.getAllByRole("link")).toHaveLength(1);
  fireEvent.press(s.getByRole("link"));
  expect(open).toHaveBeenCalledWith(source.url);
});

it("explains a failed open", async () => {
  jest.spyOn(Linking, "openURL").mockRejectedValue(new Error());
  const alert = jest.spyOn(Alert, "alert").mockImplementation(() => {});
  const s = render(<PriceSources sources={[source]} />);
  fireEvent.press(s.getByRole("link"));
  await waitFor(() => expect(alert).toHaveBeenCalledWith("Could not open this page."));
});

it("hides the heading for older responses", () => {
  expect(render(<PriceSources />).toJSON()).toBeNull();
});
