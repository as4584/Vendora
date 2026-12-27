/** One photo of an item, plus whatever words can be read off it on the phone. */
import { Platform } from "react-native";
import * as ImagePicker from "expo-image-picker";
import { isLabelReaderAvailable, readLabel, type ScanFields } from "../services/smartScan";
import { errorMessage } from "../services/errors";

const DENIED = "Allow the camera in Settings to take a photo.";
export const photoError = (err: unknown) => errorMessage(err, "Could not take the photo. Try again.");

export async function takeItemPhoto(): Promise<{ photo: string; fields: ScanFields } | null> {
  const options: ImagePicker.ImagePickerOptions = { allowsEditing: Platform.OS !== "web", aspect: [1, 1], quality: 0.8, base64: true };
  let result: ImagePicker.ImagePickerResult;
  if (Platform.OS === "web") result = await ImagePicker.launchImageLibraryAsync(options);
  else {
    if (!(await ImagePicker.requestCameraPermissionsAsync()).granted) throw new Error(DENIED);
    result = await ImagePicker.launchCameraAsync(options);
  }
  const shot = result.canceled ? undefined : result.assets[0];
  if (!shot) return null;
  // Reading is a bonus: a photo with no words on it is still a photo.
  const fields = isLabelReaderAvailable() ? await readLabel(shot.uri).catch(() => ({})) : {};
  return { photo: shot.base64 ? `data:image/jpeg;base64,${shot.base64}` : shot.uri, fields };
}
