/** Pick what needs a label by its photo. One item opens its label; several print together. */
import { useCallback, useRef, useState } from "react";
import { ActivityIndicator, FlatList, Pressable, StyleSheet, Text, TextInput, View } from "react-native";
import { useFocusEffect, useRouter } from "expo-router";
import * as api from "../../../services/api";
import { Button, triggerHaptic } from "../../../components/Button";
import { ItemThumb } from "../../../components/ItemThumb";
import { Icon } from "../../../components/ui";
import { stock } from "../../../components/StockControls";
import { errorMessage } from "../../../services/errors";
import { loadLabelPrefs, manyLabelsUrl, printLabels } from "../../../services/variants";
import { useWorkMode } from "../../../services/workMode";
import { COLORS, SPACING, TYPE } from "../../../theme/tokens";
import { count } from "../../../utils/count";
import { formatCurrency, resolveQty } from "../../../utils/inventory";

const MAX_ITEMS = 200;

export default function LabelsScreen() {
  const { words } = useWorkMode().mode;
  const router = useRouter();
  const [items, setItems] = useState<api.InventoryItem[]>([]);
  const [page, setPage] = useState(0);
  const [pages, setPages] = useState(0);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [query, setQuery] = useState("");
  const [many, setMany] = useState(false);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [perUnit, setPerUnit] = useState(true);
  const [printing, setPrinting] = useState(false);
  const [note, setNote] = useState("");
  const seq = useRef(0);

  const load = useCallback(async (term: string, next = 1) => {
    const mine = ++seq.current;
    setLoading(true);
    setFailed(false);
    try {
      const res = await api.listItems({ perPage: 50, page: next, availableOnly: true, ...(term ? { q: term } : {}) });
      if (mine !== seq.current) return;
      setItems(old => next === 1 ? res.items : [...old, ...res.items.filter(i => !old.some(o => o.id === i.id))]);
      setPage(next);
      setPages(res.pages);
    } catch {
      if (mine === seq.current) setFailed(true);
    } finally {
      if (mine === seq.current) setLoading(false);
    }
  }, []);
  const term = query.trim();
  useFocusEffect(useCallback(() => {
    const timer = setTimeout(() => void load(term), term ? 200 : 0);
    return () => { clearTimeout(timer); seq.current++; };
  }, [load, term]));

  const pickSeveral = (on: boolean) => { setMany(on); setPicked(new Set()); setNote(""); };
  function press(id: string) {
    if (!many) {
      router.push({ pathname: "/inventory/label", params: { id } });
      return;
    }
    setNote("");
    setPicked(old => {
      const next = new Set(old);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  }
  async function print() {
    setPrinting(true);
    setNote("");
    try {
      const prefs = await loadLabelPrefs();
      if (await printLabels(manyLabelsUrl([...picked], perUnit, prefs), prefs.printer)) {
        void triggerHaptic("success");
        setNote("Your labels are ready.");
      }
    } catch (err) {
      setNote(errorMessage(err, "Could not print the labels. Try again."));
    } finally {
      setPrinting(false);
    }
  }

  return (
    <View style={{ flex: 1 }}>
      <View style={styles.top}>
        <TextInput accessibilityLabel="Search items to label" style={stock.input} placeholder={`Search your ${words.many}`}
          placeholderTextColor={COLORS.textSoft} value={query} onChangeText={setQuery} />
        <View style={stock.row}>
          <Text style={[stock.title, { flex: 1 }]}>{many ? "Tap each one you want" : "Tap one to see its label"}</Text>
          <Button label={many ? "Cancel" : "Pick several"} size="sm" variant="secondary" onPress={() => pickSeveral(!many)} />
        </View>
      </View>
      <FlatList
        data={items}
        extraData={[many, picked]}
        keyExtractor={i => i.id}
        keyboardShouldPersistTaps="handled"
        contentContainerStyle={{ paddingHorizontal: SPACING.md, paddingBottom: SPACING.xl }}
        ListEmptyComponent={loading ? <ActivityIndicator color={COLORS.primary} style={{ marginTop: SPACING.lg }} />
          : failed ? null : <Text style={[stock.meta, styles.empty]}>No {words.many} in stock match.</Text>}
        ListFooterComponent={failed ? <Button label="Could not load. Try again" variant="secondary" onPress={() => void load(term)} />
          : page < pages && items.length ? <Button label="Show more" variant="ghost" loading={loading} onPress={() => void load(term, page + 1)} /> : null}
        renderItem={({ item }) => {
          const on = picked.has(item.id);
          return (
            <Pressable style={styles.item} accessibilityRole={many ? "checkbox" : "button"} accessibilityState={many ? { checked: on } : undefined}
              accessibilityLabel={`Label for ${item.name}`} onPress={() => press(item.id)}>
              <ItemThumb item={item} size={64} />
              <View style={{ flex: 1, gap: 2 }}>
                <Text style={stock.title} numberOfLines={2}>{item.name}</Text>
                <Text style={stock.meta}>
                  {[item.size && `Size ${item.size}`, item.expected_sell_price && formatCurrency(item.expected_sell_price), `${resolveQty(item)} in stock`]
                    .filter(Boolean).join(" · ")}
                </Text>
              </View>
              <Icon name={!many ? "chevron-forward" : on ? "checkmark-circle" : "ellipse-outline"} size={many ? 28 : 20}
                color={on ? COLORS.primaryBright : COLORS.textSoft} />
            </Pressable>
          );
        }}
      />
      {many && (
        <View style={styles.footer}>
          {!!note && <Text accessibilityLiveRegion="polite" style={stock.text}>{note}</Text>}
          {picked.size > MAX_ITEMS && <Text style={{ ...TYPE.footnote, color: COLORS.danger }}>Pick up to {MAX_ITEMS} at a time.</Text>}
          <Pressable style={styles.check} accessibilityRole="checkbox" accessibilityState={{ checked: perUnit }}
            accessibilityLabel="A label for every one in stock" onPress={() => setPerUnit(v => !v)}>
            <Icon name={perUnit ? "checkbox" : "square-outline"} size={24} color={perUnit ? COLORS.primaryBright : COLORS.textSoft} />
            <Text style={stock.text}>A label for every one in stock</Text>
          </Pressable>
          <Button testID="print-labels" size="lg" fullWidth leadingIcon="print-outline" loading={printing}
            disabled={!picked.size || picked.size > MAX_ITEMS} onPress={() => void print()}
            label={picked.size ? `Print labels for ${count(picked.size, words.one, words.many)}` : "Nothing picked yet"} />
        </View>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  top: { padding: SPACING.md, gap: SPACING.sm },
  item: {
    flexDirection: "row", alignItems: "center", gap: SPACING.sm, minHeight: 84,
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: COLORS.border,
  },
  empty: { textAlign: "center", marginTop: SPACING.lg },
  check: { flexDirection: "row", alignItems: "center", gap: SPACING.xs, minHeight: 44 },
  footer: {
    padding: SPACING.md, gap: SPACING.sm, borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: COLORS.border,
    backgroundColor: COLORS.bgElevated,
  },
});
