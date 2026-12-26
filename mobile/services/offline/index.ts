/**
 * Public surface for the offline layer + one-time sync wiring.
 */
import { initNetwork, isOnline, subscribeNetwork } from "./net";
import { flushInBackground, flushOutbox, getSyncState, subscribeSync } from "./inventory";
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
  retryFailedSync,
  dismissFailedSync,
  rememberCheckout,
  forgetCheckout,
  queuePhotos,
  cacheDashboard,
  readCachedDashboard,
  isTempId,
} from "./inventory";
export type { FailedSync } from "./inventory";
export { peekSnapshot, loadSnapshot, saveSnapshot } from "./snapshot";
export { setSender } from "./sender";

const MAX_RETRY_MS = 60_000;
let stopSync: (() => void) | null = null;

/**
 * Start connectivity tracking and drain the outbox whenever we come back
 * online. Idempotent — safe to call from the app root on every mount.
 */
export function initOfflineSync({ retryMs = 3_000 } = {}): () => void {
  void loadConMode();
  if (stopSync) return stopSync;
  const stopNet = initNetwork();

  // Flush on every offline→online transition.
  const stopConnectivity = subscribeNetwork((online) => {
    if (online) flushInBackground();
  });
  const stopSession = subscribeSession(flushInBackground);

  // A request can drop without the phone ever reporting "offline", so there is no
  // reconnect to react to. While anything is waiting, keep trying, less and less often.
  let timer: ReturnType<typeof setTimeout> | undefined;
  let delay = retryMs;
  let stopped = false;
  const retryPending = async () => {
    if (timer || stopped) return;
    const pending = await getSyncState().then((s) => s.pending, () => 0);
    if (timer || stopped) return;
    if (!pending) {
      delay = retryMs;
      return;
    }
    timer = setTimeout(() => {
      delay = Math.min(delay * 2, MAX_RETRY_MS);
      void flushOutbox().catch(() => undefined).finally(() => {
        timer = undefined;
        void retryPending();
      });
    }, delay);
  };
  const stopRetry = subscribeSync(() => void retryPending());
  void retryPending();
  // And attempt once now, in case we launched already-online with a backlog.
  if (isOnline()) flushInBackground();

  const stop = () => {
    if (stopSync !== stop) return;
    stopSync = null;
    stopped = true;
    clearTimeout(timer);
    stopRetry();
    stopNet();
    stopConnectivity();
    stopSession();
  };
  stopSync = stop;
  return stop;
}
