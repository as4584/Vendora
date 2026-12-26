import { useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  View,
  Text,
  ScrollView,
  TouchableOpacity,
  StyleSheet,
  ActivityIndicator,
  Alert,
  Image, Pressable,
  Platform,
} from "react-native";
import { useFocusEffect, useLocalSearchParams, useRouter } from "expo-router";
import * as ImagePicker from "expo-image-picker";
import { PriceSources } from "../../../components/PriceSources";
import { WhichOneIsIt, EditHint } from "../../../components/WhichOneIsIt";
import { itemProfit } from "../../../services/profit";
import * as api from "../../../services/api";
import { StockxItemCard } from "../../../components/Stockx";
import { Ionicons } from "@expo/vector-icons";
import { ActionButton, Card, HeaderTitle, Icon, Pill, SectionLabel } from "../../../components/ui";
import * as Clipboard from "expo-clipboard";
import { SkeletonDetail } from "../../../components/Skeleton";
import { peekSnapshot } from "../../../services/offline/snapshot";
import { EbayListingCard } from "../../../components/EbayListingCard";
import { Button, triggerHaptic } from "../../../components/Button";
import { EbayCompsCard } from "../../../components/EbayCompsCard";
import { ProUpsell, isProRequired } from "../../../components/ProUpsell";
import { COLORS, SPACING } from "../../../theme/tokens";
import { estimateRange, formatCompactDate, formatCurrency, pricingKey, resolveQty, resolvedPhoto, sizeBreakdown, SOURCE_LABELS, STATUS_LABELS } from "../../../utils/inventory";
import { errorMessage } from "../../../services/errors";
import { LinkedBarcodes } from "../../../components/LinkedBarcodes";
import { ResqloCode } from "../../../components/ResqloCode";
import { StockHistory } from "../../../components/StockHistory";

const VALID_TRANSITIONS: Record<string, string[]> = {
  in_stock: ["listed", "sold"],
  listed: ["sold", "in_stock"],
  sold: ["shipped", "paid"],
  shipped: ["paid"],
  paid: ["archived"],
  archived: [],
};

