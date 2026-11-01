// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, cleanup, fireEvent, act } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import type { ConnectionStatus } from '../types/game';
import { useGameStore } from '../stores/gameStore';
import { BoardUnreachableCard } from './BoardUnreachableCard';

const HTTPS_BOARD = 'https://dgt.local';
const HTTP_BOARD = 'http://dgt.local';
const HTTP_SETUP_PAGE = 'http://dgt.local/ca-install';

let apiUrl = HTTPS_BOARD;
vi.mock('../utils/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../utils/api')>()),
  getApiUrl: () => apiUrl,
}));

/**
 * Guards the page-level "board is gone" stand-in. The Settings load path used
 * to dump a vite.config.ts / run-react setup paragraph and no Retry, so a
 * board that was merely restarting looked like a developer misconfiguration
 * with no way back. How a regression manifests: the title/body mention
 * backend/vite, or Retry/Reload are missing so the only recovery is a
 * manual browser refresh.
 *
 * When the navbar status returns to Connected the same Retry must run without
 * a click: the SPA stays on the error card through a reboot, and the green
 * dot is the signal the board is back. How that regression manifests: the
 * card stays up after connectionStatus flips to connected.
 */

function setConnection(status: ConnectionStatus): void {
  act(() => {
    useGameStore.setState({ connectionStatus: status });
  });
}

beforeEach(() => {
  apiUrl = HTTPS_BOARD;
  useGameStore.setState({ connectionStatus: 'disconnected' });
});

afterEach(() => {
  cleanup();
});

describe('BoardUnreachableCard', () => {
  it('explains the outage in plain language and offers Retry and Reload', () => {
    render(<BoardUnreachableCard onRetry={() => {}} onReload={() => {}} />);
    expect(screen.getByRole('alert')).toHaveTextContent(/can't reach the board/i);
    expect(screen.getByText(/off, restarting, or the connection dropped/i)).toBeInTheDocument();
    expect(screen.queryByText(/vite\.config/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/backend/i)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reload' })).toBeInTheDocument();
  });

  it('runs the caller retry and a page reload from the two buttons', () => {
    const onRetry = vi.fn();
    const onReload = vi.fn();
    render(<BoardUnreachableCard onRetry={onRetry} onReload={onReload} />);
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(onRetry).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'Reload' }));
    expect(onReload).toHaveBeenCalledTimes(1);
  });

  it('retries when the navbar connection status becomes connected', () => {
    // Why: the status dot turning green is the same recovery Retry is for, so
    // a reboot should not leave the error card up until the user clicks.
    // Failure: onRetry stays at 0 after disconnected/reconnecting -> connected.
    const onRetry = vi.fn();
    render(<BoardUnreachableCard onRetry={onRetry} />);
    expect(onRetry).not.toHaveBeenCalled();

    setConnection('reconnecting');
    expect(onRetry).not.toHaveBeenCalled();

    setConnection('connected');
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it('does not retry on mount when the connection is already connected', () => {
    // Why: a 500 while SSE is still up must not loop Retry. Failure: onRetry
    // is called from the first render because status happens to be connected.
    setConnection('connected');
    const onRetry = vi.fn();
    render(<BoardUnreachableCard onRetry={onRetry} />);
    expect(onRetry).not.toHaveBeenCalled();
  });

  it('points an HTTPS board at its plain-HTTP certificate setup page', () => {
    // Why: a browser that stopped trusting the board's certificate sees this
    // card with no other clue, and only the HTTP page still loads for it. How a
    // regression manifests: no link, or a link to https or a relative path,
    // which fails over the same untrusted connection.
    render(<BoardUnreachableCard onRetry={() => {}} />);
    expect(screen.getByText(/security certificate may have changed/i)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /set up the certificate/i })).toHaveAttribute(
      'href',
      HTTP_SETUP_PAGE,
    );
  });

  it('keeps Retry as the one primary action when the certificate link is shown', () => {
    // Why: a restarting board is the common cause, so the certificate link must
    // not compete with Retry. How a regression manifests: the link is styled as
    // a primary button, or Retry loses the primary style.
    render(<BoardUnreachableCard onRetry={() => {}} onReload={() => {}} />);
    expect(screen.getByRole('button', { name: 'Retry' })).toHaveClass('btn--primary');
    expect(screen.getByRole('button', { name: 'Reload' })).not.toHaveClass('btn--primary');
    expect(screen.getByRole('link', { name: /set up the certificate/i })).not.toHaveClass('btn--primary');
  });

  it('gives no certificate hint for an HTTP board', () => {
    // Why: no certificate is involved over HTTP, so the hint would send the
    // user to fix the wrong thing. How a regression manifests: the hint or the
    // setup link appears for an http API URL.
    apiUrl = HTTP_BOARD;
    render(<BoardUnreachableCard onRetry={() => {}} />);
    expect(screen.queryByText(/security certificate/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /set up the certificate/i })).not.toBeInTheDocument();
  });

  it('offers Reload as the primary action when the caller has nothing to retry', () => {
    // Why: the live board has no load of its own to re-run; its data returns
    // with the live connection. How a regression manifests: a Retry button
    // that does nothing, or a card with no primary action.
    render(<BoardUnreachableCard onReload={() => {}} />);
    expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reload' })).toHaveClass('btn--primary');
  });
});
