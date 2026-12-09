import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { Button, Card, CardHeader, Select } from '../components/ui';
import { CatalogField } from '../components/CatalogField';
import { useLoginRetry } from '../components/useLoginRetry';
import { ChessBoard } from '../components/ChessBoard';
import type { AccountRecord } from '../types/accounts';
import { catalogLabel, childrenOf, type MenuCatalog, type MenuNode } from '../types/menuCatalog';
import { apiFetch } from '../utils/api';
import { useRetryOnReconnect } from '../hooks/useRetryOnReconnect';
import { useGameStore } from '../stores/gameStore';
import { AccountsCard } from './Connectivity';
import './LichessLobby.css';

type ListState = 'loading' | 'ready' | 'failed' | 'unauthorized' | 'no_token';

interface OngoingGame {
  id: string;
  opponent: string;
  rating: string | number;
  color: string;
  fen?: string;
  lastMove?: string;
  isMyTurn?: boolean;
}

interface ChallengeRow {
  id: string;
  direction: 'in' | 'out';
  name: string;
  rating: string | number;
}

interface LichessLobbyCardProps {
  catalog: MenuCatalog;
  accounts: AccountRecord[];
  accountsState: 'loading' | 'ready' | 'failed' | 'unauthorized';
  /** The account this board plays and browses Lichess as (empty = Default). */
  accountId: string;
  onAccountChange: (accountId: string) => void;
  onAccountsChanged: () => void;
  /** Whether seeks put the account's rating at stake (game.lichess_rated). */
  rated: boolean;
  onRatedChange: (rated: boolean) => void;
  /** Board API clock for seeks (game.lichess_clock). */
  clock: string;
  onClockChange: (clock: string) => void;
  /** Color the seeking account plays (game.lichess_color). */
  color: string;
  onColorChange: (color: string) => void;
}

/**
 * Web twin of the board Lichess lobby. Catalog children of ``players.lichess``
 * are Account (picker + nested Accounts), Ongoing Games, Challenges, Seek New
 * Game. Seek New Game nests Rated, Clock, Color, and Seek. Those play rows stay
 * hidden until a Lichess account exists: without one they cannot seek, list
 * games, or put a rating at stake, and the empty/no-token copy duplicated the
 * Accounts control already on the card. A failed or unauthorized account list
 * is not treated as empty, so those rows are not buried behind a false "add an
 * account" state.
 */
