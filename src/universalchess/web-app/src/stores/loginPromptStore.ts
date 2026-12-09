/**
 * Requests the board refused for want of a login, held for the app's one login
 * dialog (`LoginPrompt`).
 *
 * Every component used to draw a dialog of its own, so a page whose reads were
 * refused together -- the Lichess tab reads the accounts, the ongoing games and
 * the challenges -- would stack one per read. Holding them here gives the page
 * one dialog, and one login re-runs all of them.
 *
 * Two kinds of request are held:
 *
 * - An action, from a button the user pressed. It always opens the dialog.
 * - A read a page makes as it loads. It opens the dialog unless the user has
 *   cancelled it on this page already; the page then shows its own Login
 *   button, and a Retry or a reconnect reading again does not cover the page a
 *   second time. Moving to another page asks again.
 *
 * Cancel drops everything held. Keeping a request would run it at the next
 * login, which the user gave for something else.
 */

export type LoginRetry = () => void | Promise<void>;

export interface HeldRequest {
  /** Sends the refused request again; run once the board accepts the login. */
  retry: LoginRetry;
  /** Undoes what was shown on the strength of the request; run on Cancel. */
  onAbandon?: () => void;
}

// Keyed so a request refused again replaces itself instead of running twice.
const held = new Map<object, HeldRequest>();
const listeners = new Set<() => void>();
let open = false;
let cancelledOnThisPage = false;

function setOpen(next: boolean): void {
  if (open === next) return;
  open = next;
  for (const listener of listeners) listener();
}

/** Hold an action the board refused, and open the dialog. */
export function holdActionForLogin(key: object, request: HeldRequest): void {
  held.set(key, request);
  setOpen(true);
}

/**
 * Hold a page read the board refused, and open the dialog, unless the user
 * cancelled it on this page. Resolves whether the read is held.
 */
export function holdReadForLogin(key: object, request: HeldRequest): boolean {
  if (cancelledOnThisPage) return false;
  held.set(key, request);
  setOpen(true);
  return true;
}

/** The board accepted the login: close the dialog and re-send every held request. */
export async function completeLogin(): Promise<void> {
  const requests = [...held.values()];
  held.clear();
  setOpen(false);
  for (const request of requests) await request.retry();
}

/** The user cancelled: close the dialog and drop every held request. */
export function cancelLogin(): void {
  const requests = [...held.values()];
  held.clear();
  cancelledOnThisPage = true;
  setOpen(false);
  for (const request of requests) request.onAbandon?.();
}

/** The user moved to another page, whose reads may ask for a login again. */
export function enterPage(): void {
  cancelledOnThisPage = false;
}

/** Forget everything held, without undoing it; for the dialog's mount and unmount. */
export function resetLoginPrompt(): void {
  held.clear();
  cancelledOnThisPage = false;
  setOpen(false);
}

export function isLoginPromptOpen(): boolean {
  return open;
}

export function subscribeLoginPrompt(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
