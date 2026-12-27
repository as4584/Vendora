/** What came in and when, each with its own Undo. Tapping the wrong thing is never permanent. */
import { useEffect, useState } from "react";
import { StyleSheet, Text, View } from "react-native";
import { Button } from "./Button";
import { Card, Icon, SectionLabel } from "./ui";
import { stock } from "./StockControls";
import { errorMessage } from "../services/errors";
import { listRestocks, undoRestock, type Restock } from "../services/variants";
import { COLORS, SPACING, TYPE } from "../theme/tokens";
import { formatShortDateTime } from "../utils/inventory";

const SHOWN = 3;

/** "2 of 10, 1 of 11" */
export const deliveryText = (lines: Restock["lines"]) =>
  lines.map(l => l.size ? `${l.quantity} of ${l.size}` : `${l.quantity}`).join(", ");

export function StockHistory({ itemId, version, onChanged }: { itemId: string; version: string; onChanged: () => void }) {
  const [rows, setRows] = useState<Restock[]>([]);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [all, setAll] = useState(false);

  useEffect(() => {
    let active = true;
    listRestocks(itemId).then(next => { if (active) setRows(next); }).catch(() => undefined);
    return () => { active = false; };
  }, [itemId, version]);

  if (!rows.length) return null;
  async function toggle(row: Restock) {
    setBusy(row.id);
    setError("");
    try {
      setRows(await undoRestock(itemId, row.id, !row.undone_at));
      onChanged();
    } catch (err) {
      setError(errorMessage(err, "Could not undo this. Try again."));
    } finally {
      setBusy("");
    }
  }
  return (
    <Card>
      <SectionLabel>What came in</SectionLabel>
      {!!error && <Text accessibilityLiveRegion="polite" style={styles.error}>{error}</Text>}
      {(all ? rows : rows.slice(0, SHOWN)).map(row => (
        <View key={row.id} style={styles.row}>
          <Icon name={row.undone_at ? "arrow-undo-outline" : "add-circle"} size={24} color={row.undone_at ? COLORS.textSoft : COLORS.success} />
          <View style={{ flex: 1 }}>
            <Text style={[stock.title, !!row.undone_at && styles.undone]}>+{row.quantity}</Text>
            <Text style={stock.meta}>{[row.lines.some(l => l.size) && deliveryText(row.lines), formatShortDateTime(row.created_at)].filter(Boolean).join(" · ")}</Text>
          </View>
          <Button label={row.undone_at ? "Put back" : "Undo"} size="sm" variant="secondary" leadingIcon={row.undone_at ? "refresh" : "arrow-undo"}
            accessibilityLabel={`${row.undone_at ? "Put back" : "Undo"} the ${row.quantity} added ${formatShortDateTime(row.created_at)}`}
            disabled={!!busy} loading={busy === row.id} onPress={() => void toggle(row)} />
        </View>
      ))}
      {rows.length > SHOWN && !all && <Button label={`Show all ${rows.length}`} variant="ghost" size="sm" onPress={() => setAll(true)} />}
    </Card>
  );
}

const styles = StyleSheet.create({
  row: {
    flexDirection: "row", alignItems: "center", gap: SPACING.sm, minHeight: 56,
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: COLORS.border,
  },
  undone: { textDecorationLine: "line-through", color: COLORS.textSoft },
  error: { ...TYPE.footnote, color: COLORS.danger, marginBottom: SPACING.xs },
});
