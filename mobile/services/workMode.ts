import { useEffect, useSyncExternalStore } from "react";
import AsyncStorage from "@react-native-async-storage/async-storage";
import { features, type FeatureId } from "../config/features";
import { modes, type ModeId } from "../config/modes";
import { captureSession, subscribeSession } from "./session";

type Preferences = { mode?: ModeId; pins: Partial<Record<ModeId, FeatureId[]>> };
const empty: Preferences = { pins: {} };
const accounts = new Map<string, Preferences>();
const loading = new Set<string>();
const listeners = new Set<() => void>();
const key = (id: string) => "resqlo.mode.v1." + id;

function subscribe(cb: () => void) {
  listeners.add(cb);
  return () => listeners.delete(cb);
}

function publish(id: string, prefs: Preferences) {
  accounts.set(id, prefs);
  listeners.forEach(cb => cb());
}

async function load(id: string) {
  if (accounts.has(id) || loading.has(id)) return;
  loading.add(id);
  const prefs: Preferences = { pins: {} };
  try {
    const saved = JSON.parse(await AsyncStorage.getItem(key(id)) ?? "{}");
    prefs.mode = modes.find(m => m.id === saved?.mode)?.id;
    for (const mode of modes) {
      const pins = saved?.pins?.[mode.id];
      if (Array.isArray(pins) && pins.length <= 4 && new Set(pins).size === pins.length &&
          pins.every(pin => features.some(tool => tool.id === pin))) {
        prefs.pins[mode.id] = pins;
      }
    }
  } catch {
    // Missing or unreadable preferences use the initial defaults.
  }
  loading.delete(id);
  if (!accounts.has(id)) publish(id, prefs);
}

export function useWorkMode() {
  const { ownerId } = useSyncExternalStore(subscribeSession, captureSession);
  const saved = useSyncExternalStore(subscribe, () => ownerId ? accounts.get(ownerId) : empty);
  useEffect(() => {
    if (ownerId) void load(ownerId);
  }, [ownerId]);

  const mode = modes.find(m => m.id === saved?.mode) ?? modes[0];
  const pins = saved?.pins[mode.id] ?? [];
  function save(next: Preferences) {
    if (!ownerId || ownerId !== captureSession().ownerId) return;
    publish(ownerId, next);
    void AsyncStorage.setItem(key(ownerId), JSON.stringify(next)).catch(() => undefined);
  }
  function choose(id: ModeId) {
    save({ mode: id, pins: saved?.pins ?? {} });
  }
  function toggle(id: FeatureId) {
    const next = pins.includes(id) ? pins.filter(pin => pin !== id) : [id, ...pins].slice(0, 4);
    save({ mode: mode.id, pins: { ...saved?.pins, [mode.id]: next } });
  }
  const home = [...new Set([...pins, ...mode.home])].slice(0, 4);
  return { mode, pins, home, choose, toggle, ready: !!saved, chosen: !!saved?.mode };
}
