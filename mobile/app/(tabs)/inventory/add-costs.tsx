/**
 * Add prices — list every in-stock item with no selling price (or no cost) so
 * the seller can type them in one pass. Prices are optional: blank rows are
 * skipped, and "use for all" copies one amount to every blank row.
 * Opens on costs unless the link says ?field=price.
 */
import { useCallback, useRef, useState } from "react";
import { ActivityIndicator, Alert, FlatList, Pressable, StyleSheet, Text, TextInput, View } from "react-native";
import { useFocusEffect, useLocalSearchParams, useRouter } from "expo-router";
import * as api from "../../../services/api";
import { ItemThumb } from "../../../components/ItemThumb";
import { ActionButton, Card } from "../../../components/ui";
import { errorMessage } from "../../../services/errors";
import { estimateRange } from "../../../utils/inventory";
import { parseMoney } from "../../../utils/money";
import { COLORS, SPACING } from "../../../theme/tokens";

export function parseCost(text: string): number | null {
  const n = parseMoney(text);
  return n !== null && n >= 0 ? n : null;
}

type Field = "price" | "cost";
const COPY = {
  price: {
    tab: "Sells for", title: "Add selling prices", word: "price", body: "expected_sell_price",
    done: "Every item has a price.",
    intro: "Prices are optional. Fill in what you know; blanks are skipped.",
    saved: "Your inventory value now includes them.",
  },
  cost: {
    tab: "What I paid", title: "Add what you paid", word: "cost", body: "buy_price",
    done: "Every item has a cost. Profit is accurate.",
    intro: "Without a cost, profit counts the whole sale price. Fill in what you can; blanks are skipped.",
    saved: "Profit now includes them.",
  },
} as const;

