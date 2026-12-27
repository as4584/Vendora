import { useEffect, useState, useSyncExternalStore } from "react";
import { captureSession, subscribeSession } from "./session";
import * as api from "./api";

export function useCatalogAccess(check = true) {
  const session = useSyncExternalStore(subscribeSession, captureSession);
  const [admin, setAdmin] = useState<typeof session>();
  useEffect(() => {
    if (!check) return;
    let cancelled = false;
    void api.isCatalogAdmin().then((yes) => {
      if (!cancelled) setAdmin(yes ? session : undefined);
    });
    return () => {
      cancelled = true;
    };
  }, [session, check]);
  return admin === session;
}
