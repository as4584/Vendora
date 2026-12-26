/** One size with its count: the size tile from a shoe store next to a cart's - and + buttons. */
import type { ReactNode } from "react";
import { Pressable, StyleSheet, Text, TextInput, View } from "react-native";
import { IconButton } from "./Button";
import { COLORS, FONT_SCALE, RADII, SPACING, TYPE } from "../theme/tokens";

export function SizeRow({ size, note, count, max = 9999, selected, onPress, onCount, countLabel, children }: {
  size: string; note: string; count: number; max?: number; selected?: boolean; onPress?: () => void;
  onCount: (n: number) => void; countLabel: string; children?: ReactNode;
}) {
  const set = (n: number) => onCount(Math.max(0, Math.min(max, n)));
  const tile = (
    <View style={styles.tile}>
      <Text maxFontSizeMultiplier={FONT_SCALE.chrome} numberOfLines={1} adjustsFontSizeToFit style={styles.size}>{size}</Text>
    </View>
  );
  return (
    <View style={[styles.row, selected && styles.selected]}>
      {onPress ? (
        <Pressable onPress={onPress} accessibilityRole="button" accessibilityLabel={`Show label for ${size}`} accessibilityState={{ selected: !!selected }}>
          {tile}
        </Pressable>
      ) : tile}
      <View style={styles.middle}>
        <Text style={styles.note}>{note}</Text>
        {children}
      </View>
      <IconButton icon="remove" label={`Fewer ${countLabel}`} disabled={count <= 0} onPress={() => set(count - 1)} />
      <TextInput style={[styles.count, count > 0 && styles.countOn]} accessibilityLabel={`How many ${countLabel}`} keyboardType="number-pad"
        maxFontSizeMultiplier={FONT_SCALE.chrome} selectTextOnFocus value={String(count)}
        onChangeText={text => set(Number(text.replace(/\D/g, "")))} />
      <IconButton icon="add" label={`More ${countLabel}`} disabled={count >= max} onPress={() => set(count + 1)} />
    </View>
  );
}

const styles = StyleSheet.create({
  row: {
    flexDirection: "row", alignItems: "center", gap: SPACING.xs, padding: SPACING.xs, borderRadius: RADII.md,
    borderWidth: 2, borderColor: "transparent", backgroundColor: COLORS.card,
  },
  selected: { borderColor: COLORS.primary },
  tile: {
    width: 64, height: 52, borderRadius: RADII.sm, alignItems: "center", justifyContent: "center",
    paddingHorizontal: 4, backgroundColor: COLORS.cardAlt, borderWidth: 1, borderColor: COLORS.borderStrong,
  },
  size: { ...TYPE.title, color: COLORS.text },
  middle: { flex: 1, minWidth: 0 },
  note: { ...TYPE.footnote, color: COLORS.textMuted },
  count: { width: 48, height: 44, textAlign: "center", fontSize: 20, fontWeight: "700", color: COLORS.textSoft, padding: 0 },
  countOn: { color: COLORS.primaryBright },
});
