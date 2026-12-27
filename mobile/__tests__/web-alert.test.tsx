import { act, fireEvent, render } from "@testing-library/react-native";
import { Alert, Platform } from "react-native";
import { installWebAlert, WebAlert } from "../components/WebAlert";

const original = Alert.alert;

beforeAll(() => {
  jest.replaceProperty(Platform, "OS", "web");
  installWebAlert();
});

afterAll(() => {
  Alert.alert = original;
  jest.restoreAllMocks();
});

it("keeps early alerts and shows queued and follow-up messages in order", () => {
  Alert.alert("Receipt", "Saved", []);
  Alert.alert("Next", undefined, [{ text: "Continue", onPress: () => Alert.alert("Done") }]);
  const ui = render(<WebAlert />);
  expect(ui.getByRole("alertdialog", { name: "Receipt. Saved" })).toBeTruthy();
  expect(ui.queryByText("Next")).toBeNull();
  fireEvent.press(ui.getByText("OK"));
  fireEvent.press(ui.getByText("Continue"));
  expect(ui.getByText("Done")).toBeTruthy();
  fireEvent.press(ui.getByText("OK"));
  expect(ui.queryByRole("alertdialog")).toBeNull();
});

it("puts cancel last and uses it for outside taps and Escape", () => {
  const cancel = jest.fn();
  const remove = jest.fn();
  const ui = render(<WebAlert />);
  for (const event of ["outside", "escape"]) {
    act(() => Alert.alert("Remove?", undefined, [
      { text: "Keep", style: "cancel", onPress: cancel },
      { text: "Delete", style: "destructive", onPress: remove },
    ]));
    expect(ui.getAllByRole("button").map(b => b.props.accessibilityLabel)).toEqual(["Delete", "Keep"]);
    if (event === "outside") fireEvent.press(ui.getByTestId("alert-outside"));
    else fireEvent(ui.getByTestId("alert-outside"), "requestClose");
  }
  expect(cancel).toHaveBeenCalledTimes(2);
  expect(remove).toHaveBeenCalledTimes(0);
});

it("requires a choice when there is no cancel", () => {
  const choose = jest.fn();
  const ui = render(<WebAlert />);
  act(() => Alert.alert("Pick", undefined, [{ text: "Tea" }, { text: "Jam", onPress: choose }]));
  fireEvent.press(ui.getByTestId("alert-outside"));
  fireEvent.press(ui.getByText("Jam"));
  expect(choose).toHaveBeenCalledTimes(1);
});
