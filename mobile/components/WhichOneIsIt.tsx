import { useRef, useState } from "react";
import { Image, Pressable, StyleSheet, Text, View } from "react-native";
import { useRouter } from "expo-router";
import { answerEstimate, type InventoryItem } from "../services/api";
import { COLORS, SPACING } from "../theme/tokens";
import { ActionButton, Card, Icon } from "./ui";

function Photo({ uri, size }: { uri?: string | null; size: number }) {
  const [failed, setFailed] = useState<string>();
  const style = { width: size, height: size, borderRadius: 8 };
  // The icon stays underneath, so a slow photo never looks like a hole.
  return (
    <View style={[style, styles.placeholder]}>
      <Icon name="image-outline" size={22} color={COLORS.textSoft} />
      {uri && uri !== failed ? (
        <Image source={{ uri }} style={[style, { position: "absolute" }]} onError={() => setFailed(uri)} />
      ) : null}
    </View>
  );
}

export function EditHint({ id, text }: { id: string; text?: string | null }) {
  const router = useRouter();
  return (
    <Card>
      <Text style={styles.title}>{text || "Add the brand and model to the name for a better match"}</Text>
      <ActionButton label="Edit item" onPress={() => router.push({ pathname: "/inventory/edit", params: { id } })} />
    </Card>
  );
}

type Props = {
  item: InventoryItem;
  onAnswer: (updated: InventoryItem, dismissed: boolean) => void;
  onStale: () => void;
  onSkip?: () => void;
  onBusy?: (busy: boolean) => void;
};

export function WhichOneIsIt({ item, onAnswer, onStale, onSkip, onBusy }: Props) {
  const sending = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const options = item.estimate_options;
  const estimate = item.estimate;

  async function send(id: string | null) {
    if (sending.current) return;
    sending.current = true;
    setBusy(true);
    onBusy?.(true);
    setError(false);
    try {
      const updated = await answerEstimate(item.id, id);
      onAnswer(updated, id === null);
    } catch (e) {
      const status = (e as { status?: number })?.status;
      if (status === 404 || status === 409) onStale();
      else setError(true);
    } finally {
      sending.current = false;
      setBusy(false);
      onBusy?.(false);
    }
  }

  function action(label: string, skip = false) {
    return (
      <Pressable accessibilityRole="button" accessibilityLabel={label} disabled={busy}
        style={styles.row} onPress={skip ? onSkip : () => send(null)}>
        <Text style={styles.link}>{label}</Text>
      </Pressable>
    );
  }

  return (
    <View style={{ opacity: busy ? 0.6 : 1 }}>
      {options?.length ? (
        <Card>
          <Text accessibilityRole="header" style={styles.heading}>{options.length === 1 ? "Is this it?" : "Which one is it? Tap it"}</Text>
          {options.map(option => {
            const price = option.price ? "about $" + Math.round(Number(option.price)) : "";
            return (
              <Pressable key={option.id} accessibilityRole="button" disabled={busy}
                accessibilityLabel={[option.title, price].filter(Boolean).join(", ")}
                style={styles.row} onPress={() => send(option.id)}>
                <Photo uri={option.image_url} size={64} />
                <View style={{ flex: 1 }}>
                  <Text style={styles.title}>{option.title}</Text>
                  {!!price && <Text style={styles.caption}>{price}</Text>}
                </View>
              </Pressable>
            );
          })}
          {options.length === 1 ? (
            <View style={{ gap: SPACING.sm }}>
              <ActionButton label="Yes, this is it" disabled={busy} onPress={() => send(options[0].id)} />
              <ActionButton label="No, something else" tone="secondary" disabled={busy} onPress={() => send(null)} />
            </View>
          ) : action("None of these")}
          {onSkip && action("Skip", true)}
        </Card>
      ) : estimate && (
        <View>
          {!!estimate.matched_title && (
            <View style={styles.row}>
              <Photo uri={estimate.matched_image} size={44} />
              <Text style={styles.caption}>Based on: {estimate.matched_title}</Text>
            </View>
          )}
          {action("Not this item?")}
        </View>
      )}
      {error && <Text accessibilityRole="alert" style={styles.title}>Couldn’t save. Check your connection and try again.</Text>}
    </View>
  );
}

const styles = StyleSheet.create({
  row: { flexDirection: "row", alignItems: "center", minHeight: 48, gap: SPACING.md, paddingVertical: SPACING.sm },
  placeholder: { alignItems: "center", justifyContent: "center", backgroundColor: COLORS.cardAlt },
  heading: { fontSize: 21, fontWeight: "700", color: COLORS.text },
  title: { fontSize: 17, color: COLORS.text },
  caption: { flexShrink: 1, color: COLORS.textMuted, fontSize: 15 },
  link: { color: COLORS.primaryBright, fontSize: 16 },
});