export function LichessLobbyCard({
  catalog,
  accounts,
  accountsState,
  accountId,
  onAccountChange,
  onAccountsChanged,
  rated,
  onRatedChange,
  clock,
  onClockChange,
  color,
  onColorChange,
}: LichessLobbyCardProps) {
  const { t } = useTranslation();
  const { promptLogin, requireLoginToLoad } = useLoginRetry();
  const gameState = useGameStore((state) => state.gameState);
  const [accountsOpen, setAccountsOpen] = useState(false);
  const [ongoing, setOngoing] = useState<OngoingGame[]>([]);
  const [challenges, setChallenges] = useState<ChallengeRow[]>([]);
  const [ongoingState, setOngoingState] = useState<ListState>('loading');
  const [challengeState, setChallengeState] = useState<ListState>('loading');
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [startError, setStartError] = useState<string | null>(null);
  const [confirmKey, setConfirmKey] = useState<string | null>(null);

  const sections = childrenOf(catalog, 'players.lichess');
  const byId = Object.fromEntries(sections.map((node) => [node.id, node]));
  const seekRows = childrenOf(catalog, 'lichess.new_game');
  const seekById = Object.fromEntries(seekRows.map((node) => [node.id, node]));

  // Every saved credential is on offer: one board plays as one account, so
  // there is no second slot whose account has to be held back.
  const lichessAccounts = accounts.filter((a) => a.type === 'lichess');
  const selectableAccounts = accountsState === 'ready' ? lichessAccounts : [];
  // Play features need a login. Hide them only for a confirmed empty store
  // (and while that list is still loading, so Rated cannot flash then vanish).
  // Failed and unauthorized must keep the rows: those are not "no accounts".
  const showPlayFeatures =
    lichessAccounts.length > 0 ||
    accountsState === 'failed' ||
    accountsState === 'unauthorized';

  // Both lists need a login; a refused read opens the login dialog and reads
  // again after it, and shows Login meanwhile.
  const fetchOngoing = useCallback(async function runFetchOngoing() {
    setOngoingState('loading');
    try {
      const r = await apiFetch('/api/lichess/ongoing');
      if (requireLoginToLoad(r, runFetchOngoing)) {
        setOngoing([]);
        setOngoingState('unauthorized');
        return;
      }
      if (r.status === 409) {
        setOngoing([]);
        setOngoingState('no_token');
        return;
      }
      if (!r.ok) {
        setOngoingState('failed');
        return;
      }
      const data = await r.json();
      setOngoing(Array.isArray(data.games) ? data.games : []);
      setOngoingState('ready');
    } catch {
      setOngoingState('failed');
    }
  }, [requireLoginToLoad]);

  const fetchChallenges = useCallback(async function runFetchChallenges() {
    setChallengeState('loading');
    try {
      const r = await apiFetch('/api/lichess/challenges');
      if (requireLoginToLoad(r, runFetchChallenges)) {
        setChallenges([]);
        setChallengeState('unauthorized');
        return;
      }
      if (r.status === 409) {
        setChallenges([]);
        setChallengeState('no_token');
        return;
      }
      if (!r.ok) {
        setChallengeState('failed');
        return;
      }
      const data = await r.json();
      setChallenges(Array.isArray(data.challenges) ? data.challenges : []);
      setChallengeState('ready');
    } catch {
      setChallengeState('failed');
    }
  }, [requireLoginToLoad]);

  useEffect(() => {
    if (!showPlayFeatures) {
      return;
    }
    void fetchOngoing();
    void fetchChallenges();
  }, [fetchOngoing, fetchChallenges, accountId, showPlayFeatures]);

  const startJoin = useCallback(
    async function runStart(body: Record<string, string>, key: string) {
      setConfirmKey(null);
      setBusyKey(key);
      setStartError(null);
      try {
        const r = await apiFetch('/api/lichess/start', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        if (r.status === 401) {
          promptLogin(() => runStart(body, key));
          return;
        }
        if (r.status === 503) {
          setStartError(t('settingsPage.lichessLobby.boardOffline'));
          return;
        }
        if (!r.ok) {
          setStartError(t('settingsPage.lichessLobby.startFailed'));
        }
      } catch {
        setStartError(t('common.networkError'));
      } finally {
        setBusyKey(null);
      }
    },
    [promptLogin, t],
  );

  const requestStart = useCallback(
    (body: Record<string, string>, key: string) => {
      if (gameState?.fen && !gameState.game_over) {
        setConfirmKey(key);
        return;
      }
      void startJoin(body, key);
    },
    [gameState, startJoin],
  );

  const requestSeek = useCallback(() => {
    requestStart({ mode: 'new' }, 'new');
  }, [requestStart]);

  const selectOptions = [
    { value: '', label: t('settingsPage.players.defaultAccount') },
    ...selectableAccounts.map((a) => ({ value: a.id, label: a.label ?? a.identity })),
  ];

  const username =
    lichessAccounts.find((a) => a.id === accountId)?.identity ||
    (accountId === '' ? lichessAccounts[0]?.identity : undefined) ||
    t('settingsPage.lichessLobby.unknownUser');

  return (
    <Card className="mb-6 lichess-lobby">
      <CardHeader title={catalogLabel(catalog, 'players.lichess')} />
      {startError && <p className="lichess-lobby-error">{startError}</p>}

      <LobbySection node={byId['lichess.account']}>
        {/* A name only from a list the board served: "Unknown" for a list it
            refused read as an account the board had lost. */}
        {accountsState === 'unauthorized' && (
          <p className="text-muted">{t('connectivity.accounts.signIn')}</p>
        )}
        {accountsState === 'ready' && <p className="lichess-lobby-username">{username}</p>}
        {/* The account list is behind auth, and this picker is the only place
            it is chosen, so a 401 or a failed read offers Sign in / Retry
            rather than collapsing to a Default-only select that looks like an
            empty store. */}
        <LobbyListState
          state={accountsState}
          onRetry={onAccountsChanged}
          onSignIn={() => promptLogin(() => onAccountsChanged())}
          emptyLabel={t('connectivity.accounts.none')}
          count={selectableAccounts.length}
        >
          <Select
            aria-label={t('settingsPage.lichessLobby.playAs', { user: username })}
            value={accountId}
            options={selectOptions}
            onChange={(e) => onAccountChange(e.target.value)}
          />
        </LobbyListState>
        <div className="lichess-lobby-accounts">
          <Button
            variant="secondary"
            size="sm"
            onClick={() => setAccountsOpen((open) => !open)}
          >
            {catalogLabel(catalog, 'players.accounts')}
          </Button>
          {accountsOpen && (
            <div className="lichess-lobby-accounts-body">
              <AccountsCard embedded onAccountsChanged={onAccountsChanged} />
            </div>
          )}
        </div>
      </LobbySection>

      {/* Rated, Clock, and Color used to sit as lobby siblings. They govern a
          seek, so they render inside Seek New Game with the Seek control.
          Gated with the play rows: a rating cannot be put at stake until an
          account exists. */}
      {showPlayFeatures && (
        <>
          <LobbySection node={byId['lichess.ongoing']}>
            <LobbyListState
              state={ongoingState}
              onRetry={fetchOngoing}
              onSignIn={() => promptLogin(() => fetchOngoing())}
              emptyLabel={t('settingsPage.lichessLobby.noOngoing')}
              count={ongoing.length}
            >
              <ul className="lichess-lobby-list">
                {ongoing.map((game) => (
                  <OngoingGameCard
                    key={game.id}
                    game={game}
                    busyKey={busyKey}
                    confirmKey={confirmKey}
                    onJoin={() =>
                      requestStart({ mode: 'ongoing', game_id: game.id }, `ongoing:${game.id}`)
                    }
                    onConfirmJoin={() =>
                      void startJoin({ mode: 'ongoing', game_id: game.id }, `ongoing:${game.id}`)
                    }
                    onCancel={() => setConfirmKey(null)}
                  />
                ))}
              </ul>
            </LobbyListState>
          </LobbySection>

          <LobbySection node={byId['lichess.challenges']}>
            <LobbyListState
              state={challengeState}
              onRetry={fetchChallenges}
              onSignIn={() => promptLogin(() => fetchChallenges())}
              emptyLabel={t('settingsPage.lichessLobby.noChallenges')}
              count={challenges.length}
            >
              <ul className="lichess-lobby-list">
                {challenges.map((row) => {
                  const key = `challenge:${row.direction}:${row.id}`;
                  const prefix = row.direction === 'in' ? 'IN' : 'OUT';
                  return (
                    <li key={key}>
                      <ConfirmableRow
                        label={`${prefix}: ${row.name} (${row.rating})`}
                        busy={busyKey === key}
                        confirm={confirmKey === key}
                        confirmLabel={t('settingsPage.lichessLobby.confirmPause')}
                        onClick={() =>
                          requestStart(
                            {
                              mode: 'challenge',
                              challenge_id: row.id,
                              challenge_direction: row.direction,
                            },
                            key,
                          )
                        }
                        onConfirm={() =>
                          void startJoin(
                            {
                              mode: 'challenge',
                              challenge_id: row.id,
                              challenge_direction: row.direction,
                            },
                            key,
                          )
                        }
                        onCancel={() => setConfirmKey(null)}
                      />
                    </li>
                  );
                })}
              </ul>
            </LobbyListState>
          </LobbySection>

          <LobbySection node={byId['lichess.new_game']}>
            {seekById['field.lichess.rated'] && (
              <CatalogField
                node={seekById['field.lichess.rated']}
                value={rated}
                onChange={(value) => onRatedChange(Boolean(value))}
              />
            )}
            {seekById['field.lichess.clock'] && (
              <CatalogField
                node={seekById['field.lichess.clock']}
                value={clock}
                options={catalog.optionSets.lichess_clock ?? []}
                onChange={(value) => onClockChange(String(value))}
              />
            )}
            {seekById['field.lichess.color'] && (
              <CatalogField
                node={seekById['field.lichess.color']}
                value={color}
                options={catalog.optionSets.lichess_color ?? []}
                onChange={(value) => onColorChange(String(value))}
              />
            )}
            <ConfirmableRow
              label={catalogLabel(catalog, 'lichess.seek')}
              busy={busyKey === 'new'}
              confirm={confirmKey === 'new'}
              confirmLabel={t('settingsPage.lichessLobby.confirmPause')}
              primary
              onClick={requestSeek}
              onConfirm={() => void startJoin({ mode: 'new' }, 'new')}
              onCancel={() => setConfirmKey(null)}
            />
          </LobbySection>
        </>
      )}
    </Card>
  );
}

function lastMoveSquares(
  lastMove: string | undefined,
): { from: string; to: string } | null {
  if (!lastMove || lastMove.length < 4) return null;
  return { from: lastMove.slice(0, 2), to: lastMove.slice(2, 4) };
}

function OngoingGameCard({
  game,
  busyKey,
  confirmKey,
  onJoin,
  onConfirmJoin,
  onCancel,
}: {
  game: OngoingGame;
  busyKey: string | null;
  confirmKey: string | null;
  onJoin: () => void;
  onConfirmJoin: () => void;
  onCancel: () => void;
}) {
  const { t } = useTranslation();
  const key = `ongoing:${game.id}`;
  const color = game.color === 'white' ? 'W' : 'B';
  const lastMove = useMemo(() => lastMoveSquares(game.lastMove), [game.lastMove]);
  return (
    <li className="lichess-lobby-game">
      {game.fen ? (
        <div className="lichess-lobby-board" aria-hidden="true">
          <ChessBoard
            fen={game.fen}
            maxBoardWidth={200}
            boardOrientation={game.color === 'black' ? 'black' : 'white'}
            showLastMove={lastMove}
          />
        </div>
      ) : null}
      <p className="lichess-lobby-game-meta">
        {game.opponent} ({game.rating}) {color}
      </p>
      <p className="lichess-lobby-help">{t('settingsPage.lichessLobby.setupThenJoin')}</p>
      {game.isMyTurn ? (
        <p className="lichess-lobby-your-move">{t('settingsPage.lichessLobby.yourMove')}</p>
      ) : null}
      <ConfirmableRow
        label={t('settingsPage.lichessLobby.joinGame')}
        busy={busyKey === key}
        confirm={confirmKey === key}
        confirmLabel={t('settingsPage.lichessLobby.confirmPause')}
        onClick={onJoin}
        onConfirm={onConfirmJoin}
        onCancel={onCancel}
      />
    </li>
  );
}

function LobbySection({ node, children }: { node?: MenuNode; children: ReactNode }) {
  if (!node) return null;
  return (
    <section className="lichess-lobby-section">
      <h3 className="lichess-lobby-heading">{node.label}</h3>
      {node.help && <p className="lichess-lobby-help">{node.help}</p>}
      {children}
    </section>
  );
}

/**
 * Retry control for a lobby list (or the account picker) the board could not
 * serve. Also retries when the navbar connection status turns green: the board
 * being unreachable is what put this on screen, so clicking after a reboot or a
 * brief outage is redundant.
 */
function LobbyRetry({ onRetry }: { onRetry: () => void }) {
  const { t } = useTranslation();
  useRetryOnReconnect(onRetry);
  return (
    <Button variant="secondary" size="sm" onClick={onRetry}>
      {t('common.retry')}
    </Button>
  );
}

function LobbyListState({
  state,
  onRetry,
  onSignIn,
  emptyLabel,
  count,
  children,
}: {
  state: ListState;
  onRetry: () => void;
  onSignIn: () => void;
  emptyLabel: string;
  count: number;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  if (state === 'loading') {
    return <p className="text-muted">{t('common.loading')}</p>;
  }
  if (state === 'unauthorized') {
    return (
      <Button variant="secondary" size="sm" onClick={onSignIn}>
        {t('login.login')}
      </Button>
    );
  }
  if (state === 'no_token') {
    return <p className="text-muted">{t('settingsPage.lichessLobby.noToken')}</p>;
  }
  if (state === 'failed') {
    return <LobbyRetry onRetry={onRetry} />;
  }
  if (count === 0) {
    return <p className="text-muted">{emptyLabel}</p>;
  }
  return children;
}

function ConfirmableRow({
  label,
  busy,
  confirm,
  confirmLabel,
  primary,
  onClick,
  onConfirm,
  onCancel,
}: {
  label: string;
  busy: boolean;
  confirm: boolean;
  confirmLabel: string;
  primary?: boolean;
  onClick: () => void;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const { t } = useTranslation();
  if (confirm) {
    return (
      <div className="lichess-lobby-confirm">
        <p>{confirmLabel}</p>
        <Button variant="danger" size="sm" onClick={onConfirm} disabled={busy}>
          {t('common.confirm')}
        </Button>
        <Button variant="secondary" size="sm" onClick={onCancel} disabled={busy}>
          {t('common.cancel')}
        </Button>
      </div>
    );
  }
  return (
    <Button
      variant={primary ? 'primary' : 'secondary'}
      size="sm"
      onClick={onClick}
      disabled={busy}
    >
      {label}
    </Button>
  );
}
