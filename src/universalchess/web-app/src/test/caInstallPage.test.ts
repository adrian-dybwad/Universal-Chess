// @vitest-environment jsdom
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { waitFor } from '@testing-library/react';

/**
 * Drives the plain-HTTP certificate install page (web/templates/ca_install.html)
 * with its own markup and inline script.
 *
 * The page cannot load the app bundle, so its trust checks run in an inline
 * script. The go button reports whether this browser trusts the board's
 * certificate, read from the readiness URL (an empty 204 served with that
 * certificate), and checks again when the user comes back to the page after
 * installing it elsewhere.
 *
 * The template is rendered with a minimal stand-in for Jinja: `t('key', ...)`
 * becomes the key itself, a few named values come from RENDER_VALUES, and
 * `{% %}` tags are dropped. Any other expression throws, so a new template
 * value has to be given here before these tests can pass.
 */

const TEMPLATE_PATH = join(dirname(fileURLToPath(import.meta.url)), '../../../web/templates/ca_install.html');
const READY_URL = 'https://dgt-test.local:8444/tls-ready';
const STATUS_URL = '/api/tls/legacy';

const LABEL_UNKNOWN = 'ca_install.go';
const LABEL_INSTALLED = 'ca_install.go_installed';
const LABEL_NOT_INSTALLED = 'ca_install.go_not_installed';

function renderTemplateBody(values: Record<string, string>): { body: string; script: string } {
  const html = readFileSync(TEMPLATE_PATH, 'utf8');
  const script = /<script>([\s\S]*?)<\/script>/.exec(html)?.[1];
  if (script === undefined) throw new Error('ca_install.html has no inline script');
  const bodyMatch = /<body>([\s\S]*?)<script>/.exec(html);
  if (!bodyMatch) throw new Error('ca_install.html has no body');
  const body = bodyMatch[1]
    .replace(/\{%[\s\S]*?%\}/g, '')
    .replace(/\{\{\s*([\s\S]*?)\s*\}\}/g, (_match, expression: string) => {
      const key = /^t\('([^']+)'/.exec(expression)?.[1];
      if (key !== undefined) return key;
      if (expression in values) return values[expression];
      throw new Error(`no test value for template expression: ${expression}`);
    });
  return { body, script };
}

function renderValues(readyUrl: string): Record<string, string> {
  return {
    legacy_probe_url: '',
    legacy_status_url: STATUS_URL,
    "'true' if bridge_active else 'false'": 'false',
    ready_url: readyUrl,
    legacy_common_name: '',
    trust_anchor_sha256_display: '',
    ios_profiles_path: '',
    ios_trust_path: '',
    android_file: '',
    chrome_browser: '',
    chrome_tool: '',
    chrome_packages: '',
    firefox_browser: '',
    firefox_path: '',
  };
}

// Whether the next readiness fetch completes (trusted) or is refused (untrusted).
let trusted: boolean;
let readyFetches: number;
let releaseReady: (() => void) | null;

function stubFetch(holdReady = false): void {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url === READY_URL) {
        // The handshake's answer is fixed when it starts, as in a browser.
        const answer = trusted;
        readyFetches += 1;
        if (holdReady) await new Promise<void>((resolve) => (releaseReady = resolve));
        if (!answer) throw new TypeError('Failed to fetch');
        return new Response(null, { status: 204 });
      }
      if (url === STATUS_URL) return new Response(JSON.stringify({ probe_listening: false }), { status: 200 });
      throw new Error(`unexpected fetch: ${url}`);
    })
  );
}

// A browser gives every page load fresh globals; jsdom shares window and
// document across tests, so the listeners each page adds are removed after it.
const pageListenerRemovals: Array<() => void> = [];

function openPage(readyUrl = READY_URL): void {
  const { body, script } = renderTemplateBody(renderValues(readyUrl));
  const page = new DOMParser().parseFromString(body, 'text/html');
  document.body.replaceChildren(...Array.from(page.body.childNodes));
  const windowAdds = vi.spyOn(window, 'addEventListener');
  const documentAdds = vi.spyOn(document, 'addEventListener');
  new Function(script)();
  for (const [type, listener] of windowAdds.mock.calls) {
    pageListenerRemovals.push(() => window.removeEventListener(type, listener));
  }
  for (const [type, listener] of documentAdds.mock.calls) {
    pageListenerRemovals.push(() => document.removeEventListener(type, listener));
  }
  windowAdds.mockRestore();
  documentAdds.mockRestore();
}