export default function ItemDetailScreen() {
  const { id } = useLocalSearchParams<{ id: string }>();
  const { push, replace } = useRouter();
  // Paint at once from the inventory list this item was tapped in, then refresh.
  const [item, setItem] = useState<api.InventoryItem | null>(
    () => peekSnapshot<{ items: api.InventoryItem[] }>("inventory:list")?.items.find((i) => i.id === id) ?? null,
  );
  const [activity, setActivity] = useState<api.InventoryActivityEntry[]>([]);
  const [transactions, setTransactions] = useState<api.Transaction[]>([]);
  const [invoices, setInvoices] = useState<api.InvoiceData[]>([]);
  const [loading, setLoading] = useState(true);
  const generation = useRef(0);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [activePhoto, setActivePhoto] = useState<"front" | "back">("front");
  const [photoUploading, setPhotoUploading] = useState(false);
  const [dismissedId, setDismissedId] = useState<string>();
  const [savingPrice, setSavingPrice] = useState(false);
  const [publishing, setPublishing] = useState(false);
  const [refunding, setRefunding] = useState<string | null>(null);

  const loadItem = useCallback(async () => {
    const request = ++generation.current;
    setLoading(true);
    setLoadError(null);
    if (!id) {
      setLoadError("This item link is missing an inventory ID.");
      setLoading(false);
      return;
    }
    try {
      const nextItem = await api.getItem(id);
      if (request !== generation.current) return;
      setItem(nextItem);
      setLoading(false);

      const [nextActivity, nextTransactions, nextInvoices] = await Promise.allSettled([
        api.getItemActivity(nextItem.id),
        api.listTransactions({ itemId: nextItem.id, perPage: 10 }),
        api.listInvoices({ inventoryItemId: nextItem.id, perPage: 10 }),
      ]);
      if (request !== generation.current) return;
      if (nextActivity.status === "fulfilled") setActivity(nextActivity.value);
      if (nextTransactions.status === "fulfilled") setTransactions(nextTransactions.value.items);
      if (nextInvoices.status === "fulfilled") setInvoices(nextInvoices.value.items);
    } catch (err) {
      if (request !== generation.current) return;
      setLoadError(errorMessage(err, "Could not load this item."));
      setLoading(false);
    }
  }, [id]);

  useFocusEffect(useCallback(() => {
    void loadItem();
    return () => {
      generation.current++;
      setLoading(true);
    };
  }, [loadItem]));

  const uploadPhoto = async (side: "front" | "back", uri: string) => {
    setPhotoUploading(true);
    try {
      const updated = await api.uploadItemPhotos(
        item!.id,
        side === "front" ? uri : undefined,
        side === "back" ? uri : undefined
      );
      // Without signal it waits on this phone: show it anyway.
      setItem(updated ?? { ...item!, [side === "front" ? "photo_front_url" : "photo_back_url"]: uri });
    } catch (err) {
      Alert.alert("Upload failed", errorMessage(err, "Could not update the item photo."));
    } finally {
      setPhotoUploading(false);
    }
  };

  const pickPhotoForSide = async (side: "front" | "back") => {
    const permission = await ImagePicker.requestMediaLibraryPermissionsAsync();
    if (permission.status !== "granted") {
      Alert.alert("Permission required", "Allow photo library access to update item photos.");
      return;
    }
    const result = await ImagePicker.launchImageLibraryAsync({
      mediaTypes: ImagePicker.MediaTypeOptions.Images,
      allowsEditing: Platform.OS !== "web",
      aspect: [1, 1],
      quality: 0.8,
      base64: true,
    });
    if (!result.canceled && result.assets[0]) {
      const asset = result.assets[0];
      const dataUrl = asset.base64 ? `data:image/jpeg;base64,${asset.base64}` : asset.uri;
      uploadPhoto(side, dataUrl);
    }
  };

  const confirmRefund = (transaction: api.Transaction) => Alert.alert(
    "Refund this sale?",
    `${formatCurrency(transaction.gross_amount)} comes off your sales and ${transaction.quantity} unit${transaction.quantity === 1 ? "" : "s"} go back in stock.`,
    [
      { text: "Cancel", style: "cancel" },
      {
        text: "Refund",
        style: "destructive",
        onPress: async () => {
          setRefunding(transaction.id);
          try {
            await api.refundTransaction(transaction.id);
            await loadItem();
          } catch (err) {
            Alert.alert("Refund failed", errorMessage(err, "Could not refund this sale."));
          } finally {
            setRefunding(null);
          }
        },
      },
    ],
  );

  const handleTransition = async (status: string) => {
    try {
      const updated = await api.updateItemStatus(item!.id, status);
      setItem(updated);
    } catch (err) {
      Alert.alert("Status update failed", errorMessage(err, "Could not update item status."));
    }
  };

  const handleDelete = async () => {
    Alert.alert("Delete item", "It leaves your inventory. You can bring it back for 30 days from More, Recently deleted.", [
      { text: "Cancel", style: "cancel" },
      {
        text: "Delete",
        style: "destructive",
        onPress: async () => {
          try {
            await api.deleteItem(item!.id);
            replace("/(tabs)/inventory");
          } catch (err) {
            Alert.alert("Delete failed", errorMessage(err, "Could not delete this item."));
          }
        },
      },
    ]);
  };

  const publishToLightspeed = async () => {
    setPublishing(true);
    try {
      const result = await api.pushItemToLightspeed(item!.id);
      Alert.alert("Published to Lightspeed", result.items_created ? "A linked Lightspeed catalog item was created." : "The linked Lightspeed catalog item was updated.");
    } catch (err) { Alert.alert("Publish failed", errorMessage(err, "Connect Lightspeed in Settings first.")); }
    finally { setPublishing(false); }
  };

  const variants = useMemo(() => {
    const raw = item?.custom_attributes?.variants;
    return Array.isArray(raw) ? raw : [];
  }, [item]);

  if (loading && !item) {
    return <SkeletonDetail testID="item-detail-loading" />;
  }

  if (loadError || !item) {
    return (
      <View testID="item-detail-error" style={styles.center}>
        <Text style={styles.errorTitle}>Couldn&apos;t load this item</Text>
        <Text style={styles.errorText}>{loadError || "Item not found."}</Text>
        <View style={styles.actionRow}>
          <ActionButton label="Retry" onPress={() => void loadItem()} compact />
          <ActionButton label="Back to Inventory" onPress={() => replace("/(tabs)/inventory")} tone="secondary" compact />
        </View>
      </View>
    );
  }

  const productKey = pricingKey(item);
  const qty = resolveQty(item);
  const canEstimate = !loading && !loadError && item.id === id && item.expected_sell_price == null;
  const ask = canEstimate && !!item.estimate_options?.length;
  const estimate = canEstimate && !ask ? item.estimate : null;
  const question = (
    <WhichOneIsIt key={item.id} item={item} onBusy={setSavingPrice}
      onStale={() => {
        setItem({ ...item, estimate: null, estimate_options: null });
        void loadItem();
      }}
      onAnswer={(updated, dismissed) => {
        setItem(updated);
        setDismissedId(dismissed ? item.id : undefined);
      }} />
  );
  const frontPhoto = resolvedPhoto(item, "front");
  const backPhoto = resolvedPhoto(item, "back");
  const currentPhoto = activePhoto === "front" ? frontPhoto : backPhoto;
  const availableTransitions = VALID_TRANSITIONS[item.status] || [];
  const sourceLabel = item.source ? SOURCE_LABELS[item.source] || item.source : "Manual";

  return (
    <ScrollView testID="item-detail-content" style={styles.container} contentContainerStyle={styles.content}>
      <HeaderTitle
        title={item.name}
        subtitle={`${item.category || "Inventory item"} • ${item.sku || "No SKU yet"}`}
        right={<ActionButton label="Edit" onPress={() => push({ pathname: "/(tabs)/inventory/edit", params: { id: item.id } })} tone="secondary" compact />}
      />

      <Card>
        <View style={styles.photoHeader}>
          <SectionLabel>Photos</SectionLabel>
          <View style={styles.photoSwitchRow}>
            <TouchableOpacity accessibilityLabel="Show front photo" accessibilityRole="button" onPress={() => setActivePhoto("front")}><Pill label="Front" tone={activePhoto === "front" ? "primary" : "neutral"} /></TouchableOpacity>
            <TouchableOpacity accessibilityLabel="Show back photo" accessibilityRole="button" onPress={() => setActivePhoto("back")}><Pill label="Back" tone={activePhoto === "back" ? "primary" : "neutral"} /></TouchableOpacity>
          </View>
        </View>

        <TouchableOpacity accessibilityLabel={`Update ${activePhoto} photo`} accessibilityRole="button" activeOpacity={0.88} onPress={() => pickPhotoForSide(activePhoto)}>
          {currentPhoto ? (
            <Image source={{ uri: currentPhoto }} style={styles.heroPhoto} resizeMode="cover" />
          ) : (
            <View style={[styles.heroPhoto, styles.photoFallback]}>
              <Ionicons name="camera-outline" size={28} color={COLORS.textSoft} />
              <Text style={styles.photoFallbackText}>{`Add ${activePhoto} photo`}</Text>
            </View>
          )}
          {photoUploading ? (
            <View style={styles.photoOverlay}><ActivityIndicator color={COLORS.text} /></View>
          ) : null}
        </TouchableOpacity>

        <View style={styles.photoThumbRow}>
          {[{ key: "front", uri: frontPhoto }, { key: "back", uri: backPhoto }].map((photo) => (
            <TouchableOpacity accessibilityLabel={`Show ${photo.key} thumbnail`} accessibilityRole="button" key={photo.key} onPress={() => setActivePhoto(photo.key as "front" | "back")}>
              {photo.uri ? (
                <Image source={{ uri: photo.uri }} style={[styles.thumbPhoto, activePhoto === photo.key && styles.thumbPhotoActive]} resizeMode="cover" />
              ) : (
                <View style={[styles.thumbPhoto, styles.photoFallback, activePhoto === photo.key && styles.thumbPhotoActive]}>
                  <Text style={styles.photoFallbackText}>{photo.key === "front" ? "Front" : "Back"}</Text>
                </View>
              )}
            </TouchableOpacity>
          ))}
        </View>
      </Card>

      {(() => {
        const p = itemProfit(item, transactions);
        const sold = p.kind === "realized";
        // Unknown is a dash, never $0: a missing price is not a price of nothing.
        const noCost = !sold && item.buy_price == null;
        const noProfit = !sold && (noCost || item.expected_sell_price == null);
        if (noCost && item.expected_sell_price == null) return null; // four dashes say nothing
        return (
          <Card>
            <View style={styles.metricStrip} testID="item-profit">
              <View style={styles.metricCell}>
                <Text style={styles.metricCellValue}>{noCost ? "—" : `$${p.cost.toFixed(0)}`}</Text>
                <Text style={styles.metricCellLabel}>Cost</Text>
              </View>
              <View style={styles.metricCellDivider} />
              <View style={styles.metricCell}>
                <Text style={styles.metricCellValue}>{sold ? `$${p.revenue.toFixed(0)}` : formatCurrency(item.expected_sell_price)}</Text>
                <Text style={styles.metricCellLabel}>{sold ? "Sold" : "List"}</Text>
              </View>
              <View style={styles.metricCellDivider} />
              <View style={styles.metricCell}>
                <Text style={[styles.metricCellValue, { color: noProfit ? COLORS.textMuted : p.profit >= 0 ? COLORS.success : COLORS.danger }]}>
                  {noProfit ? "—" : `${p.profit >= 0 ? "+" : "-"}$${Math.abs(p.profit).toFixed(0)}`}
                </Text>
                <Text style={styles.metricCellLabel}>{sold ? "Profit" : "Est. profit"}</Text>
              </View>
              <View style={styles.metricCellDivider} />
              <View style={styles.metricCell}>
                <Text style={[styles.metricCellValue, { color: COLORS.primaryBright }]}>{p.roi == null ? "—" : `${p.roi}%`}</Text>
                <Text style={styles.metricCellLabel}>ROI</Text>
              </View>
            </View>
            <Text testID="item-profit-note" style={styles.profitNote}>{p.note}</Text>
          </Card>
        );
      })()}

      {ask && question}
      {(item.estimate_hint || dismissedId === item.id) && !ask && !estimate && item.expected_sell_price == null && <EditHint id={item.id} text={item.estimate_hint} />}
      <Card>
        {estimate && (
          <View style={{ gap: SPACING.sm, marginBottom: SPACING.md }}>
            {question}
            <Text style={styles.summaryValue}>{estimateRange(estimate)}</Text>
            <Text style={styles.summaryLabel}>{estimate.source_name || (estimate.kind === "market" ? "Market prices" : estimate.kind === "store" ? `What ${estimate.listing_count} stores charge for a new one` : `From ${estimate.listing_count} eBay ${estimate.kind === "sold" ? "sold" : "asking"} prices`)}</Text>
            <PriceSources sources={estimate.sources} />
            <Button
              label={`Use ${formatCurrency(estimate.value).replace(/\.00$/, "")} as my price`}
              disabled={savingPrice}
              onPress={async () => {
                setSavingPrice(true);
                try {
                  setItem(await api.updateItem(item.id, { expected_sell_price: estimate.value }));
                } catch (err) {
                  Alert.alert("Could not save price", errorMessage(err, "Try again."));
                } finally {
                  setSavingPrice(false);
                }
              }}
            />
          </View>
        )}
        <SectionLabel>Stock summary</SectionLabel>
        <View style={styles.summaryGrid}>
          <View style={styles.summaryBlock}>
            <Text style={styles.summaryLabel}>Status</Text>
            <Text style={styles.summaryValue}>{STATUS_LABELS[item.status] || (item.status || "").toUpperCase()}</Text>
          </View>
          <View style={styles.summaryBlock}>
            <Text style={styles.summaryLabel}>Available</Text>
            <Text style={styles.summaryValue}>{qty}</Text>
          </View>
          <View style={styles.summaryBlock}>
            <Text style={styles.summaryLabel}>Ask</Text>
            <Text style={styles.summaryValue}>{formatCurrency(item.expected_sell_price)}</Text>
          </View>
          <View style={styles.summaryBlock}>
            <Text style={styles.summaryLabel}>Source</Text>
            <Text style={styles.summaryValue}>{sourceLabel}</Text>
          </View>
        </View>

        {qty === 0 ? (
          <View style={styles.pillRow}>
            <Pill label="Out of stock" tone="danger" />
          </View>
        ) : null}

        {!!sizeBreakdown(item) && <Text style={styles.detailLine}>Sizes: {sizeBreakdown(item)}</Text>}
        <Text style={styles.detailLine}>Buy {formatCurrency(item.buy_price)} • Last updated {formatCompactDate(item.updated_at)}</Text>
      </Card>

      <Card>
        <SectionLabel>{variants.length ? "Sizes in stock" : "Stock"}</SectionLabel>
        {!!item.custom_attributes?.check_sizes && (
          <Pressable accessibilityRole="button" style={styles.checkSizes} onPress={() => push(`/inventory/edit?id=${item.id}`)}>
            <Icon name="alert-circle" size={22} color={COLORS.warning} />
            <Text style={styles.checkSizesText}>One sold in another app and we don&apos;t know which size. Tap to check the sizes.</Text>
          </Pressable>
        )}
        <View style={styles.variantGrid}>
          {(variants.length ? variants : [{ size: item.size || "In stock", quantity: qty }]).map((variant: any, index: number) => (
            <View key={`${variant.size}-${index}`} style={[styles.variantCard, !variant.quantity && { opacity: 0.45 }]}>
              <Text style={styles.variantSize}>{variant.size}</Text>
              <Text style={styles.variantQty}>{variant.quantity || "Sold out"}</Text>
            </View>
          ))}
        </View>
        <View style={{ flexDirection: "row", gap: SPACING.sm, marginTop: SPACING.sm }}>
          <View style={{ flex: 1 }}>
            <Button testID="add-stock" label="Add inventory" leadingIcon="add" fullWidth
              onPress={() => push({ pathname: "/inventory/restock", params: { id: item.id } })} />
          </View>
          <View style={{ flex: 1 }}>
            <Button testID="print-item-label" label="Print label" variant="secondary" leadingIcon="print-outline" fullWidth
              onPress={() => push({ pathname: "/inventory/label", params: { id: item.id } })} />
          </View>
        </View>
        <Button testID="item-units" label={item.track_units ? "See every single one" : "Number every single one"} variant="ghost" leadingIcon="finger-print-outline"
          style={{ marginTop: SPACING.sm }} onPress={() => push({ pathname: "/inventory/units", params: { id: item.id } })} />
      </Card>
      <StockHistory key={`history-${item.id}`} itemId={item.id} version={item.updated_at} onChanged={() => void loadItem()} />

      <Card>
        <SectionLabel>Details</SectionLabel>
        <DetailRow label="SKU" value={item.sku || "Not set"} copy={!!item.sku} />
        <DetailRow label="Vendor" value={item.vendor_name || "Unassigned"} />
        <DetailRow label="Condition" value={item.condition || "Unknown"} />
        <DetailRow label="Color" value={item.color || "Not set"} />
        <DetailRow label="Barcode (UPC)" value={item.upc || "Not set"} copy={!!item.upc} />
        <DetailRow label="Notes" value={item.notes || "No notes"} />
      </Card>

      <ResqloCode itemId={item.id} />
      <LinkedBarcodes itemId={item.id} />

      <Card>
        <SectionLabel>Sales History</SectionLabel>
        {transactions.length === 0 ? (
          <Text style={styles.emptyText}>No completed sales are linked to this item yet.</Text>
        ) : (
          transactions.slice(0, 5).map((transaction) => (
            <View key={transaction.id} style={[styles.timelineRow, styles.saleRow]}>
              <View style={styles.saleText}>
                <Text style={styles.timelineTitle}>
                  {transaction.is_refund ? "REFUND" : (transaction.method || "sale").toUpperCase()}
                  {transaction.status === "refunded" ? " · REFUNDED" : ""}
                </Text>
                <Text style={styles.timelineMeta}>
                  {transaction.is_refund ? "-" : ""}{formatCurrency(transaction.gross_amount)} • Qty {transaction.quantity} • {formatCompactDate(transaction.created_at)}
                </Text>
              </View>
              {!transaction.is_refund && transaction.status === "completed" && !transaction.invoice_id ? (
                <Button
                  label="Refund"
                  size="sm"
                  variant="ghost"
                  accessibilityLabel={`Refund ${formatCurrency(transaction.gross_amount)} sale`}
                  loading={refunding === transaction.id}
                  onPress={() => confirmRefund(transaction)}
                />
              ) : null}
            </View>
          ))
        )}
      </Card>

      <MarketPricingCard key={productKey} item={item} publishing={publishing} publishToLightspeed={publishToLightspeed} />
      <StockxItemCard key={`stockx-${productKey}`} itemId={item.id} />

      <EbayCompsCard key={`ebay-${productKey}`} itemId={item.id} />

      <EbayListingCard item={item} available={qty} onChanged={() => void loadItem()} />

      <Card>
        <SectionLabel>Linked Invoices</SectionLabel>
        {invoices.length === 0 ? (
          <Text style={styles.emptyText}>No invoice line items are linked to this inventory item yet.</Text>
        ) : (
          invoices.slice(0, 5).map((invoice) => (
            <View key={invoice.id} style={styles.timelineRow}>
              <Text style={styles.timelineTitle}>{invoice.customer_name}</Text>
              <Text style={styles.timelineMeta}>
                {invoice.status.toUpperCase()} • {formatCurrency(invoice.total)} • {formatCompactDate(invoice.created_at)}
              </Text>
            </View>
          ))
        )}
      </Card>

      <Card>
        <SectionLabel>Activity Log</SectionLabel>
        {activity.length === 0 ? (
          <Text style={styles.emptyText}>No stock activity recorded yet.</Text>
        ) : (
          activity.slice(0, 8).map((entry) => (
            <View key={entry.id} style={styles.timelineRow}>
              <Text style={styles.timelineTitle}>
                {entry.event_type.replace(/_/g, " ")} • {entry.delta_quantity > 0 ? `+${entry.delta_quantity}` : entry.delta_quantity}
              </Text>
              <Text style={styles.timelineMeta}>
                After {entry.quantity_after} • {entry.source_type || "system"} • {formatCompactDate(entry.created_at)}
              </Text>
            </View>
          ))
        )}
      </Card>

      <Card>
        <SectionLabel>Actions</SectionLabel>
        <View style={styles.actionRow}>
          {availableTransitions.map((status) => (
            <ActionButton key={status} label={`Mark ${STATUS_LABELS[status] || status}`} onPress={() => handleTransition(status)} tone="secondary" compact />
          ))}
        </View>
        <View style={{ marginTop: SPACING.sm }}>
          <ActionButton label="Delete Item" onPress={handleDelete} tone="ghost" />
        </View>
      </Card>
    </ScrollView>
  );
}

