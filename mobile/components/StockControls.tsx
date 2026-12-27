import { useCallback, useEffect, useRef, useState } from "react";
import { StyleSheet, Text, TextInput, View } from "react-native";
import { useFocusEffect } from "expo-router";
import { CameraView, useCameraPermissions } from "expo-camera";
import { Button, IconButton, triggerHaptic } from "./Button";
import { Icon } from "./ui";
import { ScannerOverlay } from "./ScannerOverlay";
import { SCANNER_BARCODE_TYPES } from "../utils/barcodeRules";
import { REPEAT_COOLDOWN_MS } from "../services/batchScan";
import { playSound } from "../services/sounds";
import { openCameraSettings } from "../utils/device";
import { COLORS, RADII, SPACING, TYPE } from "../theme/tokens";

export const stock = StyleSheet.create({
  page: { padding: SPACING.md, gap: SPACING.sm, paddingBottom: 100 },
  row: { flexDirection: "row", alignItems: "center", gap: SPACING.sm },
  title: { ...TYPE.subhead, fontWeight: "700", color: COLORS.text },
  text: { ...TYPE.body, color: COLORS.text },
  meta: { ...TYPE.footnote, color: COLORS.textMuted },
  place: { ...TYPE.subhead, color: COLORS.primary, backgroundColor: COLORS.primarySoft, borderRadius: RADII.md,
    paddingHorizontal: SPACING.sm, paddingVertical: 6, overflow: "hidden" },
  loose: { color: COLORS.textMuted, backgroundColor: COLORS.card },
  stat: { flex: 1, alignItems: "center", paddingVertical: SPACING.sm, borderRadius: RADII.md, borderWidth: 1, borderColor: COLORS.border },
  input: { minHeight: 44, paddingHorizontal: SPACING.sm, borderRadius: RADII.md,
    borderWidth: 1, borderColor: COLORS.border, color: COLORS.text, backgroundColor: COLORS.card, fontSize: 16 },
});
const reader = StyleSheet.create({
  big: { height: 380, borderRadius: RADII.lg, overflow: "hidden" },
  off: {
    alignItems: "center", justifyContent: "center", gap: SPACING.md, padding: SPACING.lg,
    backgroundColor: COLORS.cardAlt, borderWidth: 1, borderColor: COLORS.border,
  },
});
export const pendingNote = "Saved on this phone, will sync";

export function Quantity({ name, value, onChange, min = 0, max = Number.MAX_SAFE_INTEGER }: {
  name: string; value: number; onChange: (n: number) => void; min?: number; max?: number;
}) {
  const [draft, setDraft] = useState(String(value));
  function change(n: number) {
    const next = Math.max(min, Math.min(max, n));
    setDraft(String(next));
    onChange(next);
  }
  return (
    <View style={stock.row}>
      <IconButton icon="remove" label={`Decrease ${name}`} disabled={value <= min} onPress={() => change(value - 1)} />
      <TextInput style={[stock.input, { flex: 1, textAlign: "center" }]} accessibilityLabel={`Quantity for ${name}`}
        keyboardType="number-pad" selectTextOnFocus value={draft} onBlur={() => setDraft(String(value))}
        onChangeText={text => {
          if (!text) { setDraft(""); onChange(min); }
          else if (/^\d+$/.test(text)) change(Number(text));
        }} />
      <IconButton icon="add" label={`Increase ${name}`} disabled={value >= max} onPress={() => change(value + 1)} />
    </View>
  );
}

/** `auto`: asks for the camera right away. `big`: the camera is the screen's main thing. */
export function CodeReader({ hint, onCode, auto, big }: {
  hint: string; onCode: (code: string) => Promise<boolean>; auto?: boolean; big?: boolean;
}) {
  const [permission, request] = useCameraPermissions();
  const [active, setActive] = useState(false);
  const [code, setCode] = useState("");
  const last = useRef({ code: "", at: 0 });
  const busy = useRef(false);
  useFocusEffect(useCallback(() => {
    setActive(true);
    return () => setActive(false);
  }, []));
  const ask = !!auto && active && !!permission && !permission.granted && permission.canAskAgain;
  useEffect(() => { if (ask) void request(); }, [ask, request]);
  async function read(data: string, camera = false) {
    const value = data.trim();
    if (!value || busy.current) return;
    if (camera && last.current.code === value && Date.now() - last.current.at < REPEAT_COOLDOWN_MS) return;
    last.current = { code: value, at: Date.now() };
    busy.current = true;
    setCode("");
    try {
      if (await onCode(value)) {
        triggerHaptic("success");
        playSound("scan");
      } else triggerHaptic("warning");
    } catch {
      triggerHaptic("warning");
    } finally {
      busy.current = false;
    }
  }
  return (
    <>
      {!big && <Text style={stock.title}>{hint}</Text>}
      {active && permission?.granted ? (
        <View style={big ? reader.big : { height: 320 }}>
          <CameraView style={StyleSheet.absoluteFill} barcodeScannerSettings={{ barcodeTypes: [...SCANNER_BARCODE_TYPES] }}
            onBarcodeScanned={({ data }) => void read(data, true)} />
          <ScannerOverlay hint={hint} />
        </View>
      ) : big ? (
        <View style={[reader.big, reader.off]}>
          <Icon name="scan" size={64} color={COLORS.primaryBright} />
          <Text style={[stock.title, { textAlign: "center" }]}>{hint}</Text>
          <Button label="Turn on the camera" leadingIcon="camera" onPress={() => void (permission?.canAskAgain === false ? openCameraSettings() : request())} />
        </View>
      ) : <Button label="Turn on the camera" variant="secondary" onPress={() => void request()} />}
      <TextInput style={stock.input} accessibilityLabel="Barcode" placeholder="Or type the code here"
        placeholderTextColor={COLORS.textSoft} value={code} autoCorrect={false} autoCapitalize="none"
        onChangeText={setCode} submitBehavior="submit" onSubmitEditing={e => void read(e.nativeEvent.text ?? code)} />
    </>
  );
}
