import { Alert, Linking, Platform, Share } from "react-native";
import * as Clipboard from "expo-clipboard";
import { openCameraSettings, shareText } from "../utils/device";

jest.mock("expo-clipboard", () => ({ setStringAsync: jest.fn(async () => true) }));
const os = Object.getOwnPropertyDescriptor(Platform, "OS")!;
const web = () => Object.defineProperty(Platform, "OS", { configurable: true, value: "web" });
let alert: jest.SpyInstance;
beforeEach(() => { alert = jest.spyOn(Alert, "alert").mockImplementation(() => undefined); });
afterEach(() => { Object.defineProperty(Platform, "OS", os); jest.restoreAllMocks(); });

it("opens the phone's settings, and says where to click in a browser", () => {
  const open = jest.spyOn(Linking, "openSettings").mockResolvedValue(undefined);
  openCameraSettings();
  expect(open).toHaveBeenCalledTimes(1);
  web();
  openCameraSettings();
  expect(open).toHaveBeenCalledTimes(1);
  expect(alert).toHaveBeenCalledWith("Turn on the camera", expect.stringContaining("next to the web address"));
});

it("shares on a phone and copies in a browser without a share menu", async () => {
  const share = jest.spyOn(Share, "share").mockRejectedValue(new Error("closed"));
  await shareText("hi", "Receipt");
  expect(share).toHaveBeenCalledWith({ message: "hi", title: "Receipt" });
  web();
  await shareText("hi", "Receipt");
  expect(Clipboard.setStringAsync).toHaveBeenCalledWith("hi");
  expect(alert).toHaveBeenLastCalledWith("Copied", expect.any(String));
  (Clipboard.setStringAsync as jest.Mock).mockRejectedValueOnce(new Error("blocked"));
  await shareText("hi", "Receipt");
  expect(alert).toHaveBeenLastCalledWith("Couldn't copy", expect.any(String));
});
