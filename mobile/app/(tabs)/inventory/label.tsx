/** The label as it will come out of the printer, and one button to print it. */
import { useCallback, useEffect, useRef, useState } from "react";
import { ActivityIndicator, Platform, Pressable, ScrollView, StyleSheet, Text, TextInput, useWindowDimensions, View } from "react-native";
import { useFocusEffect, useLocalSearchParams, useRouter } from "expo-router";
import { Button, IconButton, triggerHaptic } from "../../../components/Button";
import { LabelPreview } from "../../../components/LabelPreview";
import { OwnCodeSheet } from "../../../components/OwnCodeSheet";
import { SizeRow } from "../../../components/SizeRow";
import { Icon } from "../../../components/ui";
import { stock } from "../../../components/StockControls";
import { errorMessage } from "../../../services/errors";
import {
  choosePrinter, getLabelDrawing, getVariants, goodInches, labelsUrl, loadLabelPrefs, MAX_INCHES, MIN_INCHES, printLabels,
  saveLabelPrefs, setIdentifier, shareLabels, stickerOf, STICKERS,
  type ItemVariants, type LabelDrawing, type LabelPart, type LabelPrefs, type Sticker,
} from "../../../services/variants";
import { COLORS, RADII, SPACING, TYPE } from "../../../theme/tokens";
import { count } from "../../../utils/count";

const PARTS: { id: LabelPart; label: string }[] = [
  { id: "name", label: "Name" }, { id: "variant", label: "Size" }, { id: "price", label: "Price" }, { id: "code", label: "Code" },
];
const CUSTOM: Sticker = { id: "custom", name: "Another size", hint: "Type it in", w: 0, h: 0 };
const MAX_LABELS = 600;
const keyOf = (size: string | null) => (size ?? "").trim().toLowerCase();
const number = (text: string) => Number(text.replace(",", "."));

/** `lines` = [[size, how many], ...]: only what just came in. Without it, one label to reprint. */
function startingCounts(item: ItemVariants, lines?: string, size?: string): Record<string, number> {
  const known = new Set(item.variants.map(v => keyOf(v.size)));
  if (lines) {
    try {
      const wanted = (JSON.parse(lines) as [string | null, number][]).filter(([s]) => known.has(keyOf(s)));
      if (wanted.length) return Object.fromEntries(wanted.map(([s, n]) => [keyOf(s), n]));
    } catch {
      // A damaged link still opens the label.
    }
  }
  const one = size && known.has(keyOf(size)) ? keyOf(size) : item.variants.length === 1 ? keyOf(item.variants[0].size) : null;
  return one === null ? {} : { [one]: 1 };
}

