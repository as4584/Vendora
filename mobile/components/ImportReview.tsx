/**
 * Import review: every previewed spreadsheet row rendered as the inventory
 * card it will become. Rows can be edited (validated like the importer) or
 * removed (with undo); rows that need a fix are flagged and left out until
 * fixed. Edits and removals are saved on the import job server-side, so the
 * commit applies exactly what the seller sees.
 */
import { useMemo, useRef, useState } from "react";
import { Alert, Image, KeyboardAvoidingView, Modal, Platform, ScrollView, StyleSheet, Text, TextInput, View } from "react-native";
import * as api from "../services/api";
import { Button, IconButton } from "./Button";
import InventoryCard from "./InventoryCard";
import { Card, Pill } from "./ui";
import { COLORS, FONT_SCALE, RADII, SPACING } from "../theme/tokens";
import {
  commitLabel,
  draftFromRow,
  draftToPayload,
  EDIT_FIELDS,
  EditDraft,
  reviewCounts,
  reviewSummary,
  rowProblem,
  rowToItem,
  validateDraft,
} from "../utils/importReview";
import { errorMessage } from "../services/errors";

const BADGES: Record<string, { label: string; tone: "success" | "info" | "danger" }> = {
  create: { label: "New item", tone: "success" },
  update: { label: "Updates existing", tone: "info" },
  error: { label: "Needs your help", tone: "danger" },
};

export interface ImportReviewProps {
  preview: api.InventoryImportPreview;
  committing: boolean;
  onCommit: () => void;
  onRowsChange?: (rows: api.ImportPreviewRow[]) => void;
}

const PAGE = 25;