function MarketPricingCard({ item, publishing, publishToLightspeed }: {
  item: api.InventoryItem;
  publishing: boolean;
  publishToLightspeed: () => void;
}) {
  const [market, setMarket] = useState<api.MarketPriceResult | null>(null);
  const [suggestion, setSuggestion] = useState<api.PricingSuggestion | null>(null);
  const [pricingLocked, setPricingLocked] = useState(false);
  const [pricingLoading, setPricingLoading] = useState(false);
  const mounted = useRef(false);
  useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const loadMarketPricing = async () => {
    setPricingLoading(true);
    try {
      const [nextMarket, nextSuggestion] = await Promise.all([
        api.getMarketPrice(item.name, item.upc || undefined),
        api.getPricingSuggestion(item.id).catch((err: any) => {
          if (isProRequired(err)) { setPricingLocked(true); return null; }
          throw err;
        }),
      ]);
      setMarket(nextMarket);
      setSuggestion(nextSuggestion);
    } catch (err) {
      if (mounted.current) Alert.alert("Market pricing unavailable", errorMessage(err, "Could not compare current pricing."));
    } finally {
      setPricingLoading(false);
    }
  };

  return (
    <Card>
      <SectionLabel>Market Pricing</SectionLabel>
      <Text style={styles.emptyText}>Compare external listings and your own sold history before changing the asking price.</Text>
      {suggestion ? <View style={styles.marketSummary}><Text style={styles.marketPrice}>{suggestion.suggested_price == null ? "More sales data needed" : formatCurrency(suggestion.suggested_price)}</Text><Pill label={`${suggestion.confidence.toUpperCase()} CONFIDENCE`} tone={suggestion.confidence === "high" ? "success" : "info"} /><Text style={styles.timelineMeta}>{suggestion.reason}</Text></View> : null}
      {pricingLocked ? <ProUpsell testID="pricing-upsell" message="Get a suggested price from your own sales history and margins. Price suggestions are part of Pro." /> : null}
      {market?.sources.map((source) => <View key={`${source.source}-${source.label}`} style={styles.detailRow}><Text style={styles.detailLabel}>{source.label}</Text><Text style={styles.detailValue}>{source.price == null ? "No match" : formatCurrency(source.price)}</Text></View>)}
      <View style={[styles.actionRow, { marginTop: SPACING.sm }]}><ActionButton label={pricingLoading ? "Checking..." : "Check Market Price"} onPress={loadMarketPricing} disabled={pricingLoading} tone="secondary" compact /><ActionButton label={publishing ? "Publishing..." : "Publish to Lightspeed"} onPress={publishToLightspeed} disabled={publishing} tone="secondary" compact /></View>
    </Card>
  );
}

