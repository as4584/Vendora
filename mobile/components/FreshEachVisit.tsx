import { Fragment, type ReactElement } from "react";
import { useIsFocused } from "expo-router";

/**
 * Tab pages stay alive in the background and keep what they had. These must not: an edit form
 * would put the last item's sizes on the next one, and details would show old prices.
 * Pages holding work in progress (the cart, a scan pile, a trade, an invoice) are not here.
 */
const FRESH = [
  "inventory/edit", "inventory/invoice-preview", "customers/[id]", "settings/analytics", "settings/show-summary",
  "settings/subscription", "settings/sync-center", "settings/barcode-rules",
];

function OnlyWhileOpen({ params, children }: { params?: object; children: ReactElement }) {
  return useIsFocused() ? <Fragment key={JSON.stringify(params ?? {})}>{children}</Fragment> : null;
}

export function screenLayout({ route, children }: { route: { name: string; params?: object }; children: ReactElement }) {
  return FRESH.includes(route.name) ? <OnlyWhileOpen params={route.params}>{children}</OnlyWhileOpen> : children;
}
