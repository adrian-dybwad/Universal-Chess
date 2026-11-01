import { useEffect, useState } from 'react';
import { useGameStore } from '../stores/gameStore';

/**
 * How long the live connection must stay down before a view treats the board as
 * unreachable. Shorter than a board restart, longer than the reconnects that a
 * network change or a backgrounded tab causes.
 */
export const BOARD_UNREACHABLE_AFTER_MS = 10000;

/**
 * Whether the live connection to the board has been down, without a break, for
 * {@link BOARD_UNREACHABLE_AFTER_MS}.
 *
 * Each outage is timed from its own start: a reconnect clears the result and
 * the elapsed time, so a later short drop does not inherit the earlier one.
 */
export function useBoardUnreachable(): boolean {
  const connected = useGameStore((state) => state.connectionStatus) === 'connected';
  const [outageElapsed, setOutageElapsed] = useState(false);

  useEffect(() => {
    if (connected) return;
    const timer = window.setTimeout(() => setOutageElapsed(true), BOARD_UNREACHABLE_AFTER_MS);
    return () => {
      window.clearTimeout(timer);
      setOutageElapsed(false);
    };
  }, [connected]);

  return !connected && outageElapsed;
}
