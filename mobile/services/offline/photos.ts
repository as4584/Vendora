/**
 * Photos waiting for signal. On a phone each one is a file, because the journal is
 * rewritten with every change and must stay small. The journal holds its name only:
 * iOS moves the app's folder with every update, so a full path would go stale.
 */
import { Platform } from "react-native";
import * as FileSystem from "expo-file-system/legacy";
import { tempId } from "./store";

const FOLDER = "pending-photos/";
const PREFIX = "data:image/jpeg;base64,";
const folder = (ownerId: string) => `${FOLDER}${encodeURIComponent(ownerId)}/`;
const isWaiting = (value: unknown): value is string => typeof value === "string" && value.startsWith(FOLDER);
const pathOf = (name: string) => `${FileSystem.documentDirectory}${name}`;

export async function keepPhoto(ownerId: string, photo?: string | null): Promise<string | null> {
  if (!photo) return null;
  if (Platform.OS === "web" || !photo.startsWith("data:")) return photo;
  await FileSystem.makeDirectoryAsync(pathOf(folder(ownerId)), { intermediates: true });
  const name = `${folder(ownerId)}${tempId("photo")}.jpg`;
  await FileSystem.writeAsStringAsync(pathOf(name), photo.slice(photo.indexOf(",") + 1), { encoding: "base64" });
  return name;
}

/** Something a screen can show. */
export function photoUri(value: string | null | undefined): string | null | undefined {
  return isWaiting(value) ? pathOf(value) : value;
}

/** The request body with every waiting photo read back in. One that is gone must not hold up the queue. */
export async function withPhotos(body: Record<string, string | null>): Promise<Record<string, string | null>> {
  const read = async (value: string | null) => {
    if (!isWaiting(value)) return value;
    return FileSystem.readAsStringAsync(pathOf(value), { encoding: "base64" }).then(data => PREFIX + data, () => null);
  };
  return Object.fromEntries(await Promise.all(Object.entries(body).map(async ([side, value]) => [side, await read(value)] as const)));
}

export async function dropPhotos(body: Record<string, unknown>): Promise<void> {
  for (const value of Object.values(body)) {
    if (isWaiting(value)) await FileSystem.deleteAsync(pathOf(value), { idempotent: true }).catch(() => undefined);
  }
}

export async function dropAllPhotos(ownerId: string): Promise<void> {
  if (Platform.OS !== "web") await FileSystem.deleteAsync(pathOf(folder(ownerId)), { idempotent: true }).catch(() => undefined);
}
