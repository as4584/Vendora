/** Every single one of an item, with its own number: when it came in, whether it sold, and for how much. */
import { useCallback, useRef, useState } from "react";
import { ActivityIndicator, FlatList, Pressable, StyleSheet, Switch, Text, TextInput, View } from "react-native";
import { useFocusEffect, useLocalSearchParams, useRouter } from "expo-router";
import { Button } from "../../../components/Button";
import { Icon } from "../../../components/ui";
import { stock } from "../../../components/StockControls";
import { errorMessage } from "../../../services/errors";
import { refreshScanIndex } from "../../../services/scanInventory";
import { getUnits, switchUnits, updateUnit, type ItemUnits, type Unit } from "../../../services/variants";
import { COLORS, RADII, SPACING, TYPE } from "../../../theme/tokens";
import { formatCurrency, formatShortDateTime } from "../../../utils/inventory";

const PLACES: Record<Unit["status"], { label: string; icon: "cube" | "cash" | "close-circle"; color: string }> = {
  in_stock: { label: "In stock", icon: "cube", color: COLORS.success },
  sold: { label: "Sold", icon: "cash", color: COLORS.primaryBright },
  removed: { label: "Gone", icon: "close-circle", color: COLORS.textSoft },
};
const TABS = Object.keys(PLACES) as Unit["status"][];

export default function UnitsScreen() {
  const { id } = useLocalSearchParams<{ id: string }>();
  const router = useRouter();
  const [item, setItem] = useState<ItemUnits | null>(null);
  const [tab, setTab] = useState<Unit["status"]>("in_stock");
  const [open, setOpen] = useState("");
  const [serial, setSerial] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const visit = useRef(0);

  const run = useCallback(async (work: () => Promise<ItemUnits>, fallback: string) => {
    const mine = visit.current;
    setBusy(true);
    setError("");
    try {
      const next = await work();
      if (mine === visit.current) setItem(next);
      return true;
    } catch (err) {
      if (mine === visit.current) setError(errorMessage(err, fallback));
      return false;
    } finally {
      if (mine === visit.current) setBusy(false);
    }
  }, []);
  const load = useCallback(() => run(() => getUnits(id), "Connect to the internet to see these."), [run, id]);
  useFocusEffect(useCallback(() => {
    void load();
    return () => { visit.current++; setItem(null); setTab("in_stock"); setOpen(""); setError(""); };
  }, [load]));

  if (!item) {
    return (
      <View style={styles.center}>
        {error ? <><Text style={stock.text}>{error}</Text><Button label="Try again" onPress={() => void load()} /></>
          : <ActivityIndicator color={COLORS.primary} accessibilityLabel="Loading" />}
      </View>
    );
  }
  const change = async (work: () => Promise<ItemUnits>) => {
    if (await run(work, "Could not save. Try again.")) void refreshScanIndex().catch(() => undefined);
  };
  const shown = item.units.filter(u => u.status === tab);

  return (
    <FlatList
      data={shown}
      keyExtractor={u => u.code}
      keyboardShouldPersistTaps="handled"
      contentContainerStyle={styles.page}
      ListHeaderComponent={
        <View style={{ gap: SPACING.sm }}>
          <Text style={styles.name}>{item.name}</Text>
          <View style={styles.switchRow}>
            <View style={{ flex: 1 }}>
              <Text style={stock.title}>A number for every single one</Text>
              <Text style={stock.meta}>Each gets its own sticker, so you know exactly which one sold and when it came in. Numbers never repeat.</Text>
            </View>
            <Switch accessibilityLabel="A number for every single one" value={item.on} disabled={busy} trackColor={{ true: COLORS.primary }}
              onValueChange={on => void change(() => switchUnits(id, on))} />
          </View>
          {!!error && <Text accessibilityLiveRegion="polite" style={styles.error}>{error}</Text>}
          {item.units.length > 0 && (
            <View style={styles.tabs}>
              {TABS.map(key => (
                <Pressable key={key} style={[styles.tab, tab === key && styles.tabOn]} accessibilityRole="tab"
                  accessibilityState={{ selected: tab === key }} onPress={() => { setTab(key); setOpen(""); }}>
                  <Text style={[styles.tabCount, tab === key && { color: COLORS.primaryBright }]}>{item.units.filter(u => u.status === key).length}</Text>
                  <Text style={stock.meta}>{PLACES[key].label}</Text>
                </Pressable>
              ))}
            </View>
          )}
        </View>
      }
      ListEmptyComponent={item.units.length ? <Text style={[stock.meta, styles.empty]}>None here.</Text> : null}
      renderItem={({ item: unit }) => {
        const place = PLACES[unit.status];
        const expanded = open === unit.code;
        return (
          <View style={[styles.unit, expanded && styles.unitOpen]}>
            <Pressable style={styles.unitTop} accessibilityRole="button" accessibilityState={{ expanded }} accessibilityLabel={`${unit.code}, ${place.label}`}
              onPress={() => { setOpen(expanded ? "" : unit.code); setSerial(unit.maker_serial ?? ""); setError(""); }}>
              <Icon name={place.icon} size={24} color={place.color} />
              <View style={{ flex: 1 }}>
                <Text style={styles.code}>{unit.code}{unit.size ? `  ·  ${unit.size}` : ""}</Text>
                <Text style={stock.meta}>Came in {formatShortDateTime(unit.received_at)}</Text>
                {unit.status === "sold" && (
                  <Text style={stock.meta}>
                    {["Sold", unit.left_at && formatShortDateTime(unit.left_at), unit.sold_for && `for ${formatCurrency(unit.sold_for)}`, unit.customer && `to ${unit.customer}`]
                      .filter(Boolean).join(" ")}
                  </Text>
                )}
                {unit.assumed && <Text style={styles.guess}>Not scanned, so we picked the oldest one</Text>}
                {!!unit.maker_serial && <Text style={stock.meta}>Maker&apos;s serial {unit.maker_serial}</Text>}
              </View>
              <Icon name={expanded ? "chevron-up" : "chevron-down"} color={COLORS.textSoft} />
            </Pressable>
            {expanded && (
              <View style={{ gap: SPACING.sm }}>
                {unit.status === "in_stock" && (
                  <Button label="Print its sticker" leadingIcon="print-outline"
                    onPress={() => router.push({ pathname: "/inventory/label", params: { id, unit: unit.code } })} />
                )}
                <View style={stock.row}>
                  <TextInput style={[stock.input, { flex: 1, minWidth: 0 }]} accessibilityLabel="Maker's serial or IMEI" placeholder="Maker's serial or IMEI"
                    placeholderTextColor={COLORS.textSoft} autoCapitalize="characters" autoCorrect={false} maxLength={100} value={serial} onChangeText={setSerial} />
                  <Button label="Save" variant="secondary" disabled={busy || serial.trim() === (unit.maker_serial ?? "")}
                    onPress={() => void change(() => updateUnit(id, unit.code, { maker_serial: serial.trim() || null }))} />
                </View>
                {unit.status === "in_stock" && (
                  <Button label="It's gone or was a mistake" variant="ghost" leadingIcon="close-circle-outline" disabled={busy}
                    onPress={() => void change(() => updateUnit(id, unit.code, { here: false }))} />
                )}
                {unit.status === "removed" && (
                  <Button label="Put it back in stock" variant="secondary" leadingIcon="arrow-undo" disabled={busy}
                    onPress={() => void change(() => updateUnit(id, unit.code, { here: true }))} />
                )}
              </View>
            )}
          </View>
        );
      }}
    />
  );
}

