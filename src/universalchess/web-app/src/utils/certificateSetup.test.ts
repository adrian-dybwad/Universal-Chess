import { describe, it, expect } from 'vitest';
import { certificateSetupUrl } from './certificateSetup';

/**
 * Guards the link the "Can't reach the board" card gives when the board is
 * reached over HTTPS.
 *
 * A browser that no longer trusts the board's certificate cannot load any HTTPS
 * page from it, so the link must be the board's plain-HTTP setup page on port
 * 80, which nginx serves without TLS. How a regression manifests: the link
 * keeps https or the HTTPS port (unreachable for exactly the browsers that need
 * it), loses the IPv6 brackets, or is offered for an http board, where a
 * certificate cannot be the cause.
 */

describe('certificateSetupUrl', () => {
  it.each([
    ['https://dgt-64-zero-2w.local', 'http://dgt-64-zero-2w.local/ca-install'],
    ['https://dgt-64-zero-2w.local:8443/app', 'http://dgt-64-zero-2w.local/ca-install'],
    ['https://192.168.20.115', 'http://192.168.20.115/ca-install'],
    ['https://[fe80::1]:443', 'http://[fe80::1]/ca-install'],
    ['HTTPS://Board.Local', 'http://board.local/ca-install'],
  ])('maps %s to the HTTP setup page %s', (apiUrl, expected) => {
    // Failure: the result keeps https or a port, drops IPv6 brackets, or keeps
    // the API path, so the link misses nginx's port-80 setup page.
    expect(certificateSetupUrl(apiUrl)).toBe(expected);
  });

  it.each([
    ['an http board', 'http://dgt.local'],
    ['a non-web scheme', 'javascript:alert(1)'],
    ['a malformed URL', 'not a url'],
    ['an empty string', ''],
  ])('offers no link for %s', (_label, apiUrl) => {
    // Failure: a link is built for a board where no certificate is involved, or
    // from input that is not a web URL at all.
    expect(certificateSetupUrl(apiUrl)).toBeNull();
  });
});