export default function LabelScreen() {
  const { id, lines, size, unit } = useLocalSearchParams<{ id: string; lines?: string; size?: string; unit?: string }>();
  const router = useRouter();
  const { width: screen } = useWindowDimensions();
  const [item, setItem] = useState<ItemVariants | null>(null);
  const [prefs, setPrefs] = useState<LabelPrefs | null>(null);
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [shown, setShown] = useState("");
  const [drawing, setDrawing] = useState<LabelDrawing | null>(null);
  const [minis, setMinis] = useState<Record<string, LabelDrawing>>({});
  const [error, setError] = useState("");
  const [busy, setBusy] = useState<"print" | "share" | null>(null);
  const [done, setDone] = useState(0);
  const [editing, setEditing] = useState(false);
  const [custom, setCustom] = useState({ w: "", h: "" });
  const visit = useRef(0);

  const load = useCallback(async () => {
    const mine = ++visit.current;
    setError("");
    setDone(0);
    try {
      const [next, saved] = await Promise.all([getVariants(id), loadLabelPrefs()]);
      if (mine !== visit.current) return;
      const start = startingCounts(next, lines, size);
      setItem(next);
      setPrefs(saved);
      setCustom({ w: String(saved.w), h: String(saved.h) });
      setCounts(start);
      setShown(Object.keys(start)[0] ?? keyOf(next.variants[0].size));
    } catch (err) {
      if (mine === visit.current) setError(errorMessage(err, "Connect to the internet to make labels."));
    }
  }, [id, lines, size]);
  useFocusEffect(useCallback(() => {
    void load();
    return () => {
      visit.current++;
      setItem(null);
      setDrawing(null);
      setMinis({});
      setEditing(false);
    };
  }, [load]));

  const current = item?.variants.find(v => keyOf(v.size) === shown);
  const sticker = prefs && stickerOf(prefs);
  // Plain text, so the drawings are only asked for again when something on the label changed.
  const look = prefs && current ? JSON.stringify([current.size, prefs.parts, current.identifier]) : "";
  const paper = sticker ? JSON.stringify({ w: sticker.w, h: sticker.h }) : "";

  useEffect(() => {
    if (!look || !paper) return;
    let active = true;
    const [labelSize, parts] = JSON.parse(look);
    const timer = setTimeout(() => {
      getLabelDrawing(id, labelSize, JSON.parse(paper), parts, unit)
        .then(next => { if (active) setDrawing(next); })
        .catch(err => { if (active) setError(errorMessage(err, "Connect to the internet to make labels.")); });
    }, 120);
    return () => { active = false; clearTimeout(timer); };
  }, [id, look, paper, unit]);

  // The same label on every kind of sticker, to pick by sight.
  useEffect(() => {
    if (!look) return;
    let active = true;
    const [labelSize, parts] = JSON.parse(look);
    Promise.all(STICKERS.map(async s => [s.id, await getLabelDrawing(id, labelSize, s, parts, unit)] as const))
      .then(rows => { if (active) setMinis(Object.fromEntries(rows)); })
      .catch(() => undefined);
    return () => { active = false; };
  }, [id, look, unit]);

  if (!item || !prefs || !sticker || !current) {
    return (
      <View style={styles.center}>
        {error ? (
          <>
            <Text style={[stock.text, { textAlign: "center" }]}>{error}</Text>
            <Button label="Try again" onPress={() => void load()} />
          </>
        ) : <ActivityIndicator color={COLORS.primary} accessibilityLabel="Loading label" />}
      </View>
    );
  }

  const change = (next: Partial<LabelPrefs>) => {
    const all = { ...prefs, ...next };
    setPrefs(all);
    void saveLabelPrefs(all);
  };
  const customOk = prefs.sticker !== "custom" || (goodInches(number(custom.w)) && goodInches(number(custom.h)));
  const total = unit ? 1 : item.variants.reduce((n, v) => n + (counts[keyOf(v.size)] ?? 0), 0);
  const tooMany = total > MAX_LABELS;
  const ready = total > 0 && !tooMany && customOk && !busy;
  const several = item.variants.length > 1;

  async function send(how: "print" | "share") {
    setBusy(how);
    setError("");
    const url = labelsUrl(id, item!.variants.flatMap(v => {
      const copies = counts[keyOf(v.size)] ?? 0;
      return copies ? [{ size: v.size, copies }] : [];
    }), prefs!, unit);
    try {
      if (how === "share") await shareLabels(url);
      else if (await printLabels(url, prefs!.printer)) {
        void triggerHaptic("success");
        setDone(total);
      }
    } catch (err) {
      setError(errorMessage(err, "Could not print. Check the printer is on, then try again."));
    } finally {
      setBusy(null);
    }
  }
  async function pickPrinter() {
    try {
      const printer = await choosePrinter();
      if (printer) change({ printer });
    } catch (err) {
      setError(errorMessage(err, "Could not find a printer."));
    }
  }

  const room = Math.min(screen - SPACING.md * 4, 460);
  return (
    <View style={{ flex: 1 }}>
      <ScrollView contentContainerStyle={styles.page} keyboardShouldPersistTaps="handled">
        <Text style={stock.title} numberOfLines={2}>{item.name}</Text>
        <View style={styles.stage}>
          {drawing ? <LabelPreview testID="label-preview" label={drawing} width={Math.min(room, 240 * drawing.width / drawing.height)} />
            : <ActivityIndicator color={COLORS.primary} />}
        </View>
        <View style={styles.chips}>
          {PARTS.map(part => {
            const on = prefs.parts.includes(part.id);
            return (
              <Pressable key={part.id} style={[styles.chip, on && styles.chipOn]} accessibilityRole="checkbox" accessibilityState={{ checked: on }}
                accessibilityLabel={`Show ${part.label.toLowerCase()} on the label`}
                onPress={() => change({ parts: on ? prefs.parts.filter(p => p !== part.id) : [...prefs.parts, part.id] })}>
                <Icon name={on ? "checkmark-circle" : "ellipse-outline"} size={18} color={on ? COLORS.primaryBright : COLORS.textSoft} />
                <Text style={[styles.chipText, !on && { color: COLORS.textSoft }]}>{part.label}</Text>
              </Pressable>
            );
          })}
        </View>

        {!unit && <Text accessibilityRole="header" style={styles.heading}>How many?</Text>}
        {item.track_units && !unit && <Text style={stock.meta}>Every sticker gets its own number, newest first.</Text>}
        {!unit && item.variants.map(v => {
          const key = keyOf(v.size);
          return (
            <SizeRow key={key} size={v.size ?? item.size ?? "Label"} note={v.quantity ? `${v.quantity} in stock` : "Sold out"}
              count={counts[key] ?? 0} max={item.track_units ? Math.min(v.quantity, MAX_LABELS) : MAX_LABELS} selected={several && key === shown} onPress={several ? () => setShown(key) : undefined}
              countLabel={v.size ? `labels for ${v.size}` : "labels"}
              onCount={n => { setDone(0); setShown(key); setCounts(old => ({ ...old, [key]: n })); }} />
          );
        })}
        {item.quantity > 1 && !unit && (
          <Button label={`One for each of the ${item.quantity} in stock`} variant="ghost" onPress={() => {
            setDone(0);
            setCounts(Object.fromEntries(item.variants.map(v => [keyOf(v.size), v.quantity])));
          }} />
        )}

        <Text accessibilityRole="header" style={styles.heading}>Which stickers do you have?</Text>
        <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.stickers}>
          {[...STICKERS, CUSTOM].map(s => (
            <StickerCard key={s.id} sticker={s} drawing={minis[s.id]} on={prefs.sticker === s.id}
              onPress={() => { setDone(0); change({ sticker: s.id }); }} />
          ))}
        </ScrollView>
        {prefs.sticker === "custom" && (
          <View style={stock.row}>
            {(["w", "h"] as const).map(side => (
              <View key={side} style={{ flex: 1, gap: 4 }}>
                <Text style={stock.meta}>{side === "w" ? "Inches across" : "Inches tall"}</Text>
                <TextInput style={stock.input} accessibilityLabel={side === "w" ? "Inches across" : "Inches tall"} keyboardType="decimal-pad"
                  selectTextOnFocus value={custom[side]} onChangeText={text => {
                    setCustom({ ...custom, [side]: text });
                    if (goodInches(number(text))) change({ [side]: number(text) });
                  }} />
              </View>
            ))}
          </View>
        )}
        {!customOk && <Text style={styles.error}>Use {MIN_INCHES} to {MAX_INCHES} inches.</Text>}

        {!unit && <LineButton icon="barcode-outline" title={current.identifier} hint={`What the scanner reads${current.size ? ` for ${current.size}` : ""}`}
          action="Change" label="Change the code" testID="label-code" onPress={() => setEditing(true)} />}
        {Platform.OS === "ios" && (
          <LineButton icon="print-outline" title={prefs.printer?.name ?? "Ask me each time"} hint="Printer"
            action={prefs.printer ? "Change" : "Choose"} label="Choose a printer" onPress={() => void pickPrinter()} />
        )}
      </ScrollView>

      <View style={styles.footer}>
        {!!error && <Text accessibilityLiveRegion="polite" style={styles.error}>{error}</Text>}
        {tooMany && <Text style={styles.error}>One print holds up to {MAX_LABELS} labels. Print the rest after.</Text>}
        {done > 0 ? (
          <>
            <View style={[stock.row, { justifyContent: "center" }]} accessibilityLiveRegion="polite">
              <Icon name="checkmark-circle" size={28} color={COLORS.success} />
              <Text style={stock.title}>{count(done, "label")} {Platform.OS === "web" ? "ready to print" : "sent to the printer"}</Text>
            </View>
            <View style={stock.row}>
              <View style={{ flex: 1 }}><Button label="Print again" variant="secondary" size="lg" fullWidth onPress={() => setDone(0)} /></View>
              <View style={{ flex: 1 }}>
                <Button label="Done" size="lg" fullWidth onPress={() => router.push({ pathname: "/inventory/[id]", params: { id } })} />
              </View>
            </View>
          </>
        ) : (
          <View style={stock.row}>
            <View style={{ flex: 1 }}>
              <Button testID="print-labels" label={total ? `Print ${count(total, "label")}` : "Pick how many"} size="lg" fullWidth
                leadingIcon="print-outline" loading={busy === "print"} disabled={!ready} onPress={() => void send("print")} />
            </View>
            {Platform.OS !== "web" && (
              <IconButton icon="share-outline" label="Save as a file or send to a printer app" disabled={!ready} onPress={() => void send("share")} />
            )}
          </View>
        )}
      </View>
      {editing && (
        <OwnCodeSheet title={current.size ? `Code for size ${current.size}` : "Code for this item"} onClose={() => setEditing(false)}
          onSave={async code => setItem(await setIdentifier(id, current.size, code))} />
      )}
    </View>
  );
}

