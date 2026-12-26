import { Tabs, useRouter } from "expo-router";
import { View, StyleSheet, Text, TouchableOpacity } from "react-native";
import { COLORS, FONT_SCALE } from "../../theme/tokens";
import { GlassBlur } from "../../components/Backdrop";
import { screenLayout } from "../../components/FreshEachVisit";
import { Icon, type IconName } from "../../components/ui";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { useAuth } from "../../context/auth";

function renderTabIcon(name: IconName, nameActive: IconName) {
  const TabIcon = ({ focused }: { focused: boolean }) => (
    <Icon name={focused ? nameActive : name} size={24} color={focused ? COLORS.primaryBright : COLORS.textSoft} />
  );
  TabIcon.displayName = `TabIcon(${String(name)})`;
  return TabIcon;
}

/** The big center button: always a fresh scan. */
function ScanFab() {
  const router = useRouter();
  return (
    <TouchableOpacity style={styles.fabWrap} activeOpacity={0.85} accessibilityRole="button" accessibilityLabel="Scan"
      onPress={() => router.navigate({ pathname: "/inventory/scan", params: { new: String(Date.now()) } })}>
      <View style={styles.fab}>
        <Icon name="scan" size={28} color="#FFFFFF" />
      </View>
    </TouchableOpacity>
  );
}

/** Pages opened from another page. They go back to where you were, not to a tab's start. */
const MAIN = ["dashboard", "inventory/index", "inventory/scan", "more"];
export function BackButton() {
  const router = useRouter();
  return (
    <TouchableOpacity accessibilityRole="button" accessibilityLabel="Back" hitSlop={8} style={styles.back}
      onPress={() => router.canGoBack() ? router.back() : router.navigate("/inventory")}>
      <Icon name="chevron-back" size={26} color={COLORS.text} />
    </TouchableOpacity>
  );
}
export function headerLeft(route: { name: string; params?: object }) {
  // Quick Sale is a tab, unless something was sent to it to sell.
  const page = route.name === "inventory/sale" ? !!(route.params as { add?: string } | undefined)?.add : !MAIN.includes(route.name);
  return page ? () => <BackButton /> : undefined;
}

