import { useState } from "react";
import { Alert, Linking, Pressable, Text, View } from "react-native";
import type { InventoryItem } from "../services/api";
import { COLORS, SPACING } from "../theme/tokens";
import { formatCurrency } from "../utils/inventory";

type Sources = NonNullable<InventoryItem["estimate"]>["sources"];
const months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ");

async function openPage(url: string) {
  try {
    await Linking.openURL(url);
  } catch {
    Alert.alert("Could not open this page.");
  }
}

export function PriceSources({ sources }: { sources?: Sources }) {
  const [expanded, setExpanded] = useState(false);
  if (!sources?.length) return null;

  return (
    <View style={{ gap: SPACING.sm }}>
      <Text accessibilityRole="header" style={{ color: COLORS.text, fontWeight: "700" }}>
        Where this price comes from
      </Text>
      {(expanded ? sources : sources.slice(0, 5)).map(({ name, price, url, date }, index) => {
        const [, month, day] = date?.split("-") ?? [];
        const updated = month && day ? `Updated ${months[Number(month) - 1]} ${Number(day)}` : "";
        const amount = formatCurrency(price).replace(/\.00$/, "");
        const link = url && /^https:\/\/[^\s/?#]+(?:[/?#]\S*)?$/i.test(url) ? url : null;
        const content = (
          <>
            <Text style={{ color: link ? COLORS.primaryBright : COLORS.text }}>{name} · {amount}</Text>
            {!!updated && <Text style={{ color: COLORS.textMuted }}>{updated}</Text>}
          </>
        );
        const key = `${name}-${index}`;
        return link ? (
          <Pressable key={key} accessibilityRole="link" accessibilityLabel={`${name}, ${amount}, ${updated}`}
            style={{ minHeight: 44, justifyContent: "center" }} onPress={() => openPage(link)}>
            {content}
          </Pressable>
        ) : <View key={key}>{content}</View>;
      })}
      {!expanded && sources.length > 5 && (
        <Pressable accessibilityRole="button" accessibilityLabel="Show all" onPress={() => setExpanded(true)}
          style={{ minHeight: 44, justifyContent: "center" }}>
          <Text style={{ color: COLORS.primaryBright }}>Show all</Text>
        </Pressable>
      )}
    </View>
  );
}