function LineButton({ icon, title, hint, action, label, testID, onPress }: {
  icon: "barcode-outline" | "print-outline"; title: string; hint: string; action: string; label: string; testID?: string; onPress: () => void;
}) {
  return (
    <Pressable style={styles.line} accessibilityRole="button" accessibilityLabel={label} accessibilityValue={{ text: title }} onPress={onPress}>
      <Icon name={icon} size={24} />
      <View style={{ flex: 1 }}>
        <Text style={stock.text} testID={testID}>{title}</Text>
        <Text style={stock.meta}>{hint}</Text>
      </View>
      <Text style={styles.link}>{action}</Text>
    </Pressable>
  );
}

function StickerCard({ sticker, drawing, on, onPress }: { sticker: Sticker; drawing?: LabelDrawing; on: boolean; onPress: () => void }) {
  return (
    <Pressable style={[styles.sticker, on && styles.stickerOn]} accessibilityRole="radio" accessibilityState={{ selected: on }}
      accessibilityLabel={`${sticker.name} stickers, ${sticker.hint}`} onPress={onPress}>
      <View style={styles.stickerArt}>
        {/* One scale for all, so a small sticker looks small next to a big one. */}
        {drawing ? <LabelPreview label={drawing} width={Math.min(sticker.w * 28, 88 * sticker.w / sticker.h)} />
          : <Icon name={sticker.id === "custom" ? "resize-outline" : "pricetag-outline"} size={28} color={COLORS.textSoft} />}
      </View>
      <Text style={styles.stickerName}>{sticker.name}</Text>
      <Text style={stock.meta}>{sticker.hint}</Text>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  center: { flex: 1, alignItems: "center", justifyContent: "center", gap: SPACING.md, padding: SPACING.lg },
  page: { padding: SPACING.md, gap: SPACING.sm, paddingBottom: SPACING.xl },
  stage: {
    minHeight: 180, alignItems: "center", justifyContent: "center", padding: SPACING.md, borderRadius: RADII.lg,
    backgroundColor: COLORS.cardAlt, borderWidth: 1, borderColor: COLORS.border,
  },
  chips: { flexDirection: "row", flexWrap: "wrap", gap: SPACING.xs, justifyContent: "center" },
  chip: {
    flexDirection: "row", alignItems: "center", gap: 6, minHeight: 44, paddingHorizontal: SPACING.sm, borderRadius: 22,
    borderWidth: 1, borderColor: COLORS.border, backgroundColor: COLORS.cardAlt,
  },
  chipOn: { borderColor: COLORS.primary },
  chipText: { ...TYPE.subhead, color: COLORS.text },
  heading: { ...TYPE.title, color: COLORS.text, marginTop: SPACING.sm },
  stickers: { gap: SPACING.xs, paddingVertical: 2 },
  sticker: {
    width: 122, alignItems: "center", gap: 2, padding: SPACING.xs, borderRadius: RADII.md,
    borderWidth: 2, borderColor: "transparent", backgroundColor: COLORS.card,
  },
  stickerOn: { borderColor: COLORS.primary },
  stickerArt: { height: 98, alignItems: "center", justifyContent: "center" },
  stickerName: { ...TYPE.subhead, fontWeight: "700", color: COLORS.text },
  line: {
    flexDirection: "row", alignItems: "center", gap: SPACING.sm, minHeight: 56, paddingVertical: SPACING.xs,
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: COLORS.border,
  },
  link: { ...TYPE.subhead, fontWeight: "700", color: COLORS.primaryBright },
  error: { ...TYPE.footnote, color: COLORS.danger },
  footer: {
    padding: SPACING.md, gap: SPACING.sm, borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: COLORS.border,
    backgroundColor: COLORS.bgElevated,
  },
});
