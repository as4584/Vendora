import type { IconName } from "../components/ui";
import type { FeatureId } from "./features";

const standard = { one: "item", many: "items", box: "package" };
type Mode = {
  id: string;
  label: string;
  helper: string;
  icon: IconName;
  home: readonly [FeatureId, FeatureId, FeatureId, FeatureId];
  more: readonly FeatureId[];
  words: typeof standard;
};

export const modes = [
  {
    id: "everyday", label: "Everyday", helper: "Count your stuff and sell it", icon: "home-outline",
    home: ["add", "sale", "prices", "import"], more: ["scan", "labels", "locations"], words: standard,
  },
  {
    id: "store", label: "Store", helper: "Shelves, labels and checkout", icon: "storefront-outline",
    home: ["locations", "labels", "sale", "prices"], more: ["locations", "labels", "prices", "sale"], words: standard,
  },
  {
    id: "reseller", label: "Reseller", helper: "Trades, shows and what sells", icon: "swap-horizontal-outline",
    home: ["trade", "sale", "show", "aging"], more: ["trade", "show", "aging", "analytics"],
    words: { one: "pair", many: "pairs", box: "box" },
  },
  {
    id: "warehouse", label: "Warehouse", helper: "Receive, move and count in bulk", icon: "cube-outline",
    home: ["scan", "batch", "locations", "labels"], more: ["scan", "batch", "locations", "rules"], words: standard,
  },
] as const satisfies readonly Mode[];

export type ModeId = typeof modes[number]["id"];

export function pluralBox(words: typeof standard) {
  return words.box === "box" ? "boxes" : words.box + "s";
}

export function wording(copy: string, words: typeof standard) {
  const names: Record<string, string> = {
    "{many}": words.many,
    "{Many}": words.many[0].toUpperCase() + words.many.slice(1),
    "{box}": words.box,
    "a pair": words.one === "item" ? "an item" : `a ${words.one}`,
    pairs: words.many,
  };
  return copy.replace(/\{Many\}|\{many\}|\{box\}|\ba pair\b|\bpairs\b/g, token => names[token]);
}
