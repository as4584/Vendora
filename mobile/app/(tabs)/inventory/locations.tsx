import { useCallback, useState } from "react";
import { Pressable, ScrollView, Text, TextInput, View } from "react-native";
import { useFocusEffect, useRouter } from "expo-router";
import { Button } from "../../../components/Button";
import { Card, Icon } from "../../../components/ui";
import { stock } from "../../../components/StockControls";
import { createLocation, createLocationGrid, listLocations, locationLabelsUrl, refreshScanIndex } from "../../../services/scanInventory";
import type { InventoryLabelLayout, StockLocation } from "../../../services/scanTypes";
import { getToken } from "../../../services/api";
import { errorMessage } from "../../../services/errors";
import { downloadAndShareRemote } from "../../../utils/fileActions";
import { COLORS } from "../../../theme/tokens";

const MAX_PRINT = 200;

export default function LocationsScreen() {
  const router = useRouter();
  const [rows, setRows] = useState<StockLocation[]>([]);
  const [query, setQuery] = useState("");
  const [form, setForm] = useState<"rack" | "single" | null>(null);
  const [code, setCode] = useState("");
  const [height, setHeight] = useState("3");
  const [width, setWidth] = useState("3");
  const [selected, setSelected] = useState<string[]>([]);
  const [layout, setLayout] = useState<InventoryLabelLayout>("large");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const rack = form === "rack";
  const prefix = code.trim().toUpperCase();
  const valid = !!prefix && (!rack || (/^\d+$/.test(height) && /^\d+$/.test(width) &&
    +height >= 1 && +height <= 26 && +width >= 1 && +width <= 50));

  useFocusEffect(useCallback(() => {
    let active = true;
    async function load() {
      const list = await listLocations();
      if (active) {
        setRows(list);
        setSelected(ids => ids.filter(id => list.some(s => s.id === id)));
      }
    }
    void load().catch(() => {});
    void refreshScanIndex().then(load).catch(() => {});
    return () => { active = false; };
  }, []));

  async function run(action: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setNote("");
    try { await action(); }
    catch (err) { setNote(errorMessage(err, "Could not finish. Try again.")); }
    finally { setBusy(false); }
  }
  async function create() {
    if (rack) {
      const result = await createLocationGrid(prefix, +height, +width);
      setNote(`${result.created.length} added, ${result.skipped.length} already there`);
    } else await createLocation(prefix);
    setForm(null);
    setQuery("");
    setRows(await listLocations());
  }
  async function print() {
    if (selected.length > MAX_PRINT) { setNote(`Print up to ${MAX_PRINT} shelves at a time.`); return; }
    await downloadAndShareRemote(locationLabelsUrl(selected, layout), "resqlo-shelves.pdf",
      await getToken(), "application/pdf", status => `Could not make the labels (${status}).`);
  }
  const visible = rows.filter(s => [s.code, s.name, s.barcode].join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  return (
    <ScrollView contentContainerStyle={stock.page} keyboardShouldPersistTaps="handled">
      {!!note && <Text style={stock.text}>{note}</Text>}
      {form ? (
        <Card style={{ gap: 10 }}>
          <Text style={stock.title}>{rack ? "Prefix" : "Shelf code"}</Text>
          <TextInput accessibilityLabel={rack ? "Prefix" : "Shelf code"} style={stock.input}
            autoCapitalize="characters" value={code} onChangeText={setCode} />
          {rack && (
            <>
              <Text style={stock.text}>Rows (1 to 26)</Text>
              <TextInput accessibilityLabel="Rows" style={stock.input} value={height} keyboardType="number-pad" onChangeText={setHeight} />
              <Text style={stock.text}>Columns (1 to 50)</Text>
              <TextInput accessibilityLabel="Columns" style={stock.input} value={width} keyboardType="number-pad" onChangeText={setWidth} />
              {valid && <Text style={stock.text}>{prefix}-A1 to {prefix}-{String.fromCharCode(64 + +height)}{width}, {+height * +width} shelves</Text>}
            </>
          )}
          <Button label={rack ? "Create rack" : "Save shelf"} disabled={!valid} loading={busy} onPress={() => void run(create)} />
          <Button label="Cancel" variant="secondary" disabled={busy} onPress={() => setForm(null)} />
        </Card>
      ) : (
        <>
          <Button label="Add a shelf" onPress={() => { setCode(""); setForm("single"); }} />
          <Button label="Add a rack" variant="secondary" onPress={() => { setCode("A01"); setForm("rack"); }} />
          <TextInput accessibilityLabel="Search shelves" style={stock.input} placeholder="Search shelves"
            placeholderTextColor={COLORS.textSoft} value={query} onChangeText={setQuery} />
          {selected.length > 0 && (
            <Card style={{ gap: 8 }}>
              <Text style={stock.title}>{selected.length} selected</Text>
              {(["large", "thermal", "sheet"] as const).map((id, i) => (
                <Button key={id} label={["Large 3 x 2", "Thermal", "Sheet"][i]} variant={layout === id ? "primary" : "secondary"}
                  onPress={() => setLayout(id)} />
              ))}
              <Button label="Print labels" loading={busy} onPress={() => void run(print)} />
              <Button label="Clear selection" variant="secondary" onPress={() => setSelected([])} />
            </Card>
          )}
          {!visible.length && <Text style={stock.text}>{rows.length ? "No shelves match." : "Add your first shelf to give stock a home."}</Text>}
          {visible.map(s => (
            <View style={stock.row} key={s.id}>
              <Pressable accessibilityRole="checkbox" accessibilityLabel={`Select ${s.code}`}
                accessibilityState={{ checked: selected.includes(s.id) }} style={{ padding: 12, minHeight: 44 }}
                onPress={() => setSelected(ids => ids.includes(s.id) ? ids.filter(id => id !== s.id) : [...ids, s.id])}>
                <Icon name={selected.includes(s.id) ? "checkbox" : "square-outline"} color={COLORS.text} />
              </Pressable>
              <Pressable accessibilityRole="button" accessibilityLabel={`Open ${s.code}`} style={{ flex: 1, minHeight: 52 }}
                onPress={() => router.push({ pathname: "/inventory/location", params: { id: s.id } })}>
                <Text style={stock.title}>{s.code} {s.name}</Text>
                <Text style={stock.text}>{s.units} units, {s.products} products</Text>
              </Pressable>
            </View>
          ))}
        </>
      )}
    </ScrollView>
  );
}
