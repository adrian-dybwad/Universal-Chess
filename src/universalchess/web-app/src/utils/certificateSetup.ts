/**
 * Where a browser that cannot reach the board over HTTPS can set up its certificate.
 *
 * A browser that no longer trusts the board's certificate fails every HTTPS
 * request to it, so the setup page must be reached over plain HTTP. nginx serves
 * the setup page on port 80 without redirecting to HTTPS.
 */

export const CERTIFICATE_SETUP_PATH = '/ca-install';

/**
 * The board's plain-HTTP setup page for an HTTPS API URL, or null.
 *
 * Null for an http board (no certificate is involved, so the hint would
 * misdirect) and for anything that does not parse as an https URL. The port
 * is dropped because the setup page is served on the default HTTP port, not on
 * the HTTPS one.
 */
export function certificateSetupUrl(apiUrl: string): string | null {
  let parsed: URL;
  try {
    parsed = new URL(apiUrl);
  } catch {
    return null;
  }
  if (parsed.protocol !== 'https:') return null;
  return `http://${parsed.hostname}${CERTIFICATE_SETUP_PATH}`;
}
