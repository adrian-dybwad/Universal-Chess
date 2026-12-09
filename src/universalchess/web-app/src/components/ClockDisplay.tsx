import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useGameStore } from '../stores/gameStore';
import type { ClockStatus } from '../types/game';
import { buildApiUrl } from '../utils/api';
import { interpolateClock, formatClockTime } from '../utils/clock';
import './ClockDisplay.css';

interface ClockRowProps {
  label: string;
  seconds: number;
  active: boolean;
}

function ClockRow({ label, seconds, active }: ClockRowProps) {
  const expired = seconds <= 0;
  return (
    <div className={`clock-row${active ? ' clock-row--active' : ''}${expired ? ' clock-row--expired' : ''}`}>
      <span className="clock-row__label">{label}</span>
      <span className="clock-row__time">{formatClockTime(seconds)}</span>
    </div>
  );
}

/**
 * Live countdown clock for the LiveBoard.
 *
 * Reads the clock snapshot from the store (fed by the board's `clock_status` SSE
 * event, handled in GameStateProvider) and seeds it once on mount via GET
 * /api/game/clock, since the board -> web broadcast is one-way with no replay. A
 * 250 ms local timer re-renders so the active side counts down between snapshots
 * (see interpolateClock). Renders nothing for an untimed game (or before a timed
 * snapshot arrives), so the LiveBoard shows a clock only when one is running.
 * While a connected app keeps the clock (`kept_by_app`), it shows a note in
 * place of times, timed or not: the board's paused times are not the game's.
 *
 * The colour the live board draws at the bottom (`board_from_black`) is listed
 * last, so the rows read in the same order as the board's two ends.
 */
export function ClockDisplay() {
  const { t } = useTranslation();
  const clock = useGameStore((state) => state.clock);
  const boardFromBlack = useGameStore((state) => state.gameState?.board_from_black ?? false);
  const setClock = useGameStore((state) => state.setClock);
  const [nowMs, setNowMs] = useState(() => performance.now());

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const response = await fetch(buildApiUrl('/api/game/clock'));
        if (!response.ok) return;
        const data = (await response.json()) as ClockStatus;
        if (active) setClock(data);
      } catch {
        // Best-effort: the clock stays hidden until an SSE push or later fetch.
      }
    })();
    return () => {
      active = false;
    };
  }, [setClock]);

  // Drive local interpolation. A sub-second interval keeps the visible second
  // boundary close to real time without a full re-render every frame; it only
  // needs to run while a timed clock is actually counting down. The reading
  // must come from performance.now(), the same monotonic timer the store used
  // to stamp the snapshot -- see interpolateClock.
  const running = Boolean(clock?.timed_mode && clock?.is_running);
  useEffect(() => {
    if (!running) return;
    const id = setInterval(() => setNowMs(performance.now()), 250);
    return () => clearInterval(id);
  }, [running]);

  if (clock?.kept_by_app) {
    return (
      <div className="clock-display clock-display--on-app" role="timer" aria-label={t('clock.aria')}>
        <span className="clock-display__note">{t('clock.onApp')}</span>
      </div>
    );
  }

  if (!clock || !clock.timed_mode) {
    return null;
  }

  const { white, black } = interpolateClock(clock, nowMs);
  const whiteRow = (
    <ClockRow label={t('color.white')} seconds={white} active={clock.active_color === 'white' && clock.is_running} />
  );
  const blackRow = (
    <ClockRow label={t('color.black')} seconds={black} active={clock.active_color === 'black' && clock.is_running} />
  );

  return (
    <div className="clock-display" role="timer" aria-label={t('clock.aria')}>
      {boardFromBlack ? whiteRow : blackRow}
      {boardFromBlack ? blackRow : whiteRow}
    </div>
  );
}
