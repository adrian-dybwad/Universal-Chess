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
 * it), or is offered for an http board, where a certificate cannot be the
 * cause.
 */

describe('certificateSetupUrl', () => {
  it.each([
    ['https://dgt-64-zero-2w.local', 'http://dgt-64-zero-2w.local/'],
    ['https://dgt-64-zero-2w.local:8443/app', 'http://dgt-64-zero-2w.local/'],
    ['https://dgt-64-zero-2w', 'http://dgt-64-zero-2w/'],
    ['HTTPS://Board.Local', 'http://board.local/'],
  ])('maps %s to the HTTP setup page %s', (apiUrl, expected) => {
    // The setup page is the board's root over plain HTTP; it has no other
    // address. Inputs are the names the certificate covers (<hostname> and
    // <hostname>.local). Failure: the result keeps https, a port, or a path,
    // or changes the name, so the link misses nginx's port-80 setup page.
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
