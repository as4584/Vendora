import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, ScrollView, Text, View } from "react-native";
import { useFocusEffect, useLocalSearchParams, useRouter } from "expo-router";
import { ItemThumb } from "../../../components/ItemThumb";
import { Button } from "../../../components/Button";
import { Card } from "../../../components/ui";
import { CodeReader, pendingNote, Quantity, stock } from "../../../components/StockControls";
import { useAttempt } from "../../../components/useAttempt";
import { deleteLocation, getLocation, lookupScan, recordCount, refreshScanIndex } from "../../../services/scanInventory";
import type { LocationDetail } from "../../../services/scanTypes";
import { errorMessage } from "../../../services/errors";
import { getItem, type InventoryItem } from "../../../services/api";

const REFRESH_WAIT_MS = 4000;
type Photos = Map<string, Promise<InventoryItem>>;

function StockRow({ id, photos, children }: { id: string; photos: Photos; children: React.ReactNode }) {
  const [item, setItem] = useState<InventoryItem | null>(null);
  useEffect(() => {
    let active = true;
    let photo = photos.get(id);
    if (!photo) {
      if (photos.size >= 24) photos.delete(photos.keys().next().value!);
      photo = getItem(id);
      photos.set(id, photo);
      photo.catch(() => {
        if (photos.get(id) === photo) photos.delete(id);
      });
    }
    photo.then(value => { if (active) setItem(value); }, () => {});
    return () => { active = false; };
  }, [id, photos]);
  return (
    <View style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
      <ItemThumb item={item ?? {}} />
      <View style={{ flex: 1 }}>{children}</View>
    </View>
  );
}

type Line = { item_id: string; name: string; expected: number; counted: number };

