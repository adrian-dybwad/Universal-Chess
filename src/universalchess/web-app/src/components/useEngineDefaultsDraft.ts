import { useRef, useState } from 'react';
import { apiFetch } from '../utils/api';
import { useLiveStatus } from '../stores/liveStatusStore';
import { useLoginRetry } from './useLoginRetry';
import {
  parseEngineDefaults,
  storedEngineDefaults,
  withoutEngineDefaults,
  type EditableEngineDefault,
  type EngineDefaultsChange,
  type EngineDefaultsStatus,
} from './engineDefaults';

export interface EngineDefaultsDraft {
  /** The board's defaults, with this card's changes not yet reported back. */
  shown: EngineDefaultsStatus;
  /** Show a change while the control is still moving, without saving it. */
  preview: (change: EngineDefaultsChange) => void;
  /** Save a change; until the board reports it, `shown` carries it. */
  commit: (change: EngineDefaultsChange) => void;
  /** True when the last save failed for a reason other than the login. */
  saveFailed: boolean;
}

/**
 * Shared engine defaults for a card that edits `keys`.
 *
 * A change shows at once and stays shown until the live status reports the
 * board holding it. When the board does not store it, the control goes back
 * to the board's value: after a failed save (with `saveFailed` set), and after
 * a refusal for want of a login whose dialog the user cancelled. A login runs
 * the refused save again. Keeping a refused or failed change on screen showed
 * a value the board never stored, beside "Could not save".
 */
export function useEngineDefaultsDraft(keys: readonly EditableEngineDefault[]): EngineDefaultsDraft {
  const liveDefaults = useLiveStatus()?.engineDefaults;
  const boardStatus = liveDefaults ? parseEngineDefaults(liveDefaults) : null;
  const [draft, setDraft] = useState<EngineDefaultsChange | null>(null);
  const [saveFailed, setSaveFailed] = useState(false);
  // The change waiting on the login dialog, which Cancel takes off the screen.
  const refusedKeysRef = useRef<EditableEngineDefault[]>([]);
  const { requireLogin } = useLoginRetry({
    onAbandon: () => setDraft((current) => withoutEngineDefaults(current, refusedKeysRef.current)),
  });

  if (
    draft &&
    boardStatus &&
    keys.every((key) => draft[key] === undefined || draft[key] === boardStatus[key])
  ) {
    setDraft(null);
  }

  const preview = (change: EngineDefaultsChange): void => {
    setDraft((current) => ({ ...current, ...change }));
    setSaveFailed(false);
  };

  const commit = (change: EngineDefaultsChange): void => {
    const changedKeys = Object.keys(change) as EditableEngineDefault[];
    const fail = (): void => {
      setDraft((current) => withoutEngineDefaults(current, changedKeys));
      setSaveFailed(true);
    };
    const submit = async (): Promise<void> => {
      setSaveFailed(false);
      let response: Response;
      try {
        response = await apiFetch('/api/engine-defaults', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(change),
        });
      } catch {
        fail();
        return;
      }
      if (requireLogin(response, submit)) {
        refusedKeysRef.current = changedKeys;
        return;
      }
      if (!response.ok) {
        fail();
        return;
      }
      const answer: unknown = await response.json().catch(() => null);
      setDraft((current) => ({ ...current, ...storedEngineDefaults(answer, change) }));
    };
    void submit();
  };

  return {
    shown: { ...(boardStatus ?? parseEngineDefaults({})), ...draft },
    preview,
    commit,
    saveFailed,
  };
}
