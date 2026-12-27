import { useRef, useState } from "react";
import {
  View,
  Text,
  StyleSheet,
  Alert,
  ScrollView,
  Platform,
  TextInput,
} from "react-native";
import * as DocumentPicker from "expo-document-picker";
import { useRouter } from "expo-router";
import { DIRECT_UPLOAD_LIMIT, readBase64Chunk } from "../../../utils/chunkedUpload";
import * as api from "../../../services/api";
import { ActionButton, Card, HeaderTitle, SectionLabel, Stepper } from "../../../components/ui";
import { GoogleSheetsPrompt } from "../../../components/GoogleSheets";
import { COLORS, SPACING } from "../../../theme/tokens";
import ImportReview from "../../../components/ImportReview";
import { errorMessage } from "../../../services/errors";
import { countNotes } from "../../../utils/importReview";

const NOTES_SHOWN = 5;

function progressLabel(
  upload: number | null,
  photos: { done: number; total: number } | null
): string {
  if (photos && photos.total > 0) return `Reading photos ${photos.done.toLocaleString()} of ${photos.total.toLocaleString()}...`;
  if (upload !== null && upload < 1) return `Uploading ${Math.round(upload * 100)}%...`;
  return "Preparing Preview...";
}

export default function InventoryImportScreen() {
  const [preview, setPreview] = useState<api.InventoryImportPreview | null>(null);
  const [uploadProgress, setUploadProgress] = useState<number | null>(null);
  const [rows, setRows] = useState<api.ImportPreviewRow[]>([]);
  const [allNotes, setAllNotes] = useState(false);
  const notes = countNotes(rows);
  const router = useRouter();
  // Alert.alert does nothing on web, so the result lives on screen instead.
  const [done, setDone] = useState<{ title: string; detail: string } | null>(null);
  const [photoProgress, setPhotoProgress] = useState<{ done: number; total: number } | null>(null);
  const [fileName, setFileName] = useState<string | null>(null);
  const [loading, setLoading] = useState<"file" | "link" | null>(null);
  const [committing, setCommitting] = useState(false);
  const [link, setLink] = useState("");
  const busy = loading !== null || committing;
  const scrollRef = useRef<ScrollView>(null);
  // Bring a freshly loaded review into view once it has laid out.
  const scrollToReview = useRef(false);

  const handlePickFile = async () => {
    const result = await DocumentPicker.getDocumentAsync({
      type: [
        "text/csv",
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
      ],
      multiple: false,
      copyToCacheDirectory: true,
    });
    if (result.canceled || !result.assets?.[0]) return;
    await handlePreview(result.assets[0]);
  };

  const handlePreview = async (asset?: DocumentPicker.DocumentPickerAsset) => {
    const url = link.trim();
    if (!asset && !url) {
      Alert.alert("Spreadsheet link required", "Paste a read-only Google Sheets, CSV, or XLSX link first.");
      return;
    }
    setPreview(null);
    setDone(null);
    setFileName(asset?.name ?? null);
    setLoading(asset ? "file" : "link");
    const onPhotos = (done: number, total: number) => setPhotoProgress({ done, total });
    try {
      let nextPreview: api.InventoryImportPreview;
      if (!asset) {
        nextPreview = await api.previewInventoryImportFromLink(url, onPhotos);
      } else if ((asset.size ?? 0) > DIRECT_UPLOAD_LIMIT || asset.name.toLowerCase().endsWith(".xlsx")) {
        nextPreview = await api.previewInventoryImportChunked(
          { uri: asset.uri, name: asset.name, size: asset.size ?? 0 },
          readBase64Chunk,
          setUploadProgress,
          onPhotos
        );
      } else {
        const formData = new FormData();
        if (Platform.OS === "web") {
          const blob = await fetch(asset.uri).then((response) => response.blob());
          formData.append("file", blob, asset.name);
        } else {
          formData.append("file", {
            uri: asset.uri,
            name: asset.name,
            type: asset.mimeType || "text/csv",
          } as any);
        }
        nextPreview = await api.previewInventoryImport(formData);
      }
      scrollToReview.current = true;
      setPreview(nextPreview);
      setRows(nextPreview.rows);
      setAllNotes(false);
    } catch (err) {
      Alert.alert("Import preview failed", errorMessage(err, "Could not read this spreadsheet."));
    } finally {
      setLoading(null);
      setUploadProgress(null);
      setPhotoProgress(null);
    }
  };

  const handleCommit = async () => {
    setCommitting(true);
    try {
      const result = await api.commitInventoryImport(preview!.job_id);
      const added = result.rows_created + result.rows_updated;
      setDone({
        title: added === 1 ? "1 item added" : `${added} items added`,
        detail: `${result.rows_created} new, ${result.rows_updated} updated${result.rows_skipped ? `, ${result.rows_skipped} left out. To add those, fix them in your sheet and import it again. Nothing gets doubled` : ""}.${added ? " We’re looking up prices now. They show up on Home in a few minutes." : ""}`,
      });
      scrollRef.current?.scrollTo?.({ y: 0, animated: true });
      setPreview(null);
      setFileName(null);
    } catch (err) {
      Alert.alert("Import failed", errorMessage(err, "Could not commit the import."));
    } finally {
      setCommitting(false);
    }
  };

  return (
    <ScrollView ref={scrollRef} style={styles.container} contentContainerStyle={styles.content}>
      <HeaderTitle
        title="Import Inventory"
        subtitle="Pick a spreadsheet or paste a Google Sheet link. Check the items, then add them all."
      />

      {done ? (
        <Card style={{ gap: SPACING.md, borderColor: COLORS.primary, borderWidth: 1 }}>
          <Text style={styles.doneTitle}>{done.title}</Text>
          <Text style={styles.helperText}>{done.detail}</Text>
          <ActionButton label="See my inventory" onPress={() => router.replace("/inventory")} />
          <ActionButton label="Add prices (optional)" tone="secondary" onPress={() => router.push("/inventory/add-costs?field=price")} />
        </Card>
      ) : null}

      <Card style={{ gap: SPACING.md }}>
        <SectionLabel>Flow</SectionLabel>
        <Stepper steps={["Upload", "Review", "Add"]} active={preview ? 1 : 0} />
        <Text style={styles.helperText}>
          Re-importing a Resqlo export updates the same items. Nothing is duplicated, and rows we can’t read are flagged so you can fix them.
        </Text>
        <ActionButton
          label={loading === "file" ? progressLabel(uploadProgress, photoProgress) : "Choose CSV or Excel File"}
          onPress={handlePickFile}
          disabled={busy}
        />
        {fileName ? <Text style={styles.fileName}>Selected: {fileName}</Text> : null}
      </Card>

      <Card style={{ gap: SPACING.md }}>
        <SectionLabel>Or paste a Google Sheet link</SectionLabel>
        <TextInput
          accessibilityLabel="Spreadsheet link"
          value={link}
          editable={!busy}
          onChangeText={(value) => {
            setLink(value);
            if (!fileName && value.trim() !== link.trim()) setPreview(null);
          }}
          autoCapitalize="none"
          autoCorrect={false}
          keyboardType="url"
          placeholder="https://docs.google.com/spreadsheets/d/..."
          placeholderTextColor={COLORS.textMuted}
          style={styles.input}
        />
        <ActionButton
          label={loading === "link" ? progressLabel(null, photoProgress) : "Check this sheet"}
          onPress={() => handlePreview()}
          disabled={busy}
        />
      </Card>

      <GoogleSheetsPrompt title="Keep a Google Sheet in sync instead" cta="Set up Google Sheets sync" />

      {preview ? (
        <View
          onLayout={(event) => {
            if (!scrollToReview.current) return;
            scrollToReview.current = false;
            scrollRef.current?.scrollTo({ y: Math.max(0, event.nativeEvent.layout.y - SPACING.md), animated: true });
          }}
        >
          {notes.length ? (
            <Card style={styles.notes}>
              <Text accessibilityRole="header" style={styles.notesTitle}>Check these counts</Text>
              {(allNotes ? notes : notes.slice(0, NOTES_SHOWN)).map((n) => (
                <View key={n.key}>
                  <Text style={styles.fileName}>{n.name}</Text>
                  <Text style={styles.noteText}>{n.note}</Text>
                </View>
              ))}
              {!allNotes && notes.length > NOTES_SHOWN ? (
                <ActionButton label={`Show all ${notes.length.toLocaleString()}`} tone="secondary" onPress={() => setAllNotes(true)} />
              ) : null}
            </Card>
          ) : null}
          <ImportReview
            key={preview.job_id}
            preview={preview}
            committing={committing}
            onCommit={handleCommit}
            // Called while the review updates itself, so wait until it's done.
            onRowsChange={(next) => { void Promise.resolve().then(() => setRows(next)); }}
          />
        </View>
      ) : null}
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  notes: { gap: SPACING.sm, marginBottom: SPACING.md, borderColor: COLORS.warning, borderWidth: 1 },
  notesTitle: { color: COLORS.text, fontSize: 18, fontWeight: "600" },
  noteText: { color: COLORS.text, fontSize: 14, lineHeight: 20 },
  doneTitle: { color: COLORS.text, fontSize: 20, fontWeight: "700" },
  container: { flex: 1, backgroundColor: COLORS.bg },
  content: { padding: SPACING.lg, paddingBottom: 48, gap: SPACING.md },
  helperText: { color: COLORS.textMuted, fontSize: 13, lineHeight: 20 },
  fileName: { color: COLORS.text, fontSize: 13, fontWeight: "600" },
  input: {
    minHeight: 48,
    borderWidth: 1,
    borderColor: COLORS.border,
    borderRadius: 8,
    paddingHorizontal: SPACING.md,
    color: COLORS.text,
    backgroundColor: COLORS.cardAlt,
  },
});
