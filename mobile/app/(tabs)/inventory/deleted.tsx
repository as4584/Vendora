/** Items deleted in the last 30 days, one tap from being back. */
import { useCallback, useRef, useState } from "react";
import { ActivityIndicator, FlatList, StyleSheet, Text, View } from "react-native";
import { useFocusEffect } from "expo-router";
import { Button, triggerHaptic } from "../../../components/Button";
import { ItemThumb } from "../../../components/ItemThumb";
import { stock } from "../../../components/StockControls";
import type { InventoryItem } from "../../../services/api";
import { errorMessage } from "../../../services/errors";
import { listDeleted, restoreItem } from "../../../services/variants";
import { COLORS, SPACING } from "../../../theme/tokens";
import { formatCurrency, resolveQty } from "../../../utils/inventory";

export default function DeletedScreen() {
  const [items, setItems] = useState<InventoryItem[] | null>(null);
  const [busy, setBusy] = useState("");
  const [note, setNote] = useState("");
  const visit = useRef(0);

  const load = useCallback(async () => {
    const mine = ++visit.current;
    setNote("");
    try {
      const next = await listDeleted();
      if (mine === visit.current) setItems(next);
    } catch (err) {
      if (mine === visit.current) { setItems([]); setNote(errorMessage(err, "Could not load. Try again.")); }
    }
  }, []);
  useFocusEffect(useCallback(() => {
    void load();
    return () => { visit.current++; };
  }, [load]));

  async function restore(item: InventoryItem) {
    setBusy(item.id);
    setNote("");
    try {
      await restoreItem(item.id);
      void triggerHaptic("success");
      setItems(old => old!.filter(i => i.id !== item.id));
      setNote(`${item.name} is back in your inventory.`);
    } catch (err) {
      setNote(errorMessage(err, "Could not bring it back. Try again."));
    } finally {
      setBusy("");
    }
  }
  return (
    <View style={{ flex: 1 }}>
      {!!note && <Text accessibilityLiveRegion="polite" style={[stock.title, styles.note]}>{note}</Text>}
      <FlatList
        data={items ?? []}
        keyExtractor={i => i.id}
        contentContainerStyle={styles.page}
        ListHeaderComponent={<Text style={stock.meta}>Kept for 30 days after you delete them.</Text>}
        ListEmptyComponent={items ? <Text style={[stock.text, styles.empty]}>Nothing deleted.</Text>
          : <ActivityIndicator color={COLORS.primary} style={styles.empty} />}
        renderItem={({ item }) => (
          <View style={styles.row}>
            <ItemThumb item={item} size={64} />
            <View style={{ flex: 1, gap: 2 }}>
              <Text style={stock.title} numberOfLines={2}>{item.name}</Text>
              <Text style={stock.meta}>{[item.expected_sell_price && formatCurrency(item.expected_sell_price), `${resolveQty(item)} in stock`].filter(Boolean).join(" · ")}</Text>
            </View>
            <Button label="Bring back" size="sm" leadingIcon="arrow-undo" accessibilityLabel={`Bring back ${item.name}`}
              loading={busy === item.id} disabled={!!busy} onPress={() => void restore(item)} />
          </View>
        )}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  page: { padding: SPACING.md, paddingBottom: SPACING.xl },
  note: { paddingHorizontal: SPACING.md, paddingTop: SPACING.md },
  empty: { textAlign: "center", marginTop: SPACING.xl },
  row: {
    flexDirection: "row", alignItems: "center", gap: SPACING.sm, minHeight: 84,
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: COLORS.border,
  },
});
