import React from "react";
import { Image } from "react-native";
import { act, fireEvent, render } from "@testing-library/react-native";
import IdentifyItems from "../app/(tabs)/inventory/match";
import { WhichOneIsIt } from "../components/WhichOneIsIt";
import { answerEstimate, listItems, type InventoryItem } from "../services/api";

jest.mock("@expo/vector-icons", () => ({ Ionicons: () => null }));
const mockPush = jest.fn();
jest.mock("expo-router", () => ({
  useRouter: () => ({ push: mockPush, navigate: mockPush }),
  useFocusEffect: (cb: () => void) => require("react").useEffect(cb, [cb]),
}));
jest.mock("../services/api", () => ({ answerEstimate: jest.fn(), listItems: jest.fn() }));

const item = {
  id: "a", name: "Headphones",
  estimate_options: [
    { id: "one", title: "Blue", image_url: "https://example.org/a.jpg", price: "119.99" },
    { id: "two", title: "Black", image_url: null, price: null },
  ],
} as InventoryItem;
beforeEach(() => {
  jest.resetAllMocks();
  (listItems as jest.Mock).mockResolvedValueOnce({ items: [item, { ...item, id: "b", name: "Lamp" }], pages: 2 })
    .mockResolvedValueOnce({ items: [{ ...item, id: "c", name: "Desk" }], pages: 2 });
});

it.each(["Skip", "Next"])("advances only once on a double tap of %s", async label => {
  const s = render(<IdentifyItems />);
  await s.findByText("Headphones");
  if (label === "Next") {
    (answerEstimate as jest.Mock).mockResolvedValueOnce({});
    fireEvent.press(s.getByText("None of these"));
  }
  const button = await s.findByText(label);
  act(() => {
    fireEvent.press(button);
    fireEvent.press(button);
  });
  s.getByText("Lamp");
  s.getByText("2 left");
});

it("shows photos or icons, answers once, skips and finishes across pages", async () => {
  let finish!: () => void;
  (answerEstimate as jest.Mock).mockReturnValue(new Promise<void>(resolve => { finish = resolve; }));
  const s = render(<IdentifyItems />);
  await s.findByText("Headphones");
  expect(listItems).toHaveBeenCalledWith({ needsMatch: true, page: 2 });
  s.getByText("3 left");
  fireEvent(s.UNSAFE_getByType(Image), "error");
  expect(s.UNSAFE_queryAllByType(Image)).toHaveLength(0);
  fireEvent.press(s.getByLabelText("Blue, about $120"));
  fireEvent.press(s.getByText("None of these"));
  fireEvent.press(s.getByText("Skip"));
  expect(answerEstimate).toHaveBeenCalledTimes(1);
  expect(answerEstimate).toHaveBeenCalledWith("a", "one");
  await act(async () => finish());
  s.getByText("Lamp");
  fireEvent.press(s.getByText("Skip"));
  s.getByText("Desk");
  fireEvent.press(s.getByText("Skip"));
  s.getByText("All done");
});

it("keeps a failed dismissal available for retry and opens the right editor", async () => {
  (answerEstimate as jest.Mock).mockRejectedValueOnce(new Error("Offline")).mockResolvedValueOnce({});
  const s = render(<IdentifyItems />);
  fireEvent.press(await s.findByText("None of these"));
  await s.findByText(/Check your connection/);
  s.getByText("Headphones");
  fireEvent.press(s.getByText("None of these"));
  await s.findByText(/Add the brand and model/);
  expect(answerEstimate).toHaveBeenCalledWith("a", null);
  fireEvent.press(s.getByText("Edit item"));
  expect(mockPush).toHaveBeenCalledWith({ pathname: "/inventory/edit", params: { id: "a" } });
  fireEvent.press(s.getByText("Next"));
  s.getByText("Lamp");
});

it.each([404, 409])("moves past changed items (%i)", async status => {
  (answerEstimate as jest.Mock).mockRejectedValueOnce({ status });
  const s = render(<IdentifyItems />);
  fireEvent.press(await s.findByText("Black"));
  await s.findByText("Lamp");
});

it("shows the source and dismisses a wrong estimate", async () => {
  const onAnswer = jest.fn();
  const updated = { ...item, estimate_options: null };
  (answerEstimate as jest.Mock).mockResolvedValue(updated);
  const s = render(<WhichOneIsIt item={{ ...updated, estimate: {
    matched_title: "Blue", matched_image: "photo", value: "120", low: "110", high: "130",
    kind: "store", listing_count: 2, checked_at: "",
  } }} onAnswer={onAnswer} onStale={jest.fn()} />);
  s.getByText("Based on: Blue");
  fireEvent.press(s.getByText("Not this item?"));
  await act(async () => {});
  expect(answerEstimate).toHaveBeenCalledWith("a", null);
  expect(onAnswer).toHaveBeenCalledWith(updated, true);
});
it("asks once about identical items", async () => {
  (listItems as jest.Mock).mockReset().mockResolvedValue({ items: [item, { ...item, id: "b", name: " headphones" }, { ...item, id: "c", name: "Desk" }], pages: 1 });
  (answerEstimate as jest.Mock).mockResolvedValue({});
  const s = render(<IdentifyItems />);
  fireEvent.press(await s.findByLabelText("Blue, about $120"));
  await s.findByText("Desk");
  s.getByText("1 left");
});

it("can retry when the list does not load, and says so when nothing is left", async () => {
  (listItems as jest.Mock).mockReset().mockRejectedValueOnce(new Error("down")).mockResolvedValue({ items: [], pages: 0 });
  const s = render(<IdentifyItems />);
  fireEvent.press(await s.findByText(/Try again/));
  await s.findByText("All done");
  fireEvent.press(s.getByText("Back to dashboard"));
  expect(mockPush).toHaveBeenCalledWith("/dashboard");
});

it("has a real Yes button when there is one suggestion", async () => {
  const onAnswer = jest.fn();
  (answerEstimate as jest.Mock).mockResolvedValue({});
  const one = { ...item, estimate_options: item.estimate_options!.slice(0, 1) } as InventoryItem;
  const s = render(<WhichOneIsIt item={one} onAnswer={onAnswer} onStale={jest.fn()} />);
  await act(async () => { fireEvent.press(s.getByText("Yes, this is it")); });
  expect(answerEstimate).toHaveBeenCalledWith("a", "one");
  expect(onAnswer).toHaveBeenCalledWith({}, false);
  await act(async () => { fireEvent.press(s.getByText("No, something else")); });
  expect(answerEstimate).toHaveBeenLastCalledWith("a", null);
});

it("shows the seller's own photo to compare with", async () => {
  (listItems as jest.Mock).mockReset().mockResolvedValue({ items: [{ ...item, photo_front_url: "data:image/png;base64,AA==" }], pages: 1 });
  const s = render(<IdentifyItems />);
  expect((await s.findByLabelText("Your photo of Headphones")).props.source).toEqual({ uri: "data:image/png;base64,AA==" });
});
