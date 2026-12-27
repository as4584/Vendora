/** Something new: its photo, then the four things worth asking. Whatever the scan already read is filled in. */
import { useCallback, useEffect, useRef, useState } from "react";
import { Image, KeyboardAvoidingView, Platform, Pressable, ScrollView, StyleSheet, Text, TextInput, View } from "react-native";
import { useFocusEffect, useRouter } from "expo-router";
import * as api from "../../../services/api";
import { useAttempt } from "../../../components/useAttempt";
import { Button, triggerHaptic } from "../../../components/Button";
import { Icon } from "../../../components/ui";
import { ItemThumb } from "../../../components/ItemThumb";
import { Quantity, stock } from "../../../components/StockControls";
import { UnknownBarcodeSheet } from "../../../components/UnknownBarcodeSheet";
import { errorMessage } from "../../../services/errors";
import { takeNewItem, type NewItemDraft } from "../../../services/newItem";
import { rememberScan } from "../../../services/smartScan";
import { refreshScanIndex } from "../../../services/scanInventory";
import { captureSession, isCurrentSession } from "../../../services/session";
import { isTempId } from "../../../services/offline/store";
import { COLORS, RADII, SPACING, TYPE } from "../../../theme/tokens";
import { parseMoney } from "../../../utils/money";
import { photoError, takeItemPhoto } from "../../../utils/takePhoto";

const ASKED = [
  { key: "name", label: "What is it?", hint: "Like Jordan 1 Retro High" },
  { key: "brand", label: "Brand", hint: "Like Nike" },
  { key: "color", label: "Color", hint: "Like black" },
  { key: "size", label: "Size", hint: "Like 10 or M" },
  { key: "price", label: "Selling price", hint: "$" },
] as const;
type Key = typeof ASKED[number]["key"];
const EMPTY: Record<Key, string> = { name: "", brand: "", color: "", size: "", price: "" };
const plain = (text: string) => text.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();

