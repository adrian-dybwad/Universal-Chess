// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, cleanup, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { __resetSseBus } from '../utils/sseBus';

/**
 * Guards the navbar Cast popover against reporting a failed device search as an
 * empty network. The discover endpoint answers 500 when the scan itself fails
 * (anything other than the network refusing it), and the popover used to read
 * that reply's missing ``devices`` as ``[]``.
 */

const DISCOVERY_FAILED = 'Discovery failed.';
const NO_DEVICES = 'No devices found.';
const SERVER_ERROR = 500;

const apiFetchMock = vi.fn();

vi.mock('../utils/api', () => ({
  apiFetch: (...args: unknown[]) => apiFetchMock(...args),
  buildApiUrl: (p: string) => p,
  getStoredCredentials: () => null,
}));

class MockEventSource {
  close(): void {}
}

import { CastButton } from './CastButton';

function reply(body: unknown, status = 200) {
  return { status, ok: status >= 200 && status < 300, json: async () => body };
}

beforeEach(() => {
  __resetSseBus();
  apiFetchMock.mockReset();
  vi.stubGlobal('EventSource', MockEventSource as unknown as typeof EventSource);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function openPopover() {
  render(<CastButton />);
  fireEvent.click(screen.getByRole('button', { name: /cast to a chromecast device/i }));
}

describe('CastButton device search', () => {
  it('reports a failed search instead of an empty network', async () => {
    // The regression manifests as "No devices found." with no error message: the
    // 500 body has no devices, which the popover rendered as an empty list.
    apiFetchMock.mockResolvedValue(reply({ success: false, error: 'Internal server error' }, SERVER_ERROR));
    openPopover();

    expect(await screen.findByText(DISCOVERY_FAILED)).toBeInTheDocument();
    expect(screen.queryByText(NO_DEVICES)).not.toBeInTheDocument();
  });

  it('reports an empty network when the search found nothing', async () => {
    // A search that ran and found nothing must still read as "No devices found."
    // The regression manifests as the error message for a healthy empty reply.
    apiFetchMock.mockResolvedValue(reply({ devices: [] }));
    openPopover();

    expect(await screen.findByText(NO_DEVICES)).toBeInTheDocument();
    expect(screen.queryByText(DISCOVERY_FAILED)).not.toBeInTheDocument();
  });
});
