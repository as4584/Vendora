import { useCallback, useEffect, useRef, useState } from "react";
import { Image, Pressable, ScrollView, StyleSheet, Text, View } from "react-native";
import { useFocusEffect, useLocalSearchParams, useRouter } from "expo-router";
import { Button } from "../../../components/Button";
import { Card, Icon, type IconName } from "../../../components/ui";
import { UndoBar, useUndo } from "../../../components/UndoBar";
import { CodeReader, pendingNote, Quantity, stock } from "../../../components/StockControls";
import { useAttempt } from "../../../components/useAttempt";
import * as api from "../../../services/api";
import { listLocations, lookupScan, recordMovement, refreshScanIndex } from "../../../services/scanInventory";
import { isOnline } from "../../../services/offline";
import { setNewItem } from "../../../services/newItem";
import { captureSession } from "../../../services/session";
import { resolveScan } from "../../../services/smartScan";
import { photoError, takeItemPhoto } from "../../../utils/takePhoto";
import type { MovementPayload, ScanItem, ScanLookup, StockLocation } from "../../../services/scanTypes";
import { errorMessage } from "../../../services/errors";
import { formatCurrency } from "../../../utils/inventory";
import { COLORS, RADII, SPACING, TYPE } from "../../../theme/tokens";

/** The product's picture, or one tap to take it. */
function Photo({ id }: { id: string }) {
  const [url, setUrl] = useState<string | null>(null);
  const [problem, setProblem] = useState("");
  useEffect(() => {
    let active = true;
    api.getItem(id).then(item => {
      if (active) setUrl(item.photo_front_url || item.photo_back_url);
    }).catch(() => {});
    return () => { active = false; };
  }, [id]);
  async function take() {
    setProblem("");
    try {
      const shot = await takeItemPhoto();
      if (!shot) return;
      setUrl(shot.photo);
      await api.uploadItemPhotos(id, shot.photo, null);
    } catch (err) {
      setUrl(null);
      setProblem(photoError(err));
    }
  }
  if (url) return <Image accessibilityLabel="Product photo" source={{ uri: url }} style={styles.photo} />;
  return (
    <View style={{ gap: 4, width: 112 }}>
      <Pressable testID="scan-photo-empty" accessibilityRole="button" accessibilityLabel="Add a photo" style={[styles.photo, styles.photoEmpty]} onPress={() => void take()}>
        <Icon name="camera" size={30} color={COLORS.primaryBright} />
        <Text style={stock.meta}>Add a photo</Text>
      </Pressable>
      {!!problem && <Text style={[stock.meta, { color: COLORS.danger }]}>{problem}</Text>}
    </View>
  );
}

/** The scan button starts over. Coming back from another page does not. */
export default function ScanScreen() {
  const { new: fresh } = useLocalSearchParams<{ new?: string }>();
  return <Scanner key={fresh ?? ""} />;
}

