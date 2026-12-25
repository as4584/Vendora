import { useCallback, useEffect, useRef, useState } from "react";
import { Image, ScrollView, Text, View } from "react-native";
import { useFocusEffect, useRouter } from "expo-router";
import { Button } from "../../../components/Button";
import { Card } from "../../../components/ui";
import { UndoBar, useUndo } from "../../../components/UndoBar";
import { UnknownBarcodeSheet } from "../../../components/UnknownBarcodeSheet";
import { CodeReader, pendingNote, Quantity, stock, useAttempt } from "../../../components/StockControls";
import * as api from "../../../services/api";
import { listLocations, lookupScan, recordMovement, refreshScanIndex } from "../../../services/scanInventory";
import type { MovementPayload, ScanItem, StockLocation } from "../../../services/scanTypes";
import { errorMessage } from "../../../services/errors";
import { formatCurrency } from "../../../utils/inventory";

function Photo({ id }: { id: string }) {
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    let active = true;
    api.getItem(id).then(item => {
      if (active) setUrl(item.photo_front_url || item.photo_back_url);
    }).catch(() => {});
    return () => { active = false; };
  }, [id]);
  return url ? <Image accessibilityLabel="Product photo" source={{ uri: url }} style={{ width: 90, height: 90 }} /> : null;
}

export default function ScanScreen() {
  const router = useRouter();
  const [item, setItem] = useState<ScanItem | null>(null);
  const [shelves, setShelves] = useState<StockLocation[]>([]);
  const [unknown, setUnknown] = useState<string | null>(null);
  const [mode, setMode] = useState<"move" | "receive" | null>(null);
  const [destination, setDestination] = useState<StockLocation | null>(null);
  const [source, setSource] = useState<string | null>(null);
  const [quantity, setQuantity] = useState(1);
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  const busy = useRef(false);
  const attempt = useAttempt();
  const undo = useUndo();

  useFocusEffect(useCallback(() => {
    let active = true;
    setItem(null);
    setMode(null);
    setDestination(null);
    setNote("");
    async function load() {
      const rows = await listLocations();
      if (active) setShelves(rows);
    }
    void load().catch(() => {});
    void refreshScanIndex().then(load).catch(() => {});
    return () => { active = false; };
  }, []));

  const places = (item?.levels ?? []).map(l => ({
    id: l.location_id, code: shelves.find(s => s.id === l.location_id)?.code ?? "Shelf", quantity: l.quantity,
  }));
  const loose = (item?.quantity ?? 0) - places.reduce((sum, p) => sum + p.quantity, 0);
  const sources = [...places, { id: null, code: "Not shelved", quantity: loose }].filter(p => p.quantity > 0);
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
        setItem(result.item);
        void listLocations().then(setShelves).catch(() => {});
      } else if (shelf) {
        router.push({ pathname: "/inventory/location", params: { id: shelf.id } });
      } else {
        setUnknown(code);
        return false;
      }
      return true;
    } catch (err) {
      setNote(errorMessage(err, "Could not find that code."));
      return false;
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
        {!unknown && !saving && (!item || (mode && !destination)) && (
          <CodeReader hint={mode ? "Scan the shelf" : "Scan a product or shelf"} onCode={scan} />
        )}
        {!!note && <Text accessibilityLiveRegion="polite" style={stock.text}>{note}</Text>}
        {item && !mode && (
          <Card style={{ gap: 10 }}>
            <Text style={stock.title}>Product identified</Text>
            <Photo key={item.id} id={item.id} />
            <Text style={stock.title}>{item.name}</Text>
            <Text style={stock.text}>Resqlo ID: {item.rsq_code || "None"}</Text>
            <Text style={stock.text}>SKU: {item.sku || "None"}</Text>
            {places.map(p => <Text key={p.id} style={stock.text}>{p.code}: {p.quantity}</Text>)}
            <Text style={stock.text}>Not shelved: {loose}</Text>
            <Text style={stock.text}>Price: {formatCurrency(item.expected_sell_price)}</Text>
            <Text style={stock.text}>In stock: {item.quantity}   Cost: {formatCurrency(item.buy_price)}   Sold: {item.sold}</Text>
            <Button label="Receive stock" onPress={() => { setMode("receive"); setSource(null); setQuantity(1); }} />
            <Button label="Sell item" disabled={!item.quantity} onPress={() => router.push({ pathname: "/inventory/sale", params: { add: item.id } })} />
            <Button label="Move" disabled={!sources.length} onPress={() => {
              setMode("move");
              setSource(sources[0].id);
              setQuantity(sources[0].quantity);
            }} />
            <Button label="Scan next product" variant="secondary" onPress={() => setItem(null)} />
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
                <Text style={stock.text}>{mode === "receive" ? "Shelf (optional)" : "Choose a shelf"}</Text>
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
      <UnknownBarcodeSheet code={unknown} onClose={() => setUnknown(null)}
        onLinked={linked => {
          setUnknown(null);
          void refreshScanIndex().catch(() => false).then(() => scan(unknown || linked.upc || ""));
        }}
        onAddNew={upc => { setUnknown(null); router.push({ pathname: "/inventory/add", params: { upc } }); }}
        onMakeRule={sample => { setUnknown(null); router.push({ pathname: "/settings/barcode-rules", params: { sample } }); }} />
    </View>
  );
}