export default function TabsLayout() {
  const { isAuthenticated, user } = useAuth();
  const insets = useSafeAreaInsets();
  const bottomInset = Math.max(insets.bottom, 10);
  // Keep the root navigator mounted for redirect, but do not retain the
  // private tab tree (drafts, customer rows, and scan UI) across accounts.
  if (!isAuthenticated || !user?.id) return null;

  return (
    <Tabs
      key={user.id}
      backBehavior="history"
      screenLayout={screenLayout}
      screenOptions={({ route }) => ({
        headerLeft: headerLeft(route),
        headerStyle: { backgroundColor: COLORS.bg },
        headerShadowVisible: false,
        headerTintColor: COLORS.text,
        headerTitleStyle: { fontWeight: "600", fontSize: 17 },
        // iPad / wide screens: keep content at a readable phone-to-tablet width.
        sceneStyle: { backgroundColor: "transparent", width: "100%", maxWidth: 760, alignSelf: "center" },
        // Frosted glass tab bar over the backdrop photo (not floating, so it
        // never covers the end of a scrolling list).
        tabBarBackground: () => <GlassBlur />,
        tabBarStyle: {
          backgroundColor: "transparent",
          borderTopColor: COLORS.border,
          borderTopWidth: 1,
          height: 70 + bottomInset,
          paddingTop: 6,
          paddingBottom: bottomInset,
        },
        tabBarActiveTintColor: COLORS.primaryBright,
        tabBarInactiveTintColor: COLORS.textSoft,
        tabBarLabelStyle: styles.tabLabel,
        // Dynamic Type: labels grow a little, but the fixed-height bar never clips them.
        tabBarLabel: ({ color, children }) => (
          <Text maxFontSizeMultiplier={FONT_SCALE.chrome} numberOfLines={1} style={[styles.tabLabel, { color }]}>
            {children}
          </Text>
        ),
        tabBarItemStyle: { paddingVertical: 2 },
      })}
    >
      <Tabs.Screen
        name="dashboard"
        options={{ title: "Home", headerShown: false, tabBarIcon: renderTabIcon("home-outline", "home") }}
      />
      <Tabs.Screen
        name="inventory/index"
        options={{ title: "Inventory", headerShown: false, tabBarIcon: renderTabIcon("cube-outline", "cube") }}
      />
      <Tabs.Screen
        name="inventory/scan"
        options={{ title: "", headerTitle: "Scan", tabBarButton: () => <ScanFab /> }}
      />
      <Tabs.Screen
        name="inventory/sale"
        options={{ title: "Sales", headerTitle: "Quick Sale", tabBarIcon: renderTabIcon("pricetag-outline", "pricetag") }}
      />
      <Tabs.Screen
        name="more"
        options={{ title: "More", headerTitle: "More", tabBarIcon: renderTabIcon("grid-outline", "grid") }}
      />

      {/* Hidden routes — reachable via More or in-app navigation */}
      <Tabs.Screen name="inventory/invoices" options={{ href: null, headerTitle: "Invoices" }} />
      <Tabs.Screen name="settings" options={{ href: null, headerShown: false }} />
      <Tabs.Screen name="inventory/[id]" options={{ href: null, headerTitle: "" }} />
      <Tabs.Screen name="inventory/edit" options={{ href: null, headerTitle: "Edit Item" }} />
      <Tabs.Screen name="inventory/invoice-preview" options={{ href: null, headerTitle: "Invoice Preview" }} />
      <Tabs.Screen name="inventory/components/ItemQuickSheet" options={{ href: null }} />
      <Tabs.Screen name="inventory/import" options={{ href: null, headerTitle: "Import Inventory" }} />
      <Tabs.Screen name="inventory/batch-scan" options={{ href: null, headerTitle: "Batch Scan" }} />
      <Tabs.Screen name="inventory/match" options={{ href: null, headerTitle: "Identify items" }} />
      <Tabs.Screen name="inventory/add-costs" options={{ href: null, headerTitle: "Add Prices" }} />
      <Tabs.Screen name="inventory/aging" options={{ href: null, headerTitle: "Not Selling" }} />
      <Tabs.Screen name="inventory/trade" options={{ href: null, headerTitle: "Trade" }} />
      <Tabs.Screen name="inventory/add" options={{ href: null, headerTitle: "All Details" }} />
      <Tabs.Screen name="inventory/new" options={{ href: null, headerTitle: "New Item" }} />
      <Tabs.Screen name="inventory/locations" options={{ href: null, headerTitle: "Shelves" }} />
      <Tabs.Screen name="inventory/location" options={{ href: null, headerTitle: "Shelf" }} />
      <Tabs.Screen name="inventory/labels" options={{ href: null, headerTitle: "Labels" }} />
      <Tabs.Screen name="inventory/label" options={{ href: null, headerTitle: "Print Label" }} />
      <Tabs.Screen name="inventory/restock" options={{ href: null, headerTitle: "Add Inventory" }} />
      <Tabs.Screen name="inventory/units" options={{ href: null, headerTitle: "Every Single One" }} />
      <Tabs.Screen name="inventory/deleted" options={{ href: null, headerTitle: "Recently Deleted" }} />
      <Tabs.Screen name="settings/sync-center" options={{ href: null, headerTitle: "Sync Center" }} />
      <Tabs.Screen name="settings/import-sales" options={{ href: null, headerTitle: "Import Sales" }} />
      <Tabs.Screen name="settings/subscription" options={{ href: null, headerTitle: "Plans & Billing" }} />
      <Tabs.Screen name="settings/analytics" options={{ href: null, headerTitle: "Advanced Analytics" }} />
      <Tabs.Screen name="settings/support" options={{ href: null, headerTitle: "Support" }} />
      <Tabs.Screen name="settings/show-summary" options={{ href: null, headerTitle: "Show Summary" }} />
      <Tabs.Screen name="settings/tax-pack" options={{ href: null, headerTitle: "Tax Pack" }} />
      <Tabs.Screen name="settings/barcode-rules" options={{ href: null, headerTitle: "Barcode Rules" }} />
      <Tabs.Screen name="settings/catalog-admin" options={{ href: null, headerTitle: "Catalog Admin" }} />
      <Tabs.Screen name="customers/index" options={{ href: null, headerTitle: "Customers" }} />
      <Tabs.Screen name="customers/[id]" options={{ href: null, headerTitle: "Customer" }} />
    </Tabs>
  );
}

const styles = StyleSheet.create({
  tabLabel: { fontSize: 11, fontWeight: "500" },
  back: { width: 44, height: 44, marginLeft: 6, alignItems: "center", justifyContent: "center" },
  fabWrap: {
    top: -18,
    justifyContent: "center",
    alignItems: "center",
    width: 64,
  },
  fab: {
    width: 56,
    height: 56,
    borderRadius: 28,
    backgroundColor: COLORS.primary,
    justifyContent: "center",
    alignItems: "center",
    borderWidth: 3,
    borderColor: COLORS.canvas,
  },
});
