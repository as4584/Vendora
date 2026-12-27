/** Use a barcode the seller already has, by pointing the camera at it or typing it. */
import { useState } from "react";
import { KeyboardAvoidingView, Modal, Platform, ScrollView, StyleSheet, Text, TextInput, View } from "react-native";
import { CameraView, useCameraPermissions } from "expo-camera";
import { Button } from "./Button";
import { ScannerOverlay } from "./ScannerOverlay";
import { stock } from "./StockControls";
import { SCANNER_BARCODE_TYPES } from "../utils/barcodeRules";
import { errorMessage } from "../services/errors";
import { COLORS, RADII, SPACING, TYPE } from "../theme/tokens";

export function OwnCodeSheet({ title, onSave, onClose }: {
  title: string; onSave: (code: string) => Promise<void> | void; onClose: () => void;
}) {
  const [permission, request] = useCameraPermissions();
  const [camera, setCamera] = useState(false);
  const [code, setCode] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const value = code.trim();

  async function scan() {
    setError("");
    if (permission?.granted || (await request()).granted) setCamera(true);
    else setError("Allow the camera in Settings, or type the code.");
  }
  async function save() {
    setSaving(true);
    setError("");
    try {
      await onSave(value);
      onClose();
    } catch (err) {
      setError(errorMessage(err, "Could not save this code. Try again."));
      setSaving(false);
    }
  }
  return (
    <Modal visible transparent animationType="slide" onRequestClose={onClose}>
      <KeyboardAvoidingView behavior={Platform.OS === "ios" ? "padding" : undefined} style={styles.back}>
        <ScrollView style={styles.sheet} contentContainerStyle={styles.content} keyboardShouldPersistTaps="handled">
          <Text accessibilityRole="header" style={styles.title}>{title}</Text>
          <Text style={stock.meta}>Already has a barcode on it? Scan it and Resqlo will use that one.</Text>
          {camera ? (
            <View style={styles.camera}>
              <CameraView style={StyleSheet.absoluteFill} barcodeScannerSettings={{ barcodeTypes: [...SCANNER_BARCODE_TYPES] }}
                onBarcodeScanned={({ data }) => { setCode(data); setCamera(false); }} />
              <ScannerOverlay hint="Point at the barcode" />
            </View>
          ) : (
            <Button label="Scan its barcode" leadingIcon="barcode-outline" size="lg" variant={value ? "secondary" : "primary"}
              onPress={() => void scan()} />
          )}
          <TextInput style={stock.input} accessibilityLabel="Your code" placeholder="Or type a code"
            placeholderTextColor={COLORS.textSoft} autoCapitalize="characters" autoCorrect={false} value={code} onChangeText={setCode} />
          {!!error && <Text accessibilityLiveRegion="polite" style={styles.error}>{error}</Text>}
          {!!value && <Button label="Use this code" size="lg" loading={saving} onPress={() => void save()} />}
          <Button label="Cancel" variant="ghost" onPress={onClose} />
        </ScrollView>
      </KeyboardAvoidingView>
    </Modal>
  );
}

const styles = StyleSheet.create({
  back: { flex: 1, justifyContent: "flex-end", backgroundColor: COLORS.overlay },
  sheet: { flexGrow: 0, maxHeight: "92%", backgroundColor: COLORS.canvas, borderTopLeftRadius: 20, borderTopRightRadius: 20 },
  content: { padding: SPACING.lg, gap: SPACING.sm, paddingBottom: SPACING.xl },
  title: { ...TYPE.title, color: COLORS.text },
  camera: { height: 260, borderRadius: RADII.md, overflow: "hidden" },
  error: { ...TYPE.footnote, color: COLORS.danger },
});