function goLink(): HTMLAnchorElement {
  return document.getElementById('go-link') as HTMLAnchorElement;
}

function installBanner(): HTMLElement {
  return document.querySelector('[data-variant="install"]') as HTMLElement;
}

async function expectGoLink(trust: string, label: string): Promise<void> {
  await waitFor(() => expect(goLink().getAttribute('data-trust')).toBe(trust));
  expect(goLink().textContent?.trim()).toBe(label);
}

function returnToPage(event: 'focus' | 'visibilitychange'): void {
  if (event === 'focus') {
    window.dispatchEvent(new Event('focus'));
    return;
  }
  Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true });
  document.dispatchEvent(new Event('visibilitychange'));
}

beforeEach(() => {
  trusted = false;
  readyFetches = 0;
  releaseReady = null;
});

afterEach(() => {
  pageListenerRemovals.splice(0).forEach((remove) => remove());
  document.body.replaceChildren();
  vi.unstubAllGlobals();
});

describe('certificate install page go button', () => {
  it('says the certificate is installed when this browser trusts it', async () => {
    // Regression: the button said "I've installed it" whatever the browser
    // trusted. Failure manifests as the neutral or not-installed label after a
    // readiness fetch that completed.
    trusted = true;
    stubFetch();
    openPage();

    await expectGoLink('installed', LABEL_INSTALLED);
  });

  it('says the certificate is not installed when this browser refuses it', async () => {
    // A refused fetch is how a browser rejects an untrusted certificate.
    // Failure manifests as the installed or neutral label, or the install
    // banner staying hidden beside it.
    stubFetch();
    openPage();

    await expectGoLink('not-installed', LABEL_NOT_INSTALLED);
    expect(installBanner().hidden).toBe(false);
  });

  it('claims nothing when the page has no readiness URL to check', async () => {
    // The board gives no readiness URL when its certificate does not cover the
    // name in the address bar, so no answer is possible. Failure manifests as
    // the button claiming either result, or no readiness fetch being skipped.
    stubFetch();
    openPage('');

    await waitFor(() => expect(vi.mocked(fetch)).toHaveBeenCalledWith(STATUS_URL, expect.anything()));
    expect(goLink().getAttribute('data-trust')).toBe('unknown');
    expect(goLink().textContent?.trim()).toBe(LABEL_UNKNOWN);
    expect(readyFetches).toBe(0);
  });

  it.each(['focus', 'visibilitychange'] as const)(
    'checks again on %s after the certificate was installed elsewhere',
    async (event) => {
      // The user leaves the page to install the certificate and comes back.
      // Failure manifests as the button still saying not installed, or the
      // install banner still showing, after the browser now trusts it.
      stubFetch();
      openPage();
      await expectGoLink('not-installed', LABEL_NOT_INSTALLED);

      trusted = true;
      returnToPage(event);

      await expectGoLink('installed', LABEL_INSTALLED);
      expect(installBanner().hidden).toBe(true);
    }
  );

  it('checks once more when the user returns while a check is still running', async () => {
    // Focus and visibilitychange arrive together, and either can arrive while
    // an earlier check is waiting on a slow handshake that started before the
    // install. Failure manifests as a pile of parallel checks, or as the stale
    // first answer being the last one shown.
    stubFetch(true);
    openPage();
    await waitFor(() => expect(readyFetches).toBe(1));

    trusted = true;
    returnToPage('focus');
    returnToPage('visibilitychange');
    expect(readyFetches).toBe(1);

    releaseReady?.();
    await waitFor(() => expect(readyFetches).toBe(2));
    releaseReady?.();

    await expectGoLink('installed', LABEL_INSTALLED);
    expect(readyFetches).toBe(2);
  });
});
