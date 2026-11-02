/**
 * Wait until the board's 443 presents the certificate a switch moves to.
 *
 * The board's record changes about half a second before nginx finishes
 * reloading, so a page that reloads when the record changes can still get the
 * certificate being left. Only the certificate a new connection to 443 is
 * given, which ``/api/tls/served`` reports, shows that the switch finished.
 */

export const SWITCH_POLL_INTERVAL_MS = 1000;
export const SWITCH_TIMEOUT_MS = 30000;

export type SwitchTarget = 'new' | 'old';

export type ServedCertificate = 'leaf' | 'probe' | 'unknown';

const TARGET_CERTIFICATE = {
  new: 'leaf',
  old: 'probe',
} satisfies Record<SwitchTarget, Exclude<ServedCertificate, 'unknown'>>;

/**
 * Poll ``readServing`` until it names ``target``'s certificate; false after
 * ``SWITCH_TIMEOUT_MS``. A poll that throws is retried, because nginx
 * reloads while the board switches.
 */
export async function waitForServed(
  target: SwitchTarget,
  readServing: () => Promise<ServedCertificate | null>,
): Promise<boolean> {
  const deadline = Date.now() + SWITCH_TIMEOUT_MS;
  while (Date.now() < deadline) {
    await new Promise((resolve) => window.setTimeout(resolve, SWITCH_POLL_INTERVAL_MS));
    try {
      if ((await readServing()) === TARGET_CERTIFICATE[target]) return true;
    } catch {
      // The board reloads nginx while switching; a dropped poll is retried.
    }
  }
  return false;
}
