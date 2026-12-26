import { useState } from "react";
import { Pressable, ScrollView, StyleSheet, Text, View } from "react-native";
import { useRouter } from "expo-router";
import { modes, type ModeId } from "../config/modes";
import { feature } from "../config/features";
import { useCatalogAccess } from "../services/useCatalogAccess";
import { useWorkMode } from "../services/workMode";
import { COLORS, RADII, SPACING } from "../theme/tokens";
import { Icon } from "./ui";
import { BottomSheet } from "./BottomSheet";

export function ModePicker({ selected, onChoose }: { selected?: ModeId; onChoose: (id: ModeId) => void }) {
  return (
    <View style={styles.stack}>
      {modes.map(mode => (
        <Pressable key={mode.id} accessibilityRole="button" accessibilityLabel={mode.label}
          accessibilityHint={mode.helper} accessibilityState={{ selected: selected === mode.id }}
          style={[styles.choice, selected === mode.id && styles.active]} onPress={() => onChoose(mode.id)}>
          <Icon name={mode.icon} color={COLORS.primary} />
          <View style={styles.copy}>
            <Text style={styles.title}>{mode.label}</Text>
            <Text style={styles.body}>{mode.helper}</Text>
          </View>
          {selected === mode.id && <Icon name="checkmark" color={COLORS.primary} />}
        </Pressable>
      ))}
    </View>
  );
}

export function HomeTools() {
  const { mode, home, choose, ready } = useWorkMode();
  const admin = useCatalogAccess(home.includes("admin"));
  const shortcuts = [...new Set([...home, ...mode.home])].filter(id => id !== "admin" || admin).slice(0, 4);
  const router = useRouter();
  const [open, setOpen] = useState(false);
  return (
    <View style={styles.stack}>
      <Pressable accessibilityRole="button" accessibilityLabel={`Mode: ${mode.label}`}
        accessibilityState={{ expanded: open, disabled: !ready }} disabled={!ready}
        style={styles.trigger} onPress={() => setOpen(true)}>
        <Icon name={mode.icon} />
        <Text style={styles.title}>{mode.label}</Text>
        <Icon name="chevron-down" size={16} />
      </Pressable>
      <View style={styles.row}>
        {shortcuts.map(id => {
          const tool = feature(id);
          const label = "short" in tool ? tool.short : tool.label;
          return (
            <Pressable key={id} style={styles.tile} accessibilityRole="button" accessibilityLabel={label}
              onPress={() => router.push(tool.route)}>
              <Icon name={tool.icon} color={COLORS.primary} />
              <Text style={styles.caption}>{label}</Text>
            </Pressable>
          );
        })}
      </View>
      {open && (
        <BottomSheet visible onClose={() => setOpen(false)}>
          <ScrollView contentContainerStyle={styles.sheet}>
            <Text style={styles.body}>Same inventory, different tools up front. Switch any time.</Text>
            <ModePicker selected={mode.id} onChoose={id => { choose(id); setOpen(false); }} />
            <Pressable accessibilityRole="button" accessibilityLabel="Close" style={styles.trigger} onPress={() => setOpen(false)}>
              <Text style={styles.title}>Close</Text>
            </Pressable>
          </ScrollView>
        </BottomSheet>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  stack: { gap: SPACING.sm },
  sheet: { padding: SPACING.lg, gap: SPACING.md, paddingBottom: 40 },
  choice: { flexDirection: "row", alignItems: "center", padding: SPACING.md, gap: SPACING.sm,
    backgroundColor: COLORS.card, borderRadius: RADII.md, borderWidth: 1, borderColor: COLORS.border, minHeight: 44 },
  active: { borderColor: COLORS.primary },
  copy: { flex: 1 },
  title: { fontSize: 16, fontWeight: "600", color: COLORS.text, flexShrink: 1 },
  body: { fontSize: 14, color: COLORS.textMuted },
  trigger: { flexDirection: "row", gap: SPACING.sm, alignItems: "center", alignSelf: "flex-start", minHeight: 44 },
  row: { flexDirection: "row", flexWrap: "wrap", gap: SPACING.xs },
  tile: { flexGrow: 1, flexBasis: "22%", minWidth: 56, minHeight: 44, paddingVertical: SPACING.sm,
    alignItems: "center", backgroundColor: COLORS.card, borderRadius: RADII.md, gap: SPACING.xs },
  caption: { fontSize: 12, color: COLORS.text, textAlign: "center" },
});
