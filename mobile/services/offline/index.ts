/**
 * Public surface for the offline layer + one-time sync wiring.
 */
import { initNetwork, isOnline, subscribeNetwork } from "./net";
import { flushInBackground } from "./inventory";
import { loadConMode } from "../conMode";
import { subscribeSession } from "../session";

export { isOnline, markReachable, subscribeNetwork } from "./net";
export {
  cacheItemsFromServer,
  readScanChanges,
  noteStockChange,
  scanItem,
  recordStock,
  acceptScanDownload,
  cacheItemFromServer,
  offlineListItems,
  offlineGetItem,
  queueCreateItem,
  queueUpdateItem,
  queueQuickSale,
  queueSaleOrder,
  queueTrade,
  queueCreateInvoice,
  getPendingInvoices,
  getPendingInvoice,
  flushOutbox,
  flushInBackground,
  subscribeSync,
  getSyncState,
  getFailedSyncs,
  clearFailedSyncs,
  cacheDashboard,
  readCachedDashboard,
  isTempId,
} from "./inventory";
export type { FailedSync } from "./inventory";
export { peekSnapshot, loadSnapshot, saveSnapshot } from "./snapshot";
export { setSender } from "./sender";

let stopSync: (() => void) | null = null;

/**
 * Start connectivity tracking and drain the outbox whenever we come back
 * online. Idempotent — safe to call from the app root on every mount.
 */
export function initOfflineSync(): () => void {
  void loadConMode();
  if (stopSync) return stopSync;
  const stopNet = initNetwork();

  // Flush on every offline→online transition.
  const stopConnectivity = subscribeNetwork((online) => {
    if (online) flushInBackground();
  });
  const stopSession = subscribeSession(flushInBackground);
  // And attempt once now, in case we launched already-online with a backlog.
  if (isOnline()) flushInBackground();

  const stop = () => {
    if (stopSync !== stop) return;
    stopSync = null;
    stopNet();
    stopConnectivity();
    stopSession();
  };
  stopSync = stop;
  return stop;
}
