/** What the scanner already knows about something new, handed to the New Item screen. Photos are too big for a link. */
import type { ScanFields } from "./smartScan";
import { captureSession, isCurrentSession } from "./session";

export interface NewItemDraft { upc?: string; photo?: string; fields?: ScanFields }
let waiting: { draft: NewItemDraft; owner: string | null } | null = null;

/** `session` is the one the scan started in: signing out meanwhile drops it. */
export function setNewItem(draft: NewItemDraft, session = captureSession()): boolean {
  if (!isCurrentSession(session)) return false;
  waiting = { draft, owner: session.ownerId ?? null };
  return true;
}
/** Each scan is used once, and only by the account that made it. */
export function takeNewItem(): NewItemDraft | null {
  const next = waiting;
  waiting = null;
  return next && next.owner === (captureSession().ownerId ?? null) ? next.draft : null;
}
