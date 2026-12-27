import { useCallback, useState } from "react";
import { Image, ScrollView, Text } from "react-native";
import { useFocusEffect, useRouter } from "expo-router";
import { WhichOneIsIt, EditHint } from "../../../components/WhichOneIsIt";
import { ActionButton } from "../../../components/ui";
import { listItems, type InventoryItem } from "../../../services/api";
import { COLORS, SPACING } from "../../../theme/tokens";

export default function IdentifyItems() {
  const [attempt, retry] = useState(0);
  return <Queue key={attempt} retry={() => retry(n => n + 1)} />;
}

function Queue({ retry }: { retry: () => void }) {
  const router = useRouter();
  const [items, setItems] = useState<InventoryItem[]>([]);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [hint, setHint] = useState(false);

  useFocusEffect(useCallback(() => {
    let active = true;
    async function load() {
      setState("loading");
      setHint(false);
      const queue: InventoryItem[] = [];
      try {
        for (let page = 1; active; page++) {
          const result = await listItems({ needsMatch: true, page });
          queue.push(...result.items.filter(i => i.estimate_options?.length));
          if (!result.items.length || page >= (result.pages ?? 1)) break;
        }
        if (active) {
          setItems(queue);
          setState("ready");
        }
      } catch {
        if (active) setState("error");
      }
    }
    void load();
    return () => { active = false; };
  }, []));

  const item = items[0];
  function next() {
    setHint(false);
    setItems(current => current[0]?.id === item.id ? current.slice(1) : current);
  }
  // One answer covers every identical item, so don't ask about those again.
  function answered(dismissed: boolean) {
    const same = (i?: InventoryItem) => JSON.stringify([i?.name.trim().toLowerCase(), i?.size, i?.color, i?.condition, i?.estimate_options]);
    setItems(([first, ...rest]) => [
      ...(dismissed && first ? [first] : []),
      ...rest.filter(i => same(i) !== same(first)),
    ]);
    setHint(dismissed);
  }

  return (
    <ScrollView key={item?.id} contentContainerStyle={{ padding: SPACING.md, gap: SPACING.md }}>
      {state === "loading" ? <Text style={{ color: COLORS.text }}>Loading…</Text>
        : state === "error" ? <ActionButton label="Couldn’t load items. Try again" onPress={retry} />
        : !item ? <>
          <Text style={{ color: COLORS.text, fontSize: 24 }}>All done</Text>
          <ActionButton label="Back to dashboard" onPress={() => router.navigate("/dashboard")} />
        </> : <>
          <Text accessibilityRole="header" style={{ color: COLORS.text, fontSize: 24, fontWeight: "700" }}>{item.name}</Text>
          <Text style={{ color: COLORS.textMuted }}>{items.length - Number(hint)} left</Text>
          {item.photo_front_url ? <Image source={{ uri: item.photo_front_url }} accessibilityLabel={`Your photo of ${item.name}`}
            resizeMode="contain" style={{ height: 240, borderRadius: 12 }} /> : null}
          {hint ? <>
            <EditHint id={item.id} />
            <ActionButton label="Next" onPress={next} />
          </> : <WhichOneIsIt item={item} onSkip={next} onStale={next}
            onAnswer={(_, dismissed) => answered(dismissed)} />}
        </>}
    </ScrollView>
  );
}