function Scanner() {
  const router = useRouter();
  const raw = useRef("");
  const [item, setItem] = useState<ScanItem | null>(null);
  const [size, setSize] = useState<string | null>(null);
  const [code, setCode] = useState("");
  const [unit, setUnit] = useState<string | null>(null);
  const [gone, setGone] = useState("");
  const [shelves, setShelves] = useState<StockLocation[]>([]);
  const [mode, setMode] = useState<"move" | "receive" | null>(null);
  const [destination, setDestination] = useState<StockLocation | null>(null);
  const [source, setSource] = useState<string | null>(null);
  const [quantity, setQuantity] = useState(1);
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  const busy = useRef(false);
  const attempt = useAttempt();
  const undo = useUndo();

  function show(result: ScanLookup) {
    if (!result.item) return;
    setItem(result.item);
    setSize(result.size ?? null);
    setCode(result.code);
    setUnit(result.unit?.code ?? null);
    setGone(result.unit && result.unit.status !== "in_stock" && !result.item.units?.some(u => u.code === result.unit?.code)
      ? result.unit.status === "sold" ? "This one already sold" : "This one is marked gone" : "");
  }

  useFocusEffect(useCallback(() => {
    let active = true;
    const again = raw.current;
    // Same product, with whatever just changed: sold, added, moved.
    if (again) void refreshScanIndex().catch(() => false).then(() => lookupScan(again)).then(result => {
      if (active && raw.current === again) show(result);
    }).catch(() => {});
    async function load() {
      const rows = await listLocations();
      if (active) setShelves(rows);
    }
    void load().catch(() => {});
    void refreshScanIndex().then(load).catch(() => {});
    return () => { active = false; };
  }, []));

  const inSize = size ? item?.sizes?.find(s => s.size === size)?.quantity ?? 0 : undefined;
  const which = { ...(size ? { size } : {}), ...(unit ? { unit } : {}) };
  const places = (item?.levels ?? []).map(l => ({
    id: l.location_id, code: shelves.find(s => s.id === l.location_id)?.code ?? "Shelf", quantity: l.quantity,
  }));
  const loose = (item?.quantity ?? 0) - places.reduce((sum, p) => sum + p.quantity, 0);
  const sources = [...places, { id: null, code: "Not on a shelf", quantity: loose }].filter(p => p.quantity > 0);
  const current = sources.find(p => p.id === source);
  function choose(shelf: StockLocation) {
    if (mode === "move" && source === shelf.id) {
      setNote("Choose a different shelf.");
      return false;
    }
    setNote("");
    setDestination(shelf);
    return true;
  }

  /** True when the code did something useful; decides the beep. */
  async function scan(code: string): Promise<boolean> {
    if (busy.current) return false;
    const session = captureSession();
    setNote("");
    try {
      const result = await lookupScan(code);
      const shelf = result.location ?? shelves.find(s => s.code.toUpperCase() === code.toUpperCase());
      if (mode) {
        if (result.item) setNote("That is a product. Scan the shelf.");
        else if (shelf) return choose(shelf);
        else setNote("Shelf not found.");
        return false;
      } else if (result.item) {
        raw.current = code;
        show(result);
        void listLocations().then(setShelves).catch(() => {});
      } else if (shelf) {
        router.push({ pathname: "/inventory/location", params: { id: shelf.id } });
      } else {
        // New to us: whatever this barcode is known as anywhere is filled in already.
        const known = await resolveScan(code, undefined, session).catch(() => null);
        if (!setNewItem({ upc: code, fields: known?.fields }, session)) return false;
        router.push("/inventory/new");
      }
      return true;
    } catch (err) {
      setNote(errorMessage(err, "Could not find that code."));
      return false;
    }
  }

  async function photograph() {
    const session = captureSession();
    setNote("");
    try {
      const shot = await takeItemPhoto();
      if (!shot || !setNewItem(shot, session)) return;
      router.push("/inventory/new");
    } catch (err) {
      setNote(photoError(err));
    }
  }

  async function save(body: Omit<MovementPayload, "client_request_id">, reversing = false) {
    if (busy.current) return;
    busy.current = true;
    setSaving(true);
    const payload = { ...body, client_request_id: attempt(body) };
    try {
      const { pending } = await recordMovement(payload);
      attempt({});
      setItem(null);
      setMode(null);
      setDestination(null);
      setNote(pending ? pendingNote : reversing ? "Move undone" : body.kind === "receive" ? `Received ${body.quantity}` : "");
      if (body.kind === "move" && !reversing) {
        undo.run({
          message: `Moved ${body.quantity} to ${destination?.code}`,
          apply: () => {}, commit: async () => {},
          revert: () => void save({ ...body, from_location_id: body.to_location_id, to_location_id: body.from_location_id }, true),
        });
      }
    } catch (err) {
      setNote(errorMessage(err, "Could not save stock."));
    } finally {
      busy.current = false;
      setSaving(false);
    }
  }

  return (
    <View style={{ flex: 1 }}>
      <ScrollView keyboardShouldPersistTaps="handled" contentContainerStyle={stock.page}>
        {!saving && (!item || (mode && !destination)) && (
          <CodeReader auto big hint={mode ? "Point at the shelf's sticker" : "Point at a barcode or sticker"} onCode={scan} />
        )}
        {!item && !saving && (
          <View style={{ gap: SPACING.sm }}>
            <Text accessibilityRole="header" style={stock.title}>No barcode?</Text>
            <View style={stock.row}>
              <Tile icon="camera" label="Take a photo" onPress={() => void photograph()} />
              <Tile icon="create" label="Type it in" onPress={() => { setNewItem({}); router.push("/inventory/new"); }} />
              <Tile icon="document-text" label="Google Sheet or Excel" onPress={() => router.push("/inventory/import")} />
            </View>
          </View>
        )}
        {!!note && <Text accessibilityLiveRegion="polite" style={stock.text}>{note}</Text>}
        {item && !mode && (
          <Card style={{ gap: 10 }}>
            <View style={stock.row}>
              <Icon name={gone ? "alert-circle" : "checkmark-circle"} size={gone ? 28 : 20} color={gone ? COLORS.danger : COLORS.success} />
              <Text style={gone ? [stock.title, { color: COLORS.danger }] : [stock.text, { color: COLORS.textMuted }]}>{gone || "Product identified"}</Text>
            </View>
            <View style={stock.row}>
              <Photo key={item.id} id={item.id} />
              <View style={{ flex: 1, gap: 2 }}>
                <Text style={{ ...TYPE.title, color: COLORS.text }}>{item.name}</Text>
                <Text style={stock.meta}>{[size ? `Size ${size}` : item.size, item.color, item.sku].filter(Boolean).join(" · ") || "No SKU"}</Text>
                <Text style={stock.meta}>{size || unit ? code : item.rsq_code || "No sticker yet"}</Text>
                <Text style={stock.title}>{formatCurrency(item.expected_sell_price)}</Text>
              </View>
            </View>
            {shelves.length > 0 && <View style={[stock.row, { flexWrap: "wrap" }]}>
              {places.map(p => <Text key={p.id} style={stock.place}>{p.code}: {p.quantity}</Text>)}
              {(loose > 0 || !places.length) && <Text style={[stock.place, stock.loose]}>Not on a shelf: {loose}</Text>}
            </View>}
            <View style={stock.row}>
              {[[size ? `Left in ${size}` : "In stock", inSize ?? item.quantity], ["Cost", formatCurrency(item.buy_price)], ["Sold", item.sold]].map(([label, value]) => (
                <View key={label} style={stock.stat}>
                  <Text style={stock.title}>{value}</Text>
                  <Text style={stock.meta}>{label}</Text>
                </View>
              ))}
            </View>
            <Button label="Sell it" leadingIcon="cash-outline" size="lg" disabled={!!gone || !(inSize ?? item.quantity)}
              onPress={() => router.push({ pathname: "/inventory/sale", params: { add: item.id, ...which, at: String(Date.now()) } })} />
            <Button label="Add inventory" variant="secondary" leadingIcon="add" onPress={() => {
              if (item.sizes?.length || isOnline()) router.push({ pathname: "/inventory/restock", params: { id: item.id, ...(size ? { size } : {}) } });
              else { setMode("receive"); setSource(null); setQuantity(1); }
            }} />
            <Button label="Print label" variant="secondary" leadingIcon="print-outline"
              onPress={() => router.push({ pathname: "/inventory/label", params: { id: item.id, ...which } })} />
            {shelves.length > 0 && <Button label={places.length ? "Put on another shelf" : "Put on a shelf"} variant="secondary" leadingIcon="file-tray-stacked-outline"
              disabled={!sources.length} onPress={() => {
                setMode("move");
                setSource(sources[0].id);
                setQuantity(sources[0].quantity);
              }} />}
            <Button label="Open the full page" variant="secondary" leadingIcon="open-outline"
              onPress={() => router.push({ pathname: "/inventory/[id]", params: { id: item.id } })} />
            {(!!unit || !!item.units?.length) && <Button label="See every single one" variant="secondary" leadingIcon="finger-print-outline"
              onPress={() => router.push({ pathname: "/inventory/units", params: { id: item.id } })} />}
            <Button label="Scan the next one" variant="ghost" leadingIcon="scan-outline" onPress={() => { raw.current = ""; setItem(null); }} />
          </Card>
        )}
        {item && mode && (
          <>
            <Text style={stock.title}>{item.name}</Text>
            {mode === "move" && sources.length > 1 && (
              <>
                <Text style={stock.text}>Move from</Text>
                {sources.map(p => <Button key={p.id ?? "loose"} label={`${p.code} (${p.quantity})`}
                  variant={source === p.id ? "primary" : "secondary"} disabled={saving}
                  onPress={() => { setSource(p.id); setQuantity(p.quantity); if (destination?.id === p.id) setDestination(null); }} />)}
              </>
            )}
            {destination ? <Text style={stock.title}>To {destination.code}</Text> : (
              <>
                <Text style={stock.text}>{mode === "receive" ? "Which shelf? You can skip this" : "Choose a shelf"}</Text>
                {shelves.filter(s => s.id !== source).map(s => (
                  <Button key={s.id} label={s.code} variant="secondary" onPress={() => choose(s)} />
                ))}
              </>
            )}
            {(destination || mode === "receive") && (
              <>
                <Quantity key={source} name={item.name} value={quantity} min={1}
                  max={mode === "move" ? current?.quantity : undefined} onChange={setQuantity} />
                <Button label="Confirm" loading={saving} onPress={() => void save({
                  kind: mode, item_id: item.id, from_location_id: source, to_location_id: destination?.id ?? null, quantity,
                })} />
              </>
            )}
            <Button label="Cancel" variant="secondary" disabled={saving} onPress={() => {
              setMode(null); setDestination(null); setNote(""); attempt({});
            }} />
          </>
        )}
      </ScrollView>
      <UndoBar state={undo} />
    </View>
  );
}

function Tile({ icon, label, onPress }: { icon: IconName; label: string; onPress: () => void }) {
  return (
    <Pressable accessibilityRole="button" accessibilityLabel={label} style={({ pressed }) => [styles.tile, pressed && { opacity: 0.7 }]} onPress={onPress}>
      <Icon name={icon} size={28} color={COLORS.primaryBright} />
      <Text style={styles.tileText}>{label}</Text>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  photo: { width: 112, height: 112, borderRadius: RADII.md },
  photoEmpty: { alignItems: "center", justifyContent: "center", gap: 4, backgroundColor: COLORS.cardAlt, borderWidth: 1, borderColor: COLORS.borderStrong },
  tile: {
    flex: 1, minHeight: 104, alignItems: "center", justifyContent: "center", gap: SPACING.xs, padding: SPACING.xs,
    borderRadius: RADII.md, borderWidth: 1, borderColor: COLORS.border, backgroundColor: COLORS.card,
  },
  tileText: { ...TYPE.footnote, fontWeight: "700", color: COLORS.text, textAlign: "center" },
});
