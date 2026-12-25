import { useEffect, useState } from "react";
import * as api from "../../services/api";
import { ScrollView, StyleSheet, Text, TouchableOpacity, View } from "react-native";
import { useRouter } from "expo-router";
import { Icon, IconCircle, SectionLabel, type IconName } from "../../components/ui";
import { COLORS, RADII, SPACING } from "../../theme/tokens";

type MoreLink = { label: string; helper: string; icon: IconName; route: string };
type Group = { title: string; links: MoreLink[] };

// Plain words, one job per row. Grouped by what the seller wants to do.
const START_STEPS: MoreLink[] = [
  { label: "1. Bring in your inventory", helper: "Upload your Excel or CSV sheet, photos and all", icon: "cloud-upload-outline", route: "/inventory/import" },
  { label: "2. Add or scan an item", helper: "Point the camera at any barcode or box label", icon: "scan-outline", route: "/inventory/add" },
  { label: "3. Make a sale", helper: "Scan it, set the price, done. Profit is tracked for you", icon: "cash-outline", route: "/inventory/sale" },
];

const GROUPS: Group[] = [
  {
    title: "Inventory",
    links: [
      { label: "Resqlo Scan", helper: "Find, receive or move stock", icon: "scan-outline", route: "/inventory/scan" },
      { label: "Shelves", helper: "Organize and count stock", icon: "grid-outline", route: "/inventory/locations" },
      { label: "Labels", helper: "Print price tags or inventory barcodes", icon: "pricetags-outline", route: "/inventory/labels" },
    ],
  },
  {
    title: "Selling",
    links: [
      { label: "Customers", helper: "Who bought what, and how much they spent", icon: "people-outline", route: "/customers" },
      { label: "Invoices", helper: "Send a receipt with your logo", icon: "receipt-outline", route: "/inventory/invoices" },
      { label: "Trade", helper: "Swap pairs, plus cash either way, in one step", icon: "swap-horizontal-outline", route: "/inventory/trade" },
      { label: "Show Summary", helper: "After an event: cash, profit and best sellers", icon: "storefront-outline", route: "/settings/show-summary" },
    ],
  },
  {
    title: "Your numbers",
    links: [
      { label: "Advanced Analytics", helper: "What sells, what sits, and what you made", icon: "bar-chart-outline", route: "/settings/analytics" },
      { label: "Not Selling", helper: "Pairs sitting too long, with one-tap price drops", icon: "hourglass-outline", route: "/inventory/aging" },
      { label: "Tax Pack", helper: "Year-end profit, ready for your accountant", icon: "document-text-outline", route: "/settings/tax-pack" },
    ],
  },
  {
    title: "Connect & scan",
    links: [
      { label: "Sync Center", helper: "Link Square, Clover, eBay, StockX or Sheets", icon: "sync-outline", route: "/settings/sync-center" },
      { label: "Barcode Rules", helper: "Use your store's own tags? Teach the scanner here", icon: "barcode-outline", route: "/settings/barcode-rules" },
    ],
  },
  {
    title: "Account & help",
    links: [
      { label: "Settings", helper: "Your name, logo, password and connected apps", icon: "settings-outline", route: "/settings" },
      { label: "Plans & Billing", helper: "Your plan and payments", icon: "card-outline", route: "/settings/subscription" },
      { label: "Support", helper: "Stuck? Message us and a real person helps", icon: "help-buoy-outline", route: "/settings/support" },
    ],
  },
];

const ADMIN_LINK: MoreLink = {
  label: "Catalog Admin", helper: "Fix wrong entries in the Resqlo catalog", icon: "construct-outline", route: "/settings/catalog-admin",
};

export default function MoreScreen() {
  const router = useRouter();
  const [admin, setAdmin] = useState(false);
  useEffect(() => {
    let cancelled = false;
    void api.isCatalogAdmin().then((yes) => {
      if (!cancelled) setAdmin(yes);
    });
    return () => {
      cancelled = true;
    };
  }, []);
  const groups = admin ? [...GROUPS, { title: "Admin", links: [ADMIN_LINK] }] : GROUPS;
  const row = (link: MoreLink, big = false) => (
    <TouchableOpacity
      key={link.route}
      style={[styles.row, big && styles.bigRow]}
      activeOpacity={0.85}
      accessibilityRole="button"
      accessibilityHint={link.helper}
      onPress={() => router.push(link.route)}
    >
      <IconCircle name={link.icon} />
      <View style={styles.rowText}>
        <Text style={[styles.rowLabel, big && styles.bigLabel]}>{link.label}</Text>
        <Text style={styles.rowHelper}>{link.helper}</Text>
      </View>
      <Icon name="chevron-forward" size={18} color={COLORS.textSoft} />
    </TouchableOpacity>
  );
  return (
    <ScrollView style={styles.container} contentContainerStyle={styles.content}>
      <View style={styles.startCard}>
        <Text style={styles.startTitle}>Start here</Text>
        <Text style={styles.startHelper}>Three steps and you&apos;re running.</Text>
        {START_STEPS.map((step) => row(step, true))}
      </View>
      {groups.map((group) => (
        <View key={group.title} style={styles.group}>
          <SectionLabel>{group.title}</SectionLabel>
          {group.links.map((link) => row(link))}
        </View>
      ))}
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
  startHelper: { color: COLORS.textMuted, fontSize: 14, marginBottom: SPACING.xs },
  row: {
    flexDirection: "row",
    alignItems: "center",
    gap: SPACING.md,
    backgroundColor: COLORS.card,
    borderRadius: RADII.lg,
    borderWidth: 1,
    borderColor: COLORS.border,
    padding: SPACING.md,
    minHeight: 64,
  },
  bigRow: { backgroundColor: COLORS.bg },
  rowText: { flex: 1, gap: 3 },
  rowLabel: { color: COLORS.text, fontSize: 16, fontWeight: "600" },
  bigLabel: { fontSize: 17 },
  rowHelper: { color: COLORS.textMuted, fontSize: 13 },
});