function DetailRow({ label, value, copy = false }: { label: string; value: string; copy?: boolean }) {
  const [copied, setCopied] = useState(false);
  if (!copy) {
    return (
      <View style={styles.detailRow}>
        <Text style={styles.detailLabel}>{label}</Text>
        <Text style={styles.detailValue}>{value}</Text>
      </View>
    );
  }
  const onCopy = async () => {
    try {
      await Clipboard.setStringAsync(value);
      triggerHaptic("light");
      setCopied(true);
      setTimeout(() => setCopied(false), 1600);
    } catch {
      // Clipboard unavailable: nothing to do.
    }
  };
  return (
    <TouchableOpacity
      testID={`copy-${label === "SKU" ? "sku" : "upc"}`}
      accessibilityRole="button"
      accessibilityLabel={`${label} ${value}. Copy`}
      accessibilityHint="Copies to the clipboard"
      onPress={onCopy}
      style={styles.detailRow}
    >
      <Text style={styles.detailLabel}>{label}</Text>
      <View style={styles.copyValue}>
        <Text selectable style={styles.detailValue}>{value}</Text>
        <Icon name={copied ? "checkmark" : "copy-outline"} size={15} color={copied ? COLORS.success : COLORS.textSoft} />
        {copied ? <Text accessibilityLiveRegion="polite" style={styles.copiedText}>Copied</Text> : null}
      </View>
    </TouchableOpacity>
  );
}

