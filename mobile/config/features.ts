import type { IconName } from "../components/ui";

export const features = [
  { id: "import", label: "Bring in your inventory", short: "Import", helper: "Upload your Excel or CSV sheet, photos and all", icon: "cloud-upload-outline", route: "/inventory/import", search: "excel upload spreadsheet", group: "Inventory" },
  { id: "add", label: "Add or scan an item", short: "Add item", helper: "Point the camera at any barcode or {box} label", icon: "scan-outline", route: "/inventory/scan", search: "camera barcode", group: "Inventory" },
  { id: "sale", label: "Make a sale", short: "Sell", helper: "Scan it, set the price, done. Profit is tracked for you", icon: "cash-outline", route: "/inventory/sale", search: "checkout sell", group: "Inventory" },
  { id: "scan", label: "Scan", short: "Scan", helper: "Find, sell or add inventory", icon: "scan-outline", route: "/inventory/scan", search: "receive move barcode", group: "Inventory" },
  { id: "locations", label: "Shelves", helper: "Organize and count stock", icon: "grid-outline", route: "/inventory/locations", search: "warehouse count racks", group: "Inventory" },
  { id: "prices", label: "Add prices", helper: "Optional: what {many} sell for and what you paid", icon: "cash-outline", route: "/inventory/add-costs?field=price", search: "cost price", group: "Inventory" },
  { id: "labels", label: "Labels", helper: "Print stickers you can scan to sell", icon: "pricetags-outline", route: "/inventory/labels", search: "tags print", group: "Inventory" },
  { id: "deleted", label: "Recently deleted", short: "Deleted", helper: "Deleted something by mistake? Bring it back", icon: "arrow-undo-outline", route: "/inventory/deleted", search: "undo restore trash recover", group: "Inventory" },
  { id: "customers", label: "Customers", helper: "Who bought what, and how much they spent", icon: "people-outline", route: "/customers", search: "buyers clients", group: "Selling" },
  { id: "invoices", label: "Invoices", helper: "Send a receipt with your logo", icon: "receipt-outline", route: "/inventory/invoices", search: "receipts", group: "Selling" },
  { id: "trade", label: "Trade", helper: "Swap {many}, plus cash either way, in one step", icon: "swap-horizontal-outline", route: "/inventory/trade", search: "swap exchange", group: "Selling" },
  { id: "show", label: "Show Summary", short: "Show", helper: "After an event: cash, profit and best sellers", icon: "storefront-outline", route: "/settings/show-summary", search: "events shows", group: "Selling" },
  { id: "analytics", label: "Advanced Analytics", short: "Analytics", helper: "What sells, what sits, and what you made", icon: "bar-chart-outline", route: "/settings/analytics", search: "reports sales", group: "Your numbers" },
  { id: "aging", label: "Not Selling", helper: "{Many} sitting too long, with one-tap price drops", icon: "hourglass-outline", route: "/inventory/aging", search: "aging discounts", group: "Your numbers" },
  { id: "tax", label: "Tax Pack", helper: "Year-end profit, ready for your accountant", icon: "document-text-outline", route: "/settings/tax-pack", search: "accountant taxes", group: "Your numbers" },
  { id: "sync", label: "Sync Center", helper: "Link Square, Clover, eBay, StockX or Sheets", icon: "sync-outline", route: "/settings/sync-center", search: "integrations connect", group: "Connect & scan" },
  { id: "rules", label: "Barcode Rules", helper: "Use your store's own tags? Teach the scanner here", icon: "barcode-outline", route: "/settings/barcode-rules", search: "scanner tags", group: "Connect & scan" },
  { id: "settings", label: "Settings", helper: "Your name, logo, password and connected apps", icon: "settings-outline", route: "/settings", search: "account profile", group: "Account & help" },
  { id: "billing", label: "Plans & Billing", helper: "Your plan and payments", icon: "card-outline", route: "/settings/subscription", search: "payments subscription", group: "Account & help" },
  { id: "support", label: "Support", helper: "Stuck? Message us and a real person helps", icon: "help-buoy-outline", route: "/settings/support", search: "help contact", group: "Account & help" },
  { id: "admin", label: "Catalog Admin", helper: "Fix wrong entries in the Resqlo catalog", icon: "construct-outline", route: "/settings/catalog-admin", search: "catalog corrections", group: "Admin" },
  { id: "batch", label: "Batch scan", helper: "Scan many {many} at once", icon: "barcode-outline", route: "/inventory/batch-scan", search: "bulk receive", group: "Inventory" },
] as const satisfies readonly { id: string; label: string; short?: string; helper: string; icon: IconName; route: string; search: string; group: string }[];

export type Feature = typeof features[number];
export type FeatureId = Feature["id"];
export function feature(id: FeatureId) {
  return features.find(tool => tool.id === id)!;
}
