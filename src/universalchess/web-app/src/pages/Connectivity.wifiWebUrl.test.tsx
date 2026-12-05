// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, waitFor, cleanup, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import '@testing-library/jest-dom/vitest';
import { ConnectivityPanel } from './Connectivity';
import menuSchemaFixture from '../test/fixtures/menuSchema';
import type { MenuCatalog } from '../types/menuCatalog';

/**
 * Guards the web address the WiFi card names under the board's IP.
 *
 * The board reports `web_url` (`http://<hostname>.local`) in its WiFi status
 * while it has an address, and an empty string otherwise; the board's own WiFi
 * screen shows the same value. These tests drive the real <ConnectivityPanel>
 * with a mocked API boundary.
 */

interface JsonResponseLike {
  ok: boolean;
  status: number;
  json: () => Promise<unknown>;
  text: () => Promise<string>;
}

function jsonResponse(body: unknown, status = 200): JsonResponseLike {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
  };
}

// jsdom has no EventSource; the Bluetooth/Chromecast cards open one.
class MockEventSource {
  url: string;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  constructor(url: string) {
    this.url = url;
  }
  close(): void {}
  addEventListener(): void {}
  removeEventListener(): void {}
}

const WEB_URL = 'http://dgt-test.local';
const IP_ADDRESS = '192.168.0.5';

let wifiStatus: Record<string, unknown>;

beforeEach(() => {
  wifiStatus = {
    enabled: true,
    connected: true,
    ssid: 'MyNet',
    ip_address: IP_ADDRESS,
    signal: 80,
    frequency: '5 GHz',
    mac_address: 'AA:BB',
    web_url: WEB_URL,
  };
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string): Promise<JsonResponseLike> => {
      if (url === '/api/system/info') return jsonResponse({ has_wifi: true, has_bluetooth: true });
      if (url === '/api/connectivity/wifi/status') return jsonResponse(wifiStatus);
      if (url === '/api/connectivity/wifi/saved') return jsonResponse({ networks: [] });
      if (url === '/api/connectivity/bluetooth/status')
        return jsonResponse({ enabled: false, paired: [], advertised_names: [], adv_state: 'radio_off' });
      if (url === '/api/connectivity/chromecast/source') return jsonResponse({ useLiveBoard: true });
      return jsonResponse({});
    })
  );
  vi.stubGlobal('EventSource', MockEventSource);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

async function renderWifiCard(): Promise<HTMLElement> {
  const { container } = render(
    <MemoryRouter initialEntries={['/settings/connectivity']}>
      <ConnectivityPanel catalog={menuSchemaFixture as unknown as MenuCatalog} />
    </MemoryRouter>
  );
  let wifiCard: HTMLElement | null = null;
  await waitFor(() => {
    wifiCard = container.querySelector('#wifi');
    expect(wifiCard).not.toBeNull();
  });
  const card = wifiCard as unknown as HTMLElement;
  await within(card).findByText('MyNet');
  return card;
}

describe('WiFi card web address', () => {
  it('links the board web address on the line under its IP', async () => {
    // Regression: the card showed only the IP, which changes with DHCP and does
    // not say what to bookmark. Failure manifests as no link, a link to a
    // different address, or the link not sitting directly after the IP line.
    const card = await renderWifiCard();

    const link = within(card).getByRole('link', { name: WEB_URL });
    expect(link).toHaveAttribute('href', WEB_URL);
    const ipLine = within(card).getByText(new RegExp(`IP ${IP_ADDRESS.replace(/\./g, '\\.')}`));
    expect(ipLine.nextElementSibling).toContainElement(link);
  });

  it('names no web address when the board reports none', async () => {
    // The board reports an empty web_url while it has no address to be reached
    // at. Failure manifests as an empty link or a stray `.local` text.
    wifiStatus = { ...wifiStatus, web_url: '' };
    const card = await renderWifiCard();

    expect(within(card).queryByRole('link')).toBeNull();
    expect(card).not.toHaveTextContent('.local');
  });
});
