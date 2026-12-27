/** Phone features that work differently, or not at all, in a browser. */
import { Alert, Linking, Platform, Share } from "react-native";
import * as Clipboard from "expo-clipboard";

export function openCameraSettings(): void {
  if (Platform.OS === "web") {
    Alert.alert("Turn on the camera", "Click the lock or camera picture next to the web address, allow the camera, then reload the page.");
    return;
  }
  void Linking.openSettings();
}

/** Computers often have no share menu, so there it copies instead. */
export async function shareText(message: string, title: string): Promise<void> {
  if (Platform.OS === "web" && !(navigator as { share?: unknown }).share) {
    try {
      await Clipboard.setStringAsync(message);
      Alert.alert("Copied", "Paste it into a message or email.");
    } catch {
      Alert.alert("Couldn't copy", "Your browser blocked it. Try again, or use your phone.");
    }
    return;
  }
  try {
    await Share.share({ message, title });
  } catch {
    // Closed without sharing.
  }
}