export default function AddCostsScreen() {
  const router = useRouter();
  const params = useLocalSearchParams<{ field?: string }>();
  const [field, setField] = useState<Field>(params.field === "price" ? "price" : "cost");
  const copy = COPY[field];
  const [items, setItems] = useState<api.InventoryItem[]>([]);
  const [total, setTotal] = useState(0);
  const [costs, setCosts] = useState<Record<string, string>>({});
  const names = useRef<Record<string, string>>({});
  const estimates = useRef<Record<string, string>>({}); // amounts we filled in, not typed
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const query = { perPage: 100, ...(field === "price" ? { missingPrice: true, availableOnly: true } : { missingCost: true }) };
      let page = 1;
      let res = await api.listItems({ page, ...query });
      // Older servers ignore missing_price, so scan past rows with a selling price.
      if (field === "price" && res.items.some(i => i.expected_sell_price != null)) {
        const eligible = res.items.filter(i => i.expected_sell_price == null);
        let seen = res.items.length;
        while (seen < res.total && res.items.length) {
          page += 1;
          res = await api.listItems({ page, ...query });
          seen += res.items.length;
          eligible.push(...res.items.filter(i => i.expected_sell_price == null));
        }
        res = { ...res, items: eligible.slice(0, query.perPage), total: eligible.length };
      }
      // An amount typed for "Lamp" must not end up on it after it was renamed "Desk".
      // Nor may an estimate we filled in outlive the estimate itself.
      const stale = res.items.filter((i) => (i.id in names.current && names.current[i.id] !== i.name)
        || (i.id in estimates.current && estimates.current[i.id] !== i.estimate?.value)).map((i) => i.id);
      if (stale.length) setCosts((prev) => Object.fromEntries(Object.entries(prev).filter(([id]) => !stale.includes(id))));
      for (const id of stale) delete estimates.current[id];
      for (const i of res.items) names.current[i.id] = i.name;
      setItems(res.items);
      setTotal(res.total);
    } catch (err) {
      Alert.alert("Couldn't load items", errorMessage(err, "Please try again."));
    } finally {
      setLoading(false);
    }
  }, [field]);
  useFocusEffect(useCallback(() => { void load(); }, [load]));

  const filled = items.filter((i) => parseCost(costs[i.id] ?? "") !== null);
  const invalid = items.filter((i) => (costs[i.id] ?? "").trim() && parseCost(costs[i.id]) === null);

  const type = (id: string, value: string) => {
    delete estimates.current[id];
    setCosts((prev) => ({ ...prev, [id]: value }));
  };
  const fill = (filling: api.InventoryItem[]) => {
    for (const i of filling) estimates.current[i.id] = i.estimate!.value;
    setCosts((prev) => ({ ...prev, ...Object.fromEntries(filling.map((i) => [i.id, i.estimate!.value])) }));
  };

  const applyToAll = (value: string) => {
    setCosts((prev) => {
      const next = { ...prev };
      for (const i of items) {
        if ((next[i.id] ?? "").trim()) continue;
        next[i.id] = value;
        delete estimates.current[i.id];
      }
      return next;
    });
  };

  const save = async () => {
    if (invalid.length) {
      Alert.alert(`Check the ${copy.word}s`, `${invalid.length} ${copy.word}${invalid.length === 1 ? " isn't" : "s aren't"} a valid amount.`);
      return;
    }
    setSaving(true);
    let saved = 0;
    try {
      for (const item of filled) {
        await api.updateItem(item.id, { [copy.body]: String(parseCost(costs[item.id]!)) });
        saved += 1;
      }
      setCosts({});
      await load();
      Alert.alert("Saved", `Added ${copy.word}s to ${saved} item${saved === 1 ? "" : "s"}. ${copy.saved}`);
    } catch (err) {
      Alert.alert("Save failed", `${saved} saved before an error: ${errorMessage(err, "please try again.")}`);
    } finally {
      setSaving(false);
    }
  };

  if (loading && !items.length) {
    return <View style={styles.center}><ActivityIndicator color={COLORS.primaryBright} /></View>;
  }

  return (
    <FlatList
      style={styles.screen}
      contentContainerStyle={{ padding: SPACING.lg, gap: SPACING.sm }}
      data={items}
      keyExtractor={(i) => i.id}
      keyboardShouldPersistTaps="handled"
      ListHeaderComponent={
        <View style={{ gap: SPACING.xs, marginBottom: SPACING.sm }}>
          <View style={styles.tabs}>
            {(["price", "cost"] as const).map((f) => (
              <Pressable key={f} accessibilityRole="radio" accessibilityState={{ selected: f === field }}
                disabled={saving} style={[styles.tab, f === field && styles.tabOn]}
                onPress={() => { if (f !== field) { setField(f); setCosts({}); setItems([]); setLoading(true); } }}>
                <Text style={[styles.name, f === field && styles.tabTextOn]}>{COPY[f].tab}</Text>
              </Pressable>
            ))}
          </View>
          <Text accessibilityRole="header" style={styles.title}>{copy.title}</Text>
          <Text style={styles.muted}>
            {total === 0
              ? copy.done
              : `${total} item${total === 1 ? " has" : "s have"} no ${copy.word}. ${copy.intro}`}
          </Text>
          {field === "price" && items.some(item => item.estimate && item.expected_sell_price == null) && (
            <ActionButton label="Fill all with estimates" tone="secondary" disabled={saving} onPress={() => fill(items.filter((i) => i.estimate && i.expected_sell_price == null && !costs[i.id]?.trim()))} />
          )}
        </View>
      }
      renderItem={({ item, index }) => (
        <Card style={styles.row}>
          <ItemThumb item={item} size={56} />
          <View style={{ flex: 1 }}>
            <Text style={styles.name} numberOfLines={2}>{item.name}</Text>
            <Text style={styles.muted}>
              {[item.size, `Qty ${item.quantity ?? 1}`,
                field === "cost" && item.expected_sell_price ? `Listed at $${Number(item.expected_sell_price).toFixed(2)}` : null,
                field === "price" && item.buy_price ? `Paid $${Number(item.buy_price).toFixed(2)}` : null].filter(Boolean).join(" · ")}
            </Text>
            {field === "price" && item.expected_sell_price == null && item.estimate && (
              <Pressable accessibilityRole="button" accessibilityLabel={`Use ${estimateRange(item.estimate)} for ${item.name}`}
                disabled={saving} style={{ minHeight: 44, justifyContent: "center" }}
                onPress={() => fill([item])}>
                <Text style={styles.link}>{estimateRange(item.estimate)}{item.estimate.source_name ? ` · ${item.estimate.source_name}` : ""}</Text>
              </Pressable>
            )}
            {index === 0 && (costs[item.id] ?? "").trim() && items.length > 1 ? (
              <Text style={styles.link} accessibilityRole="button" disabled={saving} onPress={() => applyToAll(costs[item.id]!)}>{`Use this ${copy.word} for all blank items`}</Text>
            ) : null}
          </View>
          <TextInput
            accessibilityLabel={`${field === "price" ? "Price" : "Cost"} for ${item.name}`}
            editable={!saving} style={styles.input}
            placeholder="$0.00"
            placeholderTextColor={COLORS.textMuted}
            keyboardType="decimal-pad"
            value={costs[item.id] ?? ""}
            onChangeText={(t) => type(item.id, t)}
          />
        </Card>
      )}
      ListFooterComponent={
        <View style={{ marginTop: SPACING.md, gap: SPACING.sm }}>
          {total > items.length ? <Text style={styles.muted}>Showing the first {items.length}. Save to load more.</Text> : null}
          {invalid.length ? (
            <Text accessibilityRole="alert" style={styles.wrong}>
              {`Check the ${copy.word} for ${invalid[0].name}${invalid.length > 1 ? ` and ${invalid.length - 1} more` : ""}. Use a number like 12.50.`}
            </Text>
          ) : null}
          {total > 0 ? (
            <ActionButton
              label={saving ? "Saving..." : `Save ${filled.length} ${copy.word}${filled.length === 1 ? "" : "s"}`}
              onPress={save}
              disabled={saving || filled.length === 0}
            />
          ) : null}
          <ActionButton label="Done" tone="ghost" onPress={() => router.back()} />
        </View>
      }
    />
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: COLORS.bg },
  center: { flex: 1, alignItems: "center", justifyContent: "center", backgroundColor: COLORS.bg },
  tabs: { flexDirection: "row", gap: SPACING.sm, marginBottom: SPACING.sm },
  tab: { flex: 1, minHeight: 44, alignItems: "center", justifyContent: "center", borderRadius: 10, borderWidth: 1, borderColor: COLORS.border, backgroundColor: COLORS.card },
  tabOn: { backgroundColor: COLORS.primary, borderColor: COLORS.primary },
  tabTextOn: { color: "#fff" },
  title: { color: COLORS.text, fontSize: 22, fontWeight: "700" },
  muted: { color: COLORS.textMuted, fontSize: 13, lineHeight: 19 },
  wrong: { color: COLORS.danger, fontSize: 13, lineHeight: 19 },
  row: { flexDirection: "row", alignItems: "center", gap: SPACING.sm },
  name: { color: COLORS.text, fontSize: 15, fontWeight: "600" },
  link: { color: COLORS.primaryBright, fontSize: 13, fontWeight: "600", marginTop: 4 },
  input: {
    width: 96, color: COLORS.text, backgroundColor: COLORS.card, borderColor: COLORS.border, borderWidth: 1,
    borderRadius: 10, paddingHorizontal: 10, paddingVertical: 8, fontSize: 15, textAlign: "right",
  },
});