export default function ImportReview({ preview, committing, onCommit, onRowsChange }: ImportReviewProps) {
  const [rows, setRowsState] = useState<api.ImportPreviewRow[]>(preview.rows);
  const [editing, setEditing] = useState<api.ImportPreviewRow | null>(null);
  const [draft, setDraft] = useState<EditDraft>({});
  const [errors, setErrors] = useState<ReturnType<typeof validateDraft>>({});
  const [saving, setSaving] = useState(false);
  const [lastRemoved, setLastRemoved] = useState<api.ImportPreviewRow | null>(null);
  const [sending, setSending] = useState(0); // removals and undos still on their way
  const [unsure, setUnsure] = useState<{ row: api.ImportPreviewRow; retry?: () => void } | null>(null);
  const queue = useRef<Promise<void> | null>(null);

  const counts = useMemo(() => reviewCounts(rows), [rows]);
  // Rows to fix come first: nobody scrolls through 500 cards to find them.
  const [needFix] = useState(() => new Set(preview.rows.filter((r) => r.action === "error").map((r) => r.row_number)));
  const kept = rows.filter((r) => r.action !== "skip");
  const visible = [...kept.filter((r) => needFix.has(r.row_number)), ...kept.filter((r) => !needFix.has(r.row_number))];
  const [shown, setShown] = useState(PAGE);
  const [notice, setNotice] = useState(needFix.size > 0);

  const setRows = (updater: (prev: api.ImportPreviewRow[]) => api.ImportPreviewRow[]) => {
    setRowsState((prev) => {
      const next = updater(prev);
      onRowsChange?.(next);
      return next;
    });
  };
  const replaceRow = (next: api.ImportPreviewRow) =>
    setRows((prev) => prev.map((r) => (r.row_number === next.row_number ? next : r)));

  const openEdit = (row: api.ImportPreviewRow) => {
    setEditing(row);
    setDraft(draftFromRow(row));
    setErrors({});
  };

  const saveEdit = async () => {
    if (!editing) return;
    const found = validateDraft(draft);
    setErrors(found);
    if (Object.keys(found).length) return;
    if (!editing.id) return;
    setSaving(true);
    try {
      const updated = await api.updateInventoryImportRow(preview.job_id, editing.id, { data: draftToPayload(draft) });
      replaceRow(updated);
      if (updated.action === "error") {
        setErrors({ name: updated.error_message || "This row still can't be imported." });
      } else {
        setEditing(null);
      }
    } catch (err) {
      Alert.alert("Couldn't save the row", errorMessage(err, "Try again."));
    } finally {
      setSaving(false);
    }
  };

  // One at a time, and nothing is added until each answer is in.
  const enqueue = (work: () => Promise<void>) => {
    setSending((n) => n + 1);
    const mine: Promise<void> = (queue.current ? queue.current.then(work) : work()).finally(() => {
      if (queue.current === mine) queue.current = null;
      setSending((n) => n - 1);
    });
    queue.current = mine;
  };

  /** The answer got lost, so the change may or may not be saved: ask before showing counts. */
  const check = async (row: api.ImportPreviewRow, skip: boolean, reason: string) => {
    setUnsure({ row });
    try {
      const saved = (await api.getInventoryImportPreview(preview.job_id)).rows;
      setRows(() => saved);
      setUnsure(null);
      const removed = saved.find((r) => r.id === row.id)?.action === "skip";
      setLastRemoved(removed ? row : null);
      if (removed !== skip) Alert.alert(skip ? "Couldn't remove the row" : "Couldn't restore the row", reason);
    } catch {
      setUnsure({ row, retry: () => enqueue(() => check(row, skip, reason)) });
    }
  };

  const setSkipped = (row: api.ImportPreviewRow, skip: boolean) => {
    replaceRow(skip ? { ...row, action: "skip" } : row);
    setLastRemoved(skip ? row : null);
    enqueue(async () => {
      try {
        replaceRow(await api.updateInventoryImportRow(preview.job_id, row.id!, { skip }));
      } catch (err) {
        await check(row, skip, errorMessage(err, "Try again."));
      }
    });
  };

  const addButton = (testID: string) => unsure ? null : (
    <Button
      label={committing ? "Adding..." : commitLabel(counts)}
      onPress={onCommit}
      loading={committing}
      disabled={committing || sending > 0 || counts.importable === 0}
      fullWidth
      size="lg"
      haptic="success"
      testID={testID}
    />
  );

  return (
    <View style={styles.wrap} testID="import-review">
      <View style={styles.head}>
        <Text accessibilityRole="header" style={styles.title}>Review import</Text>
        {unsure ? null : <Text style={styles.summary} testID="import-review-summary">{reviewSummary(counts)}</Text>}
        <Text style={styles.helper}>
          {preview.filename || "Spreadsheet"} · Tap an item to edit it before it goes into your inventory.
        </Text>
      </View>
      {visible.length > 3 ? addButton("import-commit-top") : null}

      {unsure ? (
        <Card style={styles.undoBar}>
          <Text style={styles.undoText}>
            {`Your connection dropped, so we're ${unsure.retry ? "not sure your change to" : "checking your change to"} ${rowToItem(unsure.row).name}${unsure.retry ? " was saved" : ""}.`}
          </Text>
          {unsure.retry ? <Button label="Check again" onPress={unsure.retry} variant="secondary" size="sm" disabled={sending > 0} /> : null}
        </Card>
      ) : lastRemoved ? (
        <Card style={styles.undoBar}>
          <Text style={styles.undoText} numberOfLines={2}>Removed {rowToItem(lastRemoved).name}</Text>
          <Button label="Undo" onPress={() => setSkipped(lastRemoved, false)} variant="secondary" size="sm" />
        </Card>
      ) : null}

      {visible.slice(0, shown).map((row) => {
        const badge = BADGES[row.action || ""] || null;
        const item = rowToItem(row);
        const isError = row.action === "error";
        return (
          <InventoryCard
            key={row.row_number}
            item={item}
            onPress={() => openEdit(row)}
            accessibilityLabel={`Review ${item.name}`}
            flagged={isError}
            testID={`import-row-${row.row_number}`}
            badge={badge ? <Pill label={badge.label} tone={badge.tone} /> : null}
            footer={
              <>
                {isError ? (
                  <Text style={styles.errorText}>{rowProblem(row)}</Text>
                ) : null}
                <View style={styles.rowActions}>
                  <Button label={isError ? "Fix" : "Edit"} leadingIcon="create-outline" onPress={() => openEdit(row)} variant="secondary" size="sm" accessibilityLabel={`${isError ? "Fix" : "Edit"} ${item.name}`} />
                  <Button label="Remove" leadingIcon="trash-outline" onPress={() => setSkipped(row, true)} variant="ghost" size="sm" accessibilityLabel={`Remove ${item.name}`} />
                </View>
              </>
            }
          />
        );
      })}

      {visible.length === 0 ? (
        <Card><Text style={styles.helper}>Every row was removed. Undo a removal or choose another file.</Text></Card>
      ) : null}

      {visible.length > shown ? (
        <Button label={`Show more (${(visible.length - shown).toLocaleString()} left)`} onPress={() => setShown((n) => n + PAGE)} variant="secondary" fullWidth />
      ) : null}
      {addButton("import-commit")}
      {counts.needsFix ? (
        <Text style={styles.helper}>Items that need your help are left out until you fix them.</Text>
      ) : null}

      <Modal visible={notice} transparent animationType="fade" onRequestClose={() => setNotice(false)}>
        <View style={styles.noticeBackdrop}>
          <View style={styles.notice} testID="import-notice">
            <View style={styles.noticeHead}>
              <Text accessibilityRole="header" style={[styles.sheetTitle, styles.flex]}>{counts.needsFix === 1 ? "1 item needs your help" : `${counts.needsFix} items need your help`}</Text>
              <IconButton icon="close" label="Close" variant="ghost" onPress={() => setNotice(false)} />
            </View>
            <Text style={styles.why}>
              We couldn&apos;t read {counts.needsFix === 1 ? "it" : "them"} from your sheet. We put {counts.needsFix === 1 ? "it" : "them"} at the top and show you exactly where to look.
              {counts.importable ? ` The other ${counts.importable.toLocaleString()} ${counts.importable === 1 ? "is" : "are"} ready to add.` : ""}
            </Text>
            <Button label={counts.needsFix === 1 ? "Show me" : `Show me the ${counts.needsFix}`} onPress={() => setNotice(false)} fullWidth />
          </View>
        </View>
      </Modal>

      <Modal visible={!!editing} transparent animationType="slide" onRequestClose={() => setEditing(null)}>
        <KeyboardAvoidingView behavior={Platform.OS === "ios" ? "padding" : undefined} style={styles.backdrop}>
          <View style={styles.sheet}>
            <View style={styles.sheetHead}>
              <Text accessibilityRole="header" maxFontSizeMultiplier={FONT_SCALE.chrome} style={styles.sheetTitle}>
                {editing?.action === "error" ? "Fix this item" : "Edit item"}
              </Text>
            </View>
            <ScrollView contentContainerStyle={styles.sheetBody} keyboardShouldPersistTaps="handled">
              {editing?.action === "error" ? <Text style={styles.why}>{rowProblem(editing)}</Text> : null}
              {editing?.action === "error" && editing.mapped_data?.photo_front_url ? (
                <Image source={{ uri: String(editing.mapped_data.photo_front_url) }} accessibilityLabel="Photo from your sheet" resizeMode="contain" style={styles.photo} />
              ) : null}
              {EDIT_FIELDS.map((f) => (
                <View key={f.key} style={styles.field}>
                  <Text style={styles.fieldLabel}>{f.label}</Text>
                  <TextInput
                    accessibilityLabel={f.label}
                    value={draft[f.key] ?? ""}
                    onChangeText={(text) => setDraft((d) => ({ ...d, [f.key]: text }))}
                    keyboardType={f.numeric === "int" ? "number-pad" : f.numeric === "money" ? "decimal-pad" : "default"}
                    multiline={f.multiline}
                    autoCapitalize={f.key === "sku" || f.key === "upc" ? "characters" : "sentences"}
                    placeholderTextColor={COLORS.textSoft}
                    style={[styles.input, f.multiline && styles.inputMultiline, errors[f.key] ? styles.inputError : null]}
                  />
                  {errors[f.key] ? <Text style={styles.errorText}>{errors[f.key]}</Text> : null}
                </View>
              ))}
            </ScrollView>
            <View style={styles.sheetActions}>
              <Button label="Cancel" onPress={() => setEditing(null)} variant="ghost" style={styles.flex} />
              <Button label="Save" onPress={saveEdit} loading={saving} disabled={saving} style={styles.flex} />
            </View>
          </View>
        </KeyboardAvoidingView>
      </Modal>
    </View>
  );
}

