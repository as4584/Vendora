import { peekSnapshot } from "../../services/offline/snapshot";
import { useState } from "react";
import { useCatalogAccess } from "../../services/useCatalogAccess";
import { TextInput, ScrollView, StyleSheet, Text, TouchableOpacity, View } from "react-native";
import { useRouter } from "expo-router";
import { Icon, IconCircle, SectionLabel } from "../../components/ui";
import { COLORS, RADII, SPACING } from "../../theme/tokens";

import { features, feature, type Feature } from "../../config/features";
import { modes, wording } from "../../config/modes";
import { useWorkMode } from "../../services/workMode";

const groups = [...new Set(["Selling", ...features.map(tool => tool.group)])];
const start = [feature("import"), feature("add"), feature("sale")];

export default function MoreScreen() {
  const router = useRouter();
  const { mode, pins, toggle, ready } = useWorkMode();
  const admin = useCatalogAccess();
  const count = peekSnapshot<{ data: { total_items: number } }>("dashboard")?.data?.total_items;
  const [query, setQuery] = useState("");
  const starting = count == null ? mode.id === "everyday" : count === 0;
  const steps = starting ? start : [];
  const own = mode.more.map(feature).filter(tool => !steps.includes(tool));
  const tools = features.filter(tool => tool.id !== "admin" || admin);
  const term = query.trim().toLowerCase();
  const results = tools.filter(tool => [tool.label, tool.search, ...modes.map(m => wording(tool.helper, m.words))]
    .join(" ").toLowerCase().includes(term));
  const row = (tool: Feature, label: string = tool.label) => {
    const pinned = pins.includes(tool.id);
    const helper = wording(tool.helper, mode.words);
    return (
      <View key={tool.id} style={styles.row}>
        <TouchableOpacity style={styles.link} accessibilityRole="button" accessibilityLabel={tool.label}
          accessibilityHint={helper} onPress={() => router.push(tool.route)}>
          <IconCircle name={tool.icon} />
          <View style={styles.rowText}>
            <Text style={styles.rowLabel}>{label}</Text>
            <Text style={styles.rowHelper}>{helper}</Text>
          </View>
        </TouchableOpacity>
        <TouchableOpacity style={styles.pin} accessibilityRole="button" disabled={!ready}
          accessibilityLabel={`${pinned ? "Remove from Home" : "Add to Home"}: ${tool.label}`}
          accessibilityState={{ selected: pinned, disabled: !ready }}
          onPress={() => toggle(tool.id)}>
          <Icon name={pinned ? "star" : "star-outline"} color={COLORS.primary} />
        </TouchableOpacity>
      </View>
    );
  };
  return (
    <ScrollView style={styles.container} contentContainerStyle={styles.content} keyboardShouldPersistTaps="handled">
      <TextInput placeholder="Find a tool" accessibilityLabel="Find a tool" value={query}
        placeholderTextColor={COLORS.textSoft} onChangeText={setQuery} style={[styles.row, styles.rowLabel]} />
      {term ? (
        <>
          {results.map(tool => row(tool))}
          {!results.length && <Text style={styles.rowHelper}>No tools found. Try another word.</Text>}
        </>
      ) : (
        <>
          {starting && (
            <View style={styles.startCard}>
              <Text style={styles.startTitle}>Start here</Text>
              {steps.map((tool, index) => row(tool, `${index + 1}. ${tool.label}`))}
            </View>
          )}
          {own.length > 0 && (
            <View style={styles.group}>
              <SectionLabel>{mode.label}</SectionLabel>
              {own.map(tool => row(tool))}
            </View>
          )}
          {groups.map(group => {
            const remaining = tools.filter(tool => tool.group === group && !own.includes(tool) && !steps.includes(tool));
            return remaining.length > 0 && (
              <View key={group} style={styles.group}>
                <SectionLabel>{group}</SectionLabel>
                {remaining.map(tool => row(tool))}
              </View>
            );
          })}
        </>
      )}
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: COLORS.bg },
  content: { padding: SPACING.lg, gap: SPACING.lg },
  group: { gap: SPACING.sm },
  startCard: {
    gap: SPACING.sm,
    backgroundColor: COLORS.card,
    borderRadius: RADII.lg,
    borderWidth: 1,
    borderColor: COLORS.primary,
    padding: SPACING.md,
  },
  startTitle: { color: COLORS.text, fontSize: 20, fontWeight: "700" },
  row: {
    flexDirection: "row",
    alignItems: "center",
    gap: SPACING.md,
    backgroundColor: COLORS.card,
    borderRadius: RADII.lg,
    borderWidth: 1,
    borderColor: COLORS.border,
    padding: SPACING.sm,
    minHeight: 48,
  },
  link: { flex: 1, flexDirection: "row", alignItems: "center", gap: SPACING.sm, minHeight: 44 },
  pin: { width: 44, minHeight: 44, alignItems: "center", justifyContent: "center" },
  rowText: { flex: 1, gap: 3 },
  rowLabel: { color: COLORS.text, fontSize: 16, fontWeight: "600" },
  rowHelper: { color: COLORS.textMuted, fontSize: 13 },
});