const styles = StyleSheet.create({
  center: { flex: 1, alignItems: "center", justifyContent: "center", gap: SPACING.md, padding: SPACING.lg },
  page: { padding: SPACING.md, gap: SPACING.xs, paddingBottom: SPACING.xl },
  name: { ...TYPE.title, color: COLORS.text },
  switchRow: {
    flexDirection: "row", alignItems: "center", gap: SPACING.sm, padding: SPACING.md, borderRadius: RADII.md,
    backgroundColor: COLORS.card, borderWidth: 1, borderColor: COLORS.border,
  },
  tabs: { flexDirection: "row", gap: SPACING.xs, marginBottom: SPACING.xs },
  tab: {
    flex: 1, alignItems: "center", paddingVertical: SPACING.xs, borderRadius: RADII.md, minHeight: 56,
    borderWidth: 2, borderColor: "transparent", backgroundColor: COLORS.card,
  },
  tabOn: { borderColor: COLORS.primary },
  tabCount: { ...TYPE.title, color: COLORS.text },
  unit: { padding: SPACING.sm, borderRadius: RADII.md, backgroundColor: COLORS.card, borderWidth: 1, borderColor: COLORS.border, gap: SPACING.sm },
  unitOpen: { borderColor: COLORS.primary },
  unitTop: { flexDirection: "row", alignItems: "center", gap: SPACING.sm, minHeight: 44 },
  code: { ...TYPE.subhead, fontWeight: "700", color: COLORS.text },
  guess: { ...TYPE.footnote, color: COLORS.warning },
  error: { ...TYPE.footnote, color: COLORS.danger },
  empty: { textAlign: "center", padding: SPACING.lg },
});