const styles = StyleSheet.create({
  wrap: { gap: SPACING.sm },
  head: { gap: SPACING.xxs, marginTop: SPACING.xs },
  title: { color: COLORS.text, fontSize: 20, fontWeight: "600" },
  summary: { color: COLORS.text, fontSize: 15, fontWeight: "600" },
  helper: { color: COLORS.textMuted, fontSize: 13, lineHeight: 19 },
  errorText: { color: COLORS.danger, fontSize: 13, lineHeight: 18 },
  rowActions: { flexDirection: "row", flexWrap: "wrap", gap: SPACING.xs, justifyContent: "flex-end" },
  undoBar: { flexDirection: "row", alignItems: "center", gap: SPACING.sm, padding: SPACING.sm },
  undoText: { flex: 1, color: COLORS.text, fontSize: 14 },
  backdrop: { flex: 1, backgroundColor: COLORS.overlay, justifyContent: "flex-end" },
  sheet: {
    backgroundColor: COLORS.canvas,
    borderTopLeftRadius: RADII.xl,
    borderTopRightRadius: RADII.xl,
    borderWidth: 1,
    borderColor: COLORS.border,
    maxHeight: "90%",
    width: "100%",
    maxWidth: 640,
    alignSelf: "center",
  },
  noticeBackdrop: { flex: 1, backgroundColor: COLORS.overlay, justifyContent: "center", padding: SPACING.lg },
  notice: { backgroundColor: COLORS.canvas, borderRadius: RADII.xl, padding: SPACING.lg, gap: SPACING.md, width: "100%", maxWidth: 440, alignSelf: "center" },
  noticeHead: { flexDirection: "row", alignItems: "center", gap: SPACING.sm },
  why: { color: COLORS.text, fontSize: 15, lineHeight: 21 },
  photo: { height: 160, borderRadius: RADII.sm },
  sheetHead: { padding: SPACING.lg, paddingBottom: SPACING.xs },
  sheetTitle: { color: COLORS.text, fontSize: 18, fontWeight: "600" },
  sheetBody: { paddingHorizontal: SPACING.lg, paddingBottom: SPACING.md, gap: SPACING.sm },
  field: { gap: SPACING.xxs },
  fieldLabel: { color: COLORS.textMuted, fontSize: 13, fontWeight: "600" },
  input: {
    minHeight: 44,
    borderWidth: 1,
    borderColor: COLORS.border,
    borderRadius: RADII.sm,
    paddingHorizontal: SPACING.sm,
    color: COLORS.text,
    backgroundColor: COLORS.cardAlt,
    fontSize: 15,
  },
  inputMultiline: { minHeight: 80, paddingTop: SPACING.xs, textAlignVertical: "top" },
  inputError: { borderColor: COLORS.danger },
  sheetActions: { flexDirection: "row", gap: SPACING.sm, padding: SPACING.lg, paddingTop: SPACING.sm },
  flex: { flex: 1 },
});