export default function LocationScreen() {
  const { id } = useLocalSearchParams<{ id: string }>();
  const router = useRouter();
  const [photos] = useState<Photos>(() => new Map());
  const [detail, setDetail] = useState<LocationDetail | null>(null);
  const [lines, setLines] = useState<Line[] | null>(null);
  const [review, setReview] = useState(false);
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  const lock = useRef(false);
  const scroll = useRef<ScrollView>(null);
  const positions = useRef(new Map<string, number>());
  const attempt = useAttempt();

  useFocusEffect(useCallback(() => {
    let active = true;
    setLines(null);
    setReview(false);
    setDetail(null);
    const load = async () => {
      const row = await getLocation(id);
      if (active) setDetail(row);
    };
    void load().catch(() => setNote("Could not open shelf."));
    void refreshScanIndex().then(load).catch(() => {});
    return () => { active = false; };
  }, [id]));

  async function scan(code: string): Promise<boolean> {
    try {
      const { item } = await lookupScan(code);
      if (!item) { setNote("Scan a product to count it."); return false; }
      const y = positions.current.get(item.id);
      if (y !== undefined) scroll.current?.scrollTo({ y });
      setNote(item.name);
      setLines(previous => {
        if (!previous || previous.some(line => line.item_id === item.id)) return previous;
        return [{ item_id: item.id, name: item.name, expected: 0, counted: 1 }, ...previous];
      });
      return true;
    } catch (err) {
      setNote(errorMessage(err, "Could not read product."));
      return false;
    }
  }

  /** Expected numbers must be today's: a stale one would turn an old sale into a second correction. */
  async function startCount() {
    if (lock.current) return;
    lock.current = true;
    setSaving(true);
    setNote("");
    try {
      const slow = new Promise(resolve => setTimeout(resolve, REFRESH_WAIT_MS));
      await Promise.race([refreshScanIndex().catch(() => false), slow]);
      const fresh = await getLocation(id);
      if (!fresh) { setNote("This shelf was deleted."); return; }
      positions.current.clear();
      setDetail(fresh);
      setLines(fresh.items.map(({ item, quantity }) => ({
        item_id: item.id, name: item.name, expected: quantity, counted: quantity,
      })));
    } catch (err) {
      setNote(errorMessage(err, "Could not open shelf."));
    } finally {
      setSaving(false);
      lock.current = false;
    }
  }

  async function save() {
    if (lock.current || !lines) return;
    lock.current = true;
    setSaving(true);
    const body = { location_id: id, lines: lines.map(({ item_id, counted, expected }) => ({ item_id, counted, expected })) };
    try {
      const { pending } = await recordCount({ ...body, client_request_id: attempt(body) });
      attempt({});
      setLines(null);
      setReview(false);
      setNote(pending ? pendingNote : "Count saved");
      setDetail(await getLocation(id));
    } catch (err) {
      setNote(errorMessage(err, "Could not finish the count."));
    } finally {
      setSaving(false);
      lock.current = false;
    }
  }

  async function remove() {
    try {
      await deleteLocation(id);
      router.back();
    } catch (err) { setNote(errorMessage(err, "Could not delete shelf.")); }
  }

  const changes = lines?.filter(l => l.counted !== l.expected) ?? [];
  return (
    <ScrollView ref={scroll} contentContainerStyle={stock.page} keyboardShouldPersistTaps="handled">
      {!!note && <Text accessibilityLiveRegion="polite" style={stock.text}>{note}</Text>}
      {detail && (
        <>
          <Text style={stock.title}>{detail.location.code} {detail.location.name}</Text>
          {!lines ? (
            <>
              <Text style={stock.text}>{detail.location.units} units</Text>
              <Button label="Count this shelf" loading={saving} onPress={() => void startCount()} />
              {detail.items.map(({ item, quantity }) => (
                <Card key={item.id}><StockRow photos={photos} id={item.id}><Text numberOfLines={2} style={stock.text}>{item.name}: {quantity}</Text></StockRow></Card>
              ))}
              {!detail.location.units && (
                <>
                  <Text style={stock.text}>This shelf is empty.</Text>
                  <Button label="Delete shelf" variant="secondary" onPress={() => Alert.alert("Delete this shelf?", detail.location.code, [
                    { text: "Cancel", style: "cancel" }, { text: "Delete", style: "destructive", onPress: () => void remove() },
                  ])} />
                </>
              )}
            </>
          ) : review ? (
            <>
              <Text style={stock.title}>Changes</Text>
              {!changes.length && <Text style={stock.text}>Everything matches.</Text>}
              {changes.map(l => (
                <StockRow photos={photos} key={l.item_id} id={l.item_id}><Text numberOfLines={2} style={stock.text}>{l.name}: {l.expected} to {l.counted} ({l.counted > l.expected ? "+" : ""}{l.counted - l.expected})</Text></StockRow>
              ))}
              <Button label="Save count" disabled={!lines.length} loading={saving} onPress={() => void save()} />
              <Button label="Edit count" variant="secondary" disabled={saving} onPress={() => setReview(false)} />
            </>
          ) : (
            <>
              <CodeReader hint="Scan a product" onCode={scan} />
              {lines.map(line => (
                <View key={line.item_id} onLayout={e => positions.current.set(line.item_id, e.nativeEvent.layout.y)}>
                  <StockRow photos={photos} id={line.item_id}><Text numberOfLines={2} style={stock.title}>{line.name}</Text>
                  <Text style={stock.text}>Expected: {line.expected}</Text></StockRow>
                  <Quantity name={line.name} value={line.counted} onChange={counted =>
                    setLines(prev => prev?.map(l => l.item_id === line.item_id ? { ...l, counted } : l) ?? null)} />
                </View>
              ))}
              <Button label="Review count" disabled={!lines.length} onPress={() => { setReview(true); setNote(""); }} />
              <Button label="Cancel" variant="secondary" onPress={() => { setLines(null); setNote(""); attempt({}); }} />
            </>
          )}
        </>
      )}
    </ScrollView>
  );
}