export default function NewItemScreen() {
  const router = useRouter();
  const [draft, setDraft] = useState<NewItemDraft>({});
  const [form, setForm] = useState(EMPTY);
  const [quantity, setQuantity] = useState(1);
  const [same, setSame] = useState<api.InventoryItem | null>(null);
  const [linking, setLinking] = useState(false);
  const [saving, setSaving] = useState<"print" | "save" | null>(null);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState("");
  const [round, setRound] = useState(0);
  const finished = useRef(false);
  const attempt = useAttempt();

  useFocusEffect(useCallback(() => {
    const next = takeNewItem();
    if (next) {
      const f = next.fields ?? {};
      setDraft(next);
      setForm({ name: f.name ?? "", brand: f.brand ?? "", color: f.color ?? "", size: f.size ?? "", price: f.expected_sell_price ?? "" });
    } else if (finished.current) {
      setDraft({});
      setForm(EMPTY);
    }
    if (next || finished.current) {
      finished.current = false;
      setQuantity(1);
      setRound(r => r + 1);
      setSame(null);
      setError("");
      setSaved("");
    }
  }, []));

  // Already have it? Adding to it beats making a second one.
  const name = form.name.trim();
  useEffect(() => {
    if (name.length < 3) return;
    let active = true;
    const timer = setTimeout(() => {
      api.listItems({ q: name, perPage: 5 }).then(({ items }) => {
        const wanted = plain(form.color);
        if (active) setSame(items.find(i => plain(i.name) === plain(name) && (!wanted || !i.color || plain(i.color) === wanted)) ?? null);
      }).catch(() => undefined);
    }, 350);
    return () => { active = false; clearTimeout(timer); };
  }, [name, form.color]);
  const twin = name.length >= 3 && same && plain(same.name) === plain(name) ? same : null;

  async function photograph() {
    try {
      const shot = await takeItemPhoto();
      if (!shot) return;
      setDraft(d => ({ ...d, photo: shot.photo }));
      const read = shot.fields;
      setForm(f => ({ ...f, name: f.name || read.name || "", brand: f.brand || read.brand || "", color: f.color || read.color || "", size: f.size || read.size || "" }));
    } catch (err) {
      setError(photoError(err));
    }
  }

  async function save(print: boolean) {
    const session = captureSession();
    if (!name) {
      setError("Give it a name first.");
      return;
    }
    const price = form.price.trim() ? parseMoney(form.price) : null;
    if (form.price.trim() && price === null) {
      setError("The price should be a number, like 45 or 45.50.");
      return;
    }
    setSaving(print ? "print" : "save");
    setError("");
    const text = (key: Key) => form[key].trim() || undefined;
    const known = draft.fields ?? {};
    try {
      const body = {
        name, color: text("color"), size: text("size"), upc: draft.upc, sku: known.sku ?? known.style_code, category: known.category,
        condition: known.condition, buy_price: known.buy_price, expected_sell_price: price === null ? undefined : String(price), quantity,
        ...(text("brand") ? { custom_attributes: { brand: text("brand") } } : {}),
      };
      const item = await api.createItem({ ...body, client_request_id: attempt({ round, ...body }) });
      const offline = isTempId(item.id);
      // Without signal it waits on this phone and follows the item up.
      const photo = !draft.photo || await api.uploadItemPhotos(item.id, draft.photo, null).then(() => true, () => false);
      if (draft.upc) {
        void rememberScan(draft.upc, { ...known, name, brand: text("brand"), color: text("color"), size: text("size"), expected_sell_price: price === null ? undefined : String(price) }, session)
          .catch(() => undefined);
      }
      if (!isCurrentSession(session)) return;
      void refreshScanIndex().catch(() => undefined);
      void triggerHaptic("success");
      finished.current = true;
      if (print && !offline) router.push({ pathname: "/inventory/label", params: { id: item.id, lines: JSON.stringify([[null, quantity]]) } });
      else setSaved(`${offline ? "Saved on this phone. It goes up when you have signal." : `${name} is in your inventory.`}${photo ? "" : " Its photo didn't save. Add it again from the item's page."}`);
    } catch (err) {
      setError(errorMessage(err, "Could not save. Try again."));
    } finally {
      setSaving(null);
    }
  }
  const scanAgain = () => router.push({ pathname: "/inventory/scan", params: { new: String(Date.now()) } });

  if (saved) {
    return (
      <View style={styles.done}>
        {draft.photo ? <Image source={{ uri: draft.photo }} style={styles.donePhoto} accessibilityLabel="Item photo" /> : null}
        <Icon name="checkmark-circle" size={72} color={COLORS.success} />
        <Text accessibilityRole="header" style={styles.doneText}>{saved}</Text>
        <View style={{ alignSelf: "stretch" }}><Button label="Scan the next one" leadingIcon="scan-outline" size="lg" fullWidth onPress={scanAgain} /></View>
      </View>
    );
  }
  return (
    <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === "ios" ? "padding" : undefined} keyboardVerticalOffset={90}>
      <ScrollView contentContainerStyle={styles.page} keyboardShouldPersistTaps="handled">
        <Pressable accessibilityRole="button" accessibilityLabel={draft.photo ? "Change the photo" : "Take its photo"} style={styles.photo} onPress={() => void photograph()}>
          {draft.photo ? <Image source={{ uri: draft.photo }} style={StyleSheet.absoluteFill} resizeMode="contain" />
            : <><Icon name="camera" size={44} color={COLORS.primaryBright} /><Text style={stock.title}>Take its photo</Text></>}
        </Pressable>
        {twin && (
          <Pressable style={styles.twin} accessibilityRole="button" accessibilityLabel={`Add to the ${twin.name} you have`}
            onPress={() => router.push({ pathname: "/inventory/restock", params: { id: twin.id, ...(form.size.trim() ? { size: form.size.trim() } : {}) } })}>
            <ItemThumb item={twin} size={52} />
            <View style={{ flex: 1 }}>
              <Text style={stock.title}>You already have this</Text>
              <Text style={stock.meta}>{twin.quantity} in stock. Tap to add to it.</Text>
            </View>
            <Icon name="chevron-forward" color={COLORS.textSoft} />
          </Pressable>
        )}
        <View style={styles.grid}>
          {ASKED.map(({ key, label, hint }) => (
            <View key={key} style={key === "name" ? styles.whole : styles.half}>
              <Text style={styles.label}>{label}</Text>
              <TextInput style={stock.input} accessibilityLabel={label} placeholder={hint} placeholderTextColor={COLORS.textSoft}
                keyboardType={key === "price" ? "decimal-pad" : "default"} autoCorrect={false} maxLength={key === "name" ? 255 : 50}
                value={form[key]} onChangeText={value => { setError(""); setForm(f => ({ ...f, [key]: value })); }} />
            </View>
          ))}
          <View style={styles.half}>
            <Text style={styles.label}>How many?</Text>
            <Quantity key={round} name="this item" value={quantity} min={1} max={9999} onChange={setQuantity} />
          </View>
        </View>
        {draft.upc && (
          <View style={stock.row}>
            <Icon name="barcode-outline" color={COLORS.textSoft} />
            <Text style={[stock.meta, { flex: 1 }]}>{draft.upc}</Text>
            <Button label="It's something I have" size="sm" variant="ghost" onPress={() => setLinking(true)} />
          </View>
        )}
        <Button label="Add cost, notes and more" variant="ghost" onPress={() => router.push({ pathname: "/inventory/add", params: draft.upc ? { upc: draft.upc } : {} })} />
      </ScrollView>
      <View style={styles.footer}>
        {!!error && <Text accessibilityLiveRegion="polite" style={styles.error}>{error}</Text>}
        <Button label="Save & Print" leadingIcon="print-outline" size="lg" fullWidth loading={saving === "print"} disabled={!!saving} onPress={() => void save(true)} />
        <Button label="Save Without Printing" variant="secondary" size="lg" fullWidth loading={saving === "save"} disabled={!!saving} onPress={() => void save(false)} />
      </View>
      <UnknownBarcodeSheet code={linking ? draft.upc ?? null : null} onClose={() => setLinking(false)} onAddNew={() => setLinking(false)}
        onLinked={item => { setLinking(false); router.push({ pathname: "/inventory/restock", params: { id: item.id } }); }}
        onMakeRule={sample => { setLinking(false); router.push({ pathname: "/settings/barcode-rules", params: { sample } }); }} />
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  page: { padding: SPACING.md, gap: SPACING.md, paddingBottom: SPACING.xl },
  photo: {
    height: 164, borderRadius: RADII.lg, overflow: "hidden", alignItems: "center", justifyContent: "center", gap: SPACING.xs,
    backgroundColor: COLORS.cardAlt, borderWidth: 1, borderColor: COLORS.borderStrong,
  },
  twin: {
    flexDirection: "row", alignItems: "center", gap: SPACING.sm, padding: SPACING.sm, borderRadius: RADII.md,
    borderWidth: 2, borderColor: COLORS.primary, backgroundColor: COLORS.card,
  },
  grid: { flexDirection: "row", flexWrap: "wrap", columnGap: SPACING.sm, rowGap: SPACING.sm },
  whole: { width: "100%", gap: 6 },
  half: { flexGrow: 1, flexBasis: "46%", minWidth: 0, gap: 6 },
  label: { ...TYPE.subhead, fontWeight: "700", color: COLORS.text },
  error: { ...TYPE.footnote, color: COLORS.danger },
  done: { flex: 1, alignItems: "center", justifyContent: "center", gap: SPACING.md, padding: SPACING.lg },
  donePhoto: { width: 180, height: 180, borderRadius: RADII.lg },
  doneText: { ...TYPE.title, color: COLORS.text, textAlign: "center" },
  footer: {
    padding: SPACING.md, gap: SPACING.sm, borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: COLORS.border,
    backgroundColor: COLORS.bgElevated,
  },
});
