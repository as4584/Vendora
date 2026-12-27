/** New stock came in: tap + on each size, then save, with or without labels. */
import { useCallback, useRef, useState } from "react";
import { ActivityIndicator, ScrollView, StyleSheet, Text, TextInput, View } from "react-native";
import { useFocusEffect, useLocalSearchParams, useRouter } from "expo-router";
import * as api from "../../../services/api";
import { Button, triggerHaptic } from "../../../components/Button";
import { ItemThumb } from "../../../components/ItemThumb";
import { OwnCodeSheet } from "../../../components/OwnCodeSheet";
import { SizeRow } from "../../../components/SizeRow";
import { Icon } from "../../../components/ui";
import { stock } from "../../../components/StockControls";
import { useAttempt } from "../../../components/useAttempt";
import { errorMessage } from "../../../services/errors";
import { refreshScanIndex } from "../../../services/scanInventory";
import { getVariants, restockItem, undoRestock, type ItemVariants, type RestockResult } from "../../../services/variants";
import { COLORS, SPACING, TYPE } from "../../../theme/tokens";
import { count } from "../../../utils/count";
import { formatCurrency } from "../../../utils/inventory";

type Row = { size: string | null; now: number; add: number; fresh: boolean; code?: string };
type Received = [size: string | null, units: number][];
const keyOf = (size: string | null) => (size ?? "").trim().toLowerCase();