const styles = StyleSheet.create({
  copyValue: { flexDirection: "row", alignItems: "center", gap: 6, flexShrink: 1 },
  copiedText: { color: COLORS.success, fontSize: 12, fontWeight: "600" },
  saleRow: { flexDirection: "row", alignItems: "center", gap: SPACING.sm },
  saleText: { flex: 1, minWidth: 0 },
  container: { flex: 1, backgroundColor: COLORS.bg },
  content: { padding: SPACING.lg, paddingBottom: 48, gap: SPACING.md },
  center: { flex: 1, alignItems: "center", justifyContent: "center", backgroundColor: COLORS.bg, padding: SPACING.lg, gap: SPACING.sm },
  errorTitle: { color: COLORS.text, fontSize: 18, fontWeight: "600" },
  errorText: { color: COLORS.textMuted, fontSize: 13, textAlign: "center", marginBottom: SPACING.sm },
  photoHeader: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", marginBottom: SPACING.sm },
  photoSwitchRow: { flexDirection: "row", gap: SPACING.xs },
  heroPhoto: { width: "100%", height: 260, borderRadius: 18, backgroundColor: COLORS.cardAlt, overflow: "hidden" },
  photoOverlay: {
    top: 0,
    right: 0,
    bottom: 0,
    left: 0,
    position: "absolute",
    alignItems: "center",
    justifyContent: "center",
    backgroundColor: "rgba(7,11,22,0.35)",
    borderRadius: 18,
  },
  photoFallback: { alignItems: "center", justifyContent: "center", gap: 8 },
  photoFallbackText: { color: COLORS.textMuted, fontSize: 13, fontWeight: "500" },
  photoThumbRow: { flexDirection: "row", gap: SPACING.sm, marginTop: SPACING.sm },
  thumbPhoto: { width: 64, height: 64, borderRadius: 14, borderWidth: 1, borderColor: COLORS.border, backgroundColor: COLORS.cardAlt },
  thumbPhotoActive: { borderColor: COLORS.primary, borderWidth: 2 },
  profitNote: { color: COLORS.textMuted, fontSize: 12, textAlign: "center", marginTop: SPACING.xs },
  metricStrip: { flexDirection: "row", alignItems: "center", justifyContent: "space-between" },
  metricCell: { flex: 1, alignItems: "center", gap: 3 },
  metricCellValue: { color: COLORS.text, fontSize: 16, fontWeight: "600" },
  metricCellLabel: { color: COLORS.textMuted, fontSize: 11, fontWeight: "600" },
  metricCellDivider: { width: 1, height: 30, backgroundColor: COLORS.border },
  summaryGrid: { flexDirection: "row", flexWrap: "wrap", gap: SPACING.sm, marginBottom: SPACING.sm },
  summaryBlock: {
    flex: 1,
    minWidth: 130,
    backgroundColor: COLORS.bgElevated,
    borderRadius: 14,
    borderWidth: 1,
    borderColor: COLORS.border,
    padding: SPACING.md,
  },
  summaryLabel: { color: COLORS.textMuted, fontSize: 12, fontWeight: "600" },
  summaryValue: { color: COLORS.text, fontSize: 18, fontWeight: "600", marginTop: 6 },
  pillRow: { flexDirection: "row", flexWrap: "wrap", gap: SPACING.xs, marginBottom: SPACING.sm },
  detailLine: { color: COLORS.textMuted, fontSize: 13, lineHeight: 20 },
  checkSizes: { flexDirection: "row", alignItems: "center", gap: SPACING.sm, minHeight: 48, marginBottom: SPACING.sm },
  checkSizesText: { color: COLORS.text, fontSize: 14, lineHeight: 20, flex: 1 },
  variantGrid: { flexDirection: "row", flexWrap: "wrap", gap: SPACING.sm },
  variantCard: {
    minWidth: 82,
    backgroundColor: COLORS.bgElevated,
    borderRadius: 14,
    borderWidth: 1,
    borderColor: COLORS.border,
    paddingVertical: SPACING.sm,
    paddingHorizontal: SPACING.md,
    alignItems: "center",
    gap: 4,
  },
  variantSize: { color: COLORS.text, fontSize: 14, fontWeight: "600" },
  variantQty: { color: COLORS.success, fontSize: 18, fontWeight: "600" },
  detailRow: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "flex-start",
    gap: SPACING.md,
    paddingVertical: 8,
    borderBottomWidth: 1,
    borderBottomColor: COLORS.border,
  },
  detailLabel: { color: COLORS.textSoft, fontSize: 12, fontWeight: "600" },
  detailValue: { color: COLORS.text, fontSize: 13, fontWeight: "600", flex: 1, textAlign: "right" },
  emptyText: { color: COLORS.textMuted, fontSize: 13, lineHeight: 20 },
  timelineRow: { paddingVertical: 8, borderBottomWidth: 1, borderBottomColor: COLORS.border },
  timelineTitle: { color: COLORS.text, fontSize: 14, fontWeight: "600" },
  timelineMeta: { color: COLORS.textMuted, fontSize: 12, marginTop: 4 },
  actionRow: { flexDirection: "row", flexWrap: "wrap", gap: SPACING.sm },
  marketSummary: { gap: SPACING.xs, marginTop: SPACING.sm },
  marketPrice: { color: COLORS.success, fontSize: 28, fontWeight: "600" },
});