export default function RestockScreen() {
  const { id, size } = useLocalSearchParams<{ id: string; size?: string }>();
  const router = useRouter();
  const [item, setItem] = useState<ItemVariants | null>(null);
  const [photo, setPhoto] = useState<api.InventoryItem | null>(null);
  const [rows, setRows] = useState<Row[]>([]);
  const [draft, setDraft] = useState("");
  const [oldSize, setOldSize] = useState("");
  const [coding, setCoding] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState<"print" | "save" | "undo" | null>(null);
  const [done, setDone] = useState<{ result: RestockResult; received: Received } | null>(null);
  const attempt = useAttempt();
  const visit = useRef(0);

  const load = useCallback(async () => {
    const mine = ++visit.current;
    setError("");
    api.getItem(id).then(found => { if (mine === visit.current) setPhoto(found); }).catch(() => undefined);
    try {
      const next = await getVariants(id);
      if (mine !== visit.current) return;
      setItem(next);
      setRows(next.variants.map(v => ({
        size: v.size, now: v.quantity, fresh: false,
        // Came here from a scan: that size is the one in hand.
        add: size && keyOf(size) === keyOf(v.size) ? 1 : 0,
      })));
    } catch (err) {
      if (mine === visit.current) setError(errorMessage(err, "Connect to the internet to add stock."));
    }
  }, [id, size]);
  useFocusEffect(useCallback(() => {
    void load();
    return () => {
      visit.current++;
      setItem(null);
      setPhoto(null);
      setDraft("");
      setOldSize("");
      setCoding(null);
      setDone(null);
      setSaving(null);
    };
  }, [load]));

  if (!item) {
    return (
      <View style={styles.center}>
        {error ? (
          <>
            <Text style={[stock.text, { textAlign: "center" }]}>{error}</Text>
            <Button label="Try again" onPress={() => void load()} />
          </>
        ) : <ActivityIndicator color={COLORS.primary} accessibilityLabel="Loading item" />}
      </View>
    );
  }

  const adding = rows.reduce((n, r) => n + r.add, 0);
  const fresh = new Set(rows.filter(r => r.fresh && r.add > 0).map(r => keyOf(r.size)));
  // One item with no size becomes several sizes: the units already here need a name.
  const unnamed = fresh.size > 0 && !item.sized && !item.size && (item.quantity > 0 || rows[0].add > 0);
  const patch = (key: string, next: Partial<Row>) => {
    setError("");
    setRows(old => old.map(r => keyOf(r.size) === key ? { ...r, ...next } : r));
  };

  function addSize() {
    const name = draft.trim().replace(/\s+/g, " ");
    if (!name) return;
    if (rows.some(r => keyOf(r.size ?? item!.size) === keyOf(name))) {
      setError(`Size ${name} is already in the list above.`);
      return;
    }
    setError("");
    setDraft("");
    setRows(old => [...old, { size: name, now: 0, add: 1, fresh: true }]);
  }

  async function save(print: boolean) {
    const named = oldSize.trim();
    if (unnamed && !named) {
      setError("Type the size of the ones you already had.");
      return;
    }
    if (unnamed && fresh.has(keyOf(named))) {
      setError(`${named} is the new size. Type the size of the ones you already had.`);
      return;
    }
    const lines = rows.filter(r => r.add > 0).map(r => ({
      size: r.size ?? (fresh.size ? item!.size || named || null : null), quantity: r.add, ...(r.code ? { identifier: r.code } : {}),
    }));
    const body = { lines, ...(unnamed ? { current_size: named } : {}) };
    const mine = visit.current;
    setSaving(print ? "print" : "save");
    setError("");
    try {
      const result = await restockItem(id, { ...body, client_request_id: attempt({ id, ...body }) });
      attempt({});
      void refreshScanIndex().catch(() => undefined);
      if (mine !== visit.current) return;
      void triggerHaptic("success");
      const received = lines.map((l): Received[number] => [l.size, l.quantity]);
      if (print) openLabels(received);
      else setDone({ result, received });
    } catch (err) {
      if (mine === visit.current) setError(errorMessage(err, "Could not save. Try again."));
    } finally {
      if (mine === visit.current) setSaving(null);
    }
  }
  async function undo(restock: string) {
    const mine = visit.current;
    setSaving("undo");
    setError("");
    try {
      await undoRestock(id, restock, true);
      void refreshScanIndex().catch(() => undefined);
      if (mine !== visit.current) return;
      void triggerHaptic("success");
      setDone(null);
      await load();
    } catch (err) {
      if (mine === visit.current) setError(errorMessage(err, "Could not undo. Try again."));
    } finally {
      if (mine <= visit.current) setSaving(null);
    }
  }
  function openLabels(received: Received) {
    router.push({ pathname: "/inventory/label", params: { id, lines: JSON.stringify(received) } });
  }

  if (done) {
    return (
      <View style={styles.center}>
        <Icon name="checkmark-circle" size={88} color={COLORS.success} />
        <Text accessibilityRole="header" style={styles.big}>{done.result.added} added</Text>
        <Text style={[stock.text, { textAlign: "center" }]}>{done.result.name}{"\n"}{done.result.quantity} in stock now</Text>
        {!!error && <Text accessibilityLiveRegion="polite" style={styles.error}>{error}</Text>}
        <View style={{ alignSelf: "stretch", gap: SPACING.sm }}>
          <Button label={`Print ${count(done.result.added, "label")}`} leadingIcon="print-outline" variant="secondary" size="lg" fullWidth
            onPress={() => openLabels(done.received)} />
          <Button label={`Undo, take the ${done.result.added} back out`} variant="ghost" leadingIcon="arrow-undo" size="lg" fullWidth
            loading={saving === "undo"} disabled={!!saving} onPress={() => void undo(done.result.restock_id)} />
          <Button label="Done" size="lg" fullWidth onPress={() => router.push({ pathname: "/inventory/[id]", params: { id } })} />
        </View>
      </View>
    );
  }

  return (
    <View style={{ flex: 1 }}>
      <ScrollView contentContainerStyle={styles.page} keyboardShouldPersistTaps="handled">
        <View style={stock.row}>
          {photo && <ItemThumb item={photo} size={84} />}
          <View style={{ flex: 1, gap: 2 }}>
            <Text style={styles.name} numberOfLines={3}>{item.name}</Text>
            <Text style={stock.meta}>
              {[item.color, item.price && formatCurrency(item.price), `${item.quantity} in stock`].filter(Boolean).join(" · ")}
            </Text>
          </View>
        </View>
        <Text accessibilityRole="header" style={styles.heading}>How many came in?</Text>
        {rows.map(r => {
          const key = keyOf(r.size);
          return (
            <SizeRow key={key} size={r.size ?? item.size ?? "Item"} count={r.add} onCount={add => patch(key, { add })}
              countLabel={r.size ? `of ${r.size}` : "of this item"}
              note={r.fresh ? "New size" : r.add ? `${r.now} now, then ${r.now + r.add}` : `${r.now} now`}>
              {r.fresh && (
                <Text accessibilityRole="button" style={styles.link} onPress={() => setCoding(r.size)}>{r.code || "Has a barcode?"}</Text>
              )}
            </SizeRow>
          );
        })}
        {unnamed && (
          <View style={{ gap: 6 }}>
            <Text style={stock.text}>{item.quantity ? `What size are the ${item.quantity} you already had?` : "What size is the first one in the list?"}</Text>
            <TextInput style={stock.input} accessibilityLabel="Size you already had" placeholder="Like 9 or M" placeholderTextColor={COLORS.textSoft}
              maxLength={50} value={oldSize} onChangeText={text => { setError(""); setOldSize(text); }} />
          </View>
        )}
        <View style={stock.row}>
          <TextInput style={[stock.input, { flex: 1, minWidth: 0 }]} accessibilityLabel="New size" placeholder="New size, like 10.5 or XL"
            placeholderTextColor={COLORS.textSoft} maxLength={50} value={draft} onChangeText={setDraft} onSubmitEditing={addSize} returnKeyType="done" />
          <Button label="Add size" variant="secondary" disabled={!draft.trim()} onPress={addSize} />
        </View>
        <Button label="It came in another color" variant="ghost" leadingIcon="color-palette-outline"
          onPress={() => router.push({ pathname: "/inventory/add", params: { like: id } })} />
      </ScrollView>
      <View style={styles.footer}>
        {!!error && <Text accessibilityLiveRegion="polite" style={styles.error}>{error}</Text>}
        <View style={styles.sum}>
          <Text style={stock.title}>{adding ? `Adding ${adding}` : "Tap + on what came in"}</Text>
          {adding > 0 && <Text style={stock.title}>{item.quantity + adding} in stock after</Text>}
        </View>
        <Button testID="save-print" label={adding ? `Save & Print ${count(adding, "label")}` : "Save & Print"} leadingIcon="print-outline"
          size="lg" fullWidth disabled={!adding || !!saving} loading={saving === "print"} onPress={() => void save(true)} />
        <Button testID="save-only" label="Save Without Printing" variant="secondary" size="lg" fullWidth
          disabled={!adding || !!saving} loading={saving === "save"} onPress={() => void save(false)} />
      </View>
      {coding !== null && (
        <OwnCodeSheet title={`Barcode for size ${coding}`} onClose={() => setCoding(null)} onSave={code => patch(keyOf(coding), { code })} />
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  center: { flex: 1, alignItems: "center", justifyContent: "center", gap: SPACING.md, padding: SPACING.lg },
  page: { padding: SPACING.md, gap: SPACING.sm, paddingBottom: SPACING.xl },
  name: { ...TYPE.title, color: COLORS.text },
  big: { ...TYPE.title, fontSize: 28, lineHeight: 34, color: COLORS.text },
  heading: { ...TYPE.title, color: COLORS.text, marginTop: SPACING.sm },
  link: { ...TYPE.footnote, fontWeight: "700", color: COLORS.primaryBright, paddingVertical: 6 },
  error: { ...TYPE.footnote, color: COLORS.danger },
  sum: { flexDirection: "row", justifyContent: "space-between", flexWrap: "wrap", gap: SPACING.xs },
  footer: {
    padding: SPACING.md, gap: SPACING.sm, borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: COLORS.border,
    backgroundColor: COLORS.bgElevated,
  },
});
