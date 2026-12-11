import { useState, useEffect, useCallback, useRef } from 'react';
import type { ReactNode } from 'react';
import { useParams, useNavigate, useSearchParams, Link } from 'react-router';
import { useTranslation, Trans } from 'react-i18next';
import { Button, Card, CardHeader, FormRow, Input, Select, Toggle, Badge, ProgressBar } from '../components/ui';
import { WebMenuContext } from '../menu/context';
import { MenuContainer } from '../menu/MenuContainer';
import { renderCatalogRow } from '../menu/renderCatalogRow';
import { buildSections } from '../menu/engine';
import { EngineProfileEditor } from '../components/EngineProfileEditor';
import { SyzygyCard } from '../components/SyzygyCard';
import { EngineDefaultsCard } from '../components/EngineDefaultsCard';
import { BoardUnreachableCard } from '../components/BoardUnreachableCard';
import type { FieldValue } from '../components/CatalogField';
import { useLoginRetry } from '../components/useLoginRetry';
import {
  LogViewerShell,
  type LogFetchResult,
  type LogViewerFetchContext,
  type LogViewerShellLabels,
} from '../components/LogViewerShell';
import { useRadioCapability } from '../hooks/useRadioCapability';
import { MenuIcon } from '../components/MenuIcon';
import { CertificateCard } from '../components/CertificateCard';
import { DeviceClockCard } from '../components/DeviceClockCard';
import { OsUpgradePanel } from '../components/OsUpgradePanel';
import { ConnectivityPanel } from './Connectivity';
import { LichessLobbyCard } from './LichessLobby';
import type { EngineDefinition, EngineFailure, EngineRef, EngineRefsResponse, EngineTier } from '../types/game';
import type { MenuCatalog, MenuOption } from '../types/menuCatalog';
import { catalogLabel, childrenOf, fieldById } from '../types/menuCatalog';
import { apiFetch, buildApiUrl, fetchLoginSession, isCrossOriginApi } from '../utils/api';
import { formatDateTime } from '../utils/datetime';
import { externalLinkHref } from '../utils/externalLink';
import { parseConfigBool } from '../utils/configBool';
import { passwordChangeProblem } from '../utils/passwordChange';
import { parseSpriteSheets, spritePreviewPath, type SpriteSheetRef } from '../sprites';
import type { AccountRecord } from '../types/accounts';
import { useSettingsStore } from '../stores/settingsStore';
import { useLiveStatus } from '../stores/liveStatusStore';
import { useGameStore } from '../stores/gameStore';
import './Settings.css';

// Sections of FormSettings that map to persisted settings, used to merge an
// incoming remote change field-by-field while preserving any key the local user
// is mid-editing.
const FORM_SECTIONS: ('player1' | 'player2' | 'game' | 'lichess' | 'sound' | 'system')[] = [
  'player1', 'player2', 'game', 'lichess', 'sound', 'system',
];

// Map a sound form field to its raw centaur.ini [sound] key. The web edits
// friendly booleans (enabled/game_events/...) that persist under the board's
// on/off keys; used only to register the correct raw key as pending during a save.
const SOUND_RAW_KEY: Record<string, string> = {
  enabled: 'sound',
  key_press: 'key_press',
  game_events: 'game_event',
  piece_events: 'piece_event',
  errors: 'error',
};

/**
 * Raw centaur.ini "section.key" identifiers touched by a form update, so the
 * shared store can mark them pending (a refresh must not revert a value the user
 * is actively saving). Mirrors the section mapping the save payload uses.
 */
function rawKeysForFormUpdate(section: string, updates: Record<string, unknown>): string[] {
  const keys = Object.keys(updates);
  switch (section) {
    case 'player1':
      return keys.map((k) => `PlayerOne.${k}`);
    case 'player2':
      return keys.map((k) => `PlayerTwo.${k}`);
    case 'game':
      return keys.map((k) => `game.${k}`);
    case 'lichess':
      return keys.map((k) => `lichess.${k}`);
    case 'sound':
      return keys.map((k) => `sound.${SOUND_RAW_KEY[k] ?? k}`);
    case 'system':
      return keys.map((k) => (k === 'database_uri' ? 'DATABASE.database_uri' : `system.${k}`));
    default:
      return keys.map((k) => `${section}.${k}`);
  }
}

/**
 * Overlay an incoming (remote) parsed settings object onto the current form,
 * keeping the current value for any field the local user is mid-editing (its
 * "section.key" is in ``pending``). This is what makes a board/other-tab change
 * update every untouched field live without clobbering an in-flight local edit.
 */
function mergeFormPreservingPending(
  current: FormSettings,
  incoming: FormSettings,
  pending: Set<string>
): FormSettings {
  const out = { ...incoming } as FormSettings;
  for (const section of FORM_SECTIONS) {
    const mergedSection: Record<string, unknown> = { ...(incoming[section] as Record<string, unknown>) };
    for (const key of Object.keys(mergedSection)) {
      if (pending.has(`${section}.${key}`)) {
        mergedSection[key] = (current[section] as Record<string, unknown>)[key];
      }
    }
    (out[section] as unknown) = mergedSection;
  }
  return out;
}

interface SettingsData {
  [section: string]: {
    [key: string]: string;
  };
}

type SettingsTab =
  | 'players'
  | 'game'
  | 'agents'
  | 'display'
  | 'sound'
  | 'connectivity'
  | 'engines'
  | 'system'
  | 'lichess'
  | 'centaur';

// Structured engine-install status from GET /api/engines/status. The backend
// owns this state on disk so it survives a page reload and a board restart;
// `percent` is computed server-side at read time so the build bar advances
// between polls. `interrupted` is true when an install was running before the
// last process/board restart and now awaits a manual Resume/Cancel.
interface EngineInstallStatus {
  active: boolean;
  installing: boolean;
  engine: string | null;
  display_name: string | null;
  stage: string | null;
  message: string;
  percent: number;
  interrupted: boolean;
  // True when the install was stopped on purpose, as opposed to failing or being
  // killed by a restart. All three are inactive, so `active: false` alone cannot
  // tell them apart, and only this one must not be reported as an error.
  stopped: boolean;
  // Remaining seconds projected from work the server actually observed (compiled
  // translation units, downloaded bytes), not from a fixed per-engine estimate.
  // Null before there is completed work to project from, and once the install ends.
  eta_seconds: number | null;
  result: { success: boolean; error: string | null } | null;
}

// Progress of a Centaur SD import running on the server background thread. The
// upload bar tracks bytes on the wire; once the upload finishes the client polls
// /api/system/centaur-import/status for this, so the bar shows the live install
// stage (decompress -> mount -> ... -> install 32-bit support) instead of sitting
// frozen at 100%. Mirrors the engine install status shape.
interface CentaurImportStatus {
  active: boolean;
  stage: string | null;
  message: string;
  percent: number;
  interrupted: boolean;
  started_at: number | null;
  result: { success: boolean; error: string | null } | null;
}

// Every id the sub-nav accepts -- a set, deliberately not an order. Which tabs
// appear and in what sequence comes from the catalog (see settingsTabsFromCatalog);
// this list only says which ids are addressable, so an unrecognised URL segment
// can be coerced and a catalog-derived id can be checked against the union.
//
// It used to double as the display order, which meant the same decision lived
// here and in the catalog's `settings` children -- the board read one, the web
// read the other, and they drifted until Agents sat third on the board and
// seventh here.
//
// About and Licenses are reached from the main nav and footer respectively, not
// as Settings tabs. 'lichess' and 'centaur' are web-only tabs rather than catalog
// sections (the board puts Lichess Lobby on the main menu above Original Centaur),
// so their chrome comes from the catalog node and the web i18n respectively.
const VALID_SETTINGS_TABS: SettingsTab[] = [
  'players', 'game', 'agents', 'display', 'sound', 'connectivity', 'engines', 'system', 'lichess', 'centaur',
];

/** Whether a catalog-derived section id is a tab this page can render. */
function isSettingsTab(id: string): id is SettingsTab {
  return (VALID_SETTINGS_TABS as string[]).includes(id);
}

/**
 * The Settings tabs, in the order the shared catalog declares them.
 *
 * Taken from the `settings` node's children -- the same array the board renders
 * its Settings menu from -- so the two surfaces cannot disagree about the order.
 * A child becomes a tab only if `sections` has an entry under the same id, which
 * is what supplies its label and icon; that is also what excludes Positions, a
 * board Settings entry the web renders as a standalone page instead.
 */
function settingsTabsFromCatalog(
  catalog: MenuCatalog
): { id: SettingsTab; label: string; icon?: string }[] {
  return childrenOf(catalog, 'settings').flatMap((child) => {
    const id = child.id.replace(/^settings\./, '');
    const section = catalog.sections.find((s) => s.id === id);
    return section && isSettingsTab(id) ? [{ id, label: section.label, icon: section.icon }] : [];
  });
}

// The sub-nav tab lives in the URL path (e.g. /settings/game) so a page refresh
// or a shared/bookmarked link restores the same section instead of falling back
// to the parent (first) tab. This is the default used when the path has no tab
// segment or names an unknown section.
const DEFAULT_SETTINGS_TAB: SettingsTab = 'players';

/**
 * Resolve the active tab from the URL path param, tolerating absent or
 * unrecognised values by falling back to the default tab. An unknown tab in the
 * URL must not render a blank content pane, so it is coerced rather than trusted.
 */
function parseSettingsTab(value: string | undefined): SettingsTab {
  return VALID_SETTINGS_TABS.includes(value as SettingsTab) ? (value as SettingsTab) : DEFAULT_SETTINGS_TAB;
}

/** Origin of a deep-link into the engine profile editor. Only these send Back
 *  somewhere other than the engines list. */
type EngineProfilesFrom = 'players' | 'centaur';

function isEngineProfilesFrom(value: string | null): value is EngineProfilesFrom {
  return value === 'players' || value === 'centaur';
}

const ENGINE_PROFILES_BACK_TAB = {
  players: 'players',
  centaur: 'centaur',
} satisfies Record<EngineProfilesFrom, SettingsTab>;

const ENGINE_PROFILES_BACK_LABEL = {
  players: 'engineProfile.backToPlayers',
  centaur: 'engineProfile.backToCentaur',
} satisfies Record<EngineProfilesFrom, string>;

/**
 * URL of the Chess Engines profile editor for one engine.
 *
 * Query keys are engine (required to open the editor), profile (select that id
 * when it exists), and from (players or centaur so Back returns there). A
 * missing or unknown from leaves Back on the engines list. Used by the Players
 * and Original Centaur Profile pickers and by Configure profiles on an engine
 * card.
 */
function engineProfilesPath(
  engineName: string,
  opts?: { profile?: string | null; from?: EngineProfilesFrom },
): string {
  const params = new URLSearchParams();
  params.set('engine', engineName);
  if (opts?.profile) params.set('profile', opts.profile);
  if (opts?.from) params.set('from', opts.from);
  return `/settings/engines?${params.toString()}`;
}

interface PlayerSettings {
  type: string;
  name: string;
  engine: string;
  elo: string;
  hand_brain_mode: string;
  think_time: number;
}

// Player 1 sits at the near end (the end with the display), so its colour is
// the colour standing there; Player 2 plays the other one and stores none.
interface PlayerOneSettings extends PlayerSettings {
  color: string;
}

interface FormSettings {
  player1: PlayerOneSettings;
  player2: PlayerSettings;
  game: {
    time_control: string;
    // Enhanced clock configuration. ``time_control_preset`` is the primary
    // control: a preset key, ``''`` (fall back to the legacy base-minutes
    // ``time_control``), or ``'custom'`` (use the ``tc_custom_*`` builder below).
    // Kept as strings because they are edited through catalog selects; the board
    // (GameSettings) coerces them to the types build_time_control reads.
    time_control_preset: string;
    tc_custom_base_seconds: string;
    tc_custom_increment_seconds: string;
    tc_custom_delay_seconds: string;
    tc_custom_delay_mode: string;
    tc_custom_asymmetric: boolean;
    tc_custom_black_base_seconds: string;
    tc_custom_black_increment_seconds: string;
    // Grace seconds for the engine-move clock hand-off in timed engine games:
    // when the engine shows its move its clock stops and yours starts after this
    // delay (while you physically move its piece). String because it is edited
    // through a catalog select; the board coerces it to int.
    engine_move_clock_delay_seconds: string;
    analysis_mode: boolean;
    analysis_engine: string;
    // Opt-in: lets the web review page fetch a stronger engine from a CDN. Must
    // be server-persisted, not a browser preference -- the CSP that permits the
    // fetch is emitted server-side, so the two have to agree.
    deep_analysis: boolean;
    ponder: boolean;
    chess960: boolean;
    lichess_rated: boolean;
    lichess_use_dev: boolean;
    // The saved Lichess credential this board plays and browses as, chosen in
    // the Lichess lobby. Empty uses the default (first) account. Not a player
    // setting: a lobby seek runs with a pairing no saved slot describes, so a
    // per-slot binding had nowhere to live when neither slot was Lichess.
    lichess_account: string;
    // Board API clock for every seek this board posts (Rapid/Classical/none).
    // Independent of the Game clock, which still offers Blitz.
    lichess_clock: string;
    // Color the seeking account plays (white/black/random). Independent of
    // Players → Swap Sides, which is the colour standing at the near end.
    lichess_color: string;
    // Show the YOUR QUEEN warning when the side to move's own queen is attacked.
    // On by default; the CHECK warning has no equivalent flag because it cannot be
    // turned off (see GameSettings.alert_queen_threat).
    alert_queen_threat: boolean;
    show_board: boolean;
    show_clock: boolean;
    show_analysis: boolean;
    show_graph: boolean;
    led_brightness: number;
    pegasus_override_brightness: boolean;
    chess_sprites: string;
    notation: string;
    text_size: string;
    coach_provider: string;
    coach_id: string;
    coach_multipv: number;
    hint_multipv: number;
  };
  lichess: {
    range: string;
    // Cached account username (populated on the last successful authentication;
    // never edited here). Used as the default human-player name placeholder so a
    // connected account's name auto-fills instead of the generic "Player N".
    username: string;
  };
  sound: {
    enabled: boolean;
    key_press: boolean;
    game_events: boolean;
    piece_events: boolean;
    errors: boolean;
  };
  system: {
    database_uri: string;
    inactivity_timeout: string;
    timezone: string;
    ui_language: string;
    ntp_enabled: boolean;
    // Desired USB Ethernet gadget mode (off | auto | client | shared). Owned by
    // usb_gadget_service / centaur.ini and changed only through
    // /api/system/usb-gadget, never the generic settings save.
    usb_gadget_mode: string;
  };
}

interface IntRange {
  min: number;
  max: number;
  fallback: number;
}

// Coach MultiPV (candidate lines). 1 disables alternatives.
const COACH_MULTIPV: IntRange = { min: 1, max: 5, fallback: 1 };
// Moves the ? hint offers on UP/DOWN; mirrors HINT_MULTIPV_* in managers/hint_lines.py.
const HINT_MULTIPV: IntRange = { min: 1, max: 10, fallback: 10 };

/** Parse a persisted integer string, held to ``range``; unparseable reads as its fallback. */
function parseIntInRange(value: string | undefined, range: IntRange): number {
  const parsed = parseInt(value ?? '', 10);
  if (Number.isNaN(parsed)) return range.fallback;
  return Math.min(range.max, Math.max(range.min, parsed));
}

// The game keys stored as integers but edited as string selects.
const GAME_INT_SELECTS: Partial<Record<keyof FormSettings['game'], IntRange>> = {
  coach_multipv: COACH_MULTIPV,
  hint_multipv: HINT_MULTIPV,
};

const defaultFormSettings: FormSettings = {
  player1: { type: 'human', name: '', color: 'white', engine: 'stockfish', elo: 'Default', hand_brain_mode: 'normal', think_time: 5 },
  player2: { type: 'engine', name: '', engine: 'stockfish', elo: 'Default', hand_brain_mode: 'normal', think_time: 5 },
  game: {
    time_control: '0',
    time_control_preset: '',
    tc_custom_base_seconds: '300',
    tc_custom_increment_seconds: '0',
    tc_custom_delay_seconds: '0',
    tc_custom_delay_mode: 'none',
    tc_custom_asymmetric: false,
    tc_custom_black_base_seconds: '300',
    tc_custom_black_increment_seconds: '0',
    engine_move_clock_delay_seconds: '1',
    analysis_mode: true,
    analysis_engine: 'stockfish',
    deep_analysis: false,
    ponder: false,
    chess960: false,
    lichess_rated: false,
    lichess_use_dev: false,
    lichess_account: '',
    lichess_clock: 'rapid_10_0',
    lichess_color: 'random',
    alert_queen_threat: true,
    show_board: true,
    show_clock: true,
    show_analysis: true,
    show_graph: true,
    led_brightness: 5,
    pegasus_override_brightness: true,
    chess_sprites: 'default',
    notation: 'figurine',
    text_size: 'medium',
    coach_provider: 'none',
    coach_id: 'off',
    coach_multipv: COACH_MULTIPV.fallback,
    hint_multipv: HINT_MULTIPV.fallback,
  },
  lichess: { range: '', username: '' },
  sound: { enabled: true, key_press: true, game_events: true, piece_events: true, errors: true },
  system: {
    database_uri: '', inactivity_timeout: '900', timezone: 'UTC', ui_language: 'en',
    ntp_enabled: false,
    usb_gadget_mode: 'off',
  },
};

// Bounds for the per-move engine think time (seconds). Kept in sync with the
// backend PlayerSettings.think_time default; the UI clamps to a practical range.
const THINK_TIME_MIN = 1;
const THINK_TIME_MAX = 60;
const THINK_TIME_DEFAULT = 5;

/** Parse a persisted think_time string into a clamped integer seconds value. */
function parseThinkTime(value: string | undefined): number {
  const parsed = parseInt(value ?? '', 10);
  if (Number.isNaN(parsed)) return THINK_TIME_DEFAULT;
  return Math.min(THINK_TIME_MAX, Math.max(THINK_TIME_MIN, parsed));
}

// Connection-string formats shown under Game Database. The URIs are syntax, not
// prose, so they stay as written in every language; only the engine name is
// translated.
const DATABASE_URI_EXAMPLES = [
  { uri: 'sqlite:///path/to/games.db', engineKey: 'settingsPage.gameDatabase.sqlite' },
  { uri: 'postgresql://user:pass@host:5432/dbname', engineKey: 'settingsPage.gameDatabase.postgresql' },
  { uri: 'mysql://user:pass@host:3306/dbname', engineKey: 'settingsPage.gameDatabase.mysql' },
] as const;

/**
 * How a settings save ended. `refused` is the board asking for a login, which
 * the caller answers by prompting and replaying its own save.
 */
type SettingsSaveOutcome = 'saved' | 'refused' | 'failed';

/**
 * Parse raw settings from the API into the form settings structure.
 */
function parseRawSettings(data: SettingsData): FormSettings {
  return {
    player1: {
      type: data.PlayerOne?.type || 'human',
      name: data.PlayerOne?.name || '',
      // The board reads anything but "black" as White (color_is_black).
      color: (data.PlayerOne?.color || '').trim().toLowerCase() === 'black' ? 'black' : 'white',
      engine: data.PlayerOne?.engine || 'stockfish',
      elo: data.PlayerOne?.elo || 'Default',
      hand_brain_mode: data.PlayerOne?.hand_brain_mode || 'normal',
      think_time: parseThinkTime(data.PlayerOne?.think_time),
    },
    player2: {
      type: data.PlayerTwo?.type || 'engine',
      name: data.PlayerTwo?.name || '',
      engine: data.PlayerTwo?.engine || 'stockfish',
      elo: data.PlayerTwo?.elo || 'Default',
      hand_brain_mode: data.PlayerTwo?.hand_brain_mode || 'normal',
      think_time: parseThinkTime(data.PlayerTwo?.think_time),
    },
    game: {
      time_control: data.game?.time_control || '0',
      time_control_preset: data.game?.time_control_preset || '',
      tc_custom_base_seconds: data.game?.tc_custom_base_seconds || '300',
      tc_custom_increment_seconds: data.game?.tc_custom_increment_seconds || '0',
      tc_custom_delay_seconds: data.game?.tc_custom_delay_seconds || '0',
      tc_custom_delay_mode: data.game?.tc_custom_delay_mode || 'none',
      tc_custom_asymmetric: parseConfigBool(data.game?.tc_custom_asymmetric, false),
      tc_custom_black_base_seconds: data.game?.tc_custom_black_base_seconds || '300',
      tc_custom_black_increment_seconds: data.game?.tc_custom_black_increment_seconds || '0',
      engine_move_clock_delay_seconds: data.game?.engine_move_clock_delay_seconds || '1',
      analysis_mode: parseConfigBool(data.game?.analysis_mode, true),
      analysis_engine: data.game?.analysis_engine || 'stockfish',
      deep_analysis: parseConfigBool(data.game?.deep_analysis, false),
      ponder: parseConfigBool(data.game?.ponder, false),
      chess960: parseConfigBool(data.game?.chess960, false),
      lichess_rated: parseConfigBool(data.game?.lichess_rated, false),
      lichess_use_dev: parseConfigBool(data.game?.lichess_use_dev, false),
      lichess_account: data.game?.lichess_account || '',
      lichess_clock: data.game?.lichess_clock || 'rapid_10_0',
      lichess_color: data.game?.lichess_color || 'random',
      alert_queen_threat: parseConfigBool(data.game?.alert_queen_threat, true),
      show_board: parseConfigBool(data.game?.show_board, true),
      show_clock: parseConfigBool(data.game?.show_clock, true),
      show_analysis: parseConfigBool(data.game?.show_analysis, true),
      show_graph: parseConfigBool(data.game?.show_graph, true),
      led_brightness: parseInt(data.game?.led_brightness || '5'),
      pegasus_override_brightness: parseConfigBool(data.game?.pegasus_override_brightness, true),
      chess_sprites: data.game?.chess_sprites || 'default',
      notation: data.game?.notation || 'figurine',
      text_size: data.game?.text_size || 'medium',
      coach_provider: data.game?.coach_provider || 'none',
      coach_id: data.game?.coach_id || 'off',
      coach_multipv: parseIntInRange(data.game?.coach_multipv, COACH_MULTIPV),
      hint_multipv: parseIntInRange(data.game?.hint_multipv, HINT_MULTIPV),
    },
    lichess: {
      range: data.lichess?.range || '',
      username: data.lichess?.username || '',
    },
    sound: {
      enabled: parseConfigBool(data.sound?.sound, true),
      key_press: parseConfigBool(data.sound?.key_press, true),
      game_events: parseConfigBool(data.sound?.game_event, true),
      piece_events: parseConfigBool(data.sound?.piece_event, true),
      errors: parseConfigBool(data.sound?.error, true),
    },
    system: {
      database_uri: data.DATABASE?.database_uri || '',
      // Seconds; 0 = disabled. The board reads this exact key
      // ([system] inactivity_timeout) live, so saving it here matches the
      // on-board Sleep Timer menu. Default mirrors the board's 900s default.
      inactivity_timeout: data.system?.inactivity_timeout || '900',
      // IANA zone applied to the device OS clock. Persisted in [system] timezone,
      // but changed only through the dedicated /api/system/timezone endpoint (which
      // also applies it to the OS), never the generic settings save.
      timezone: data.system?.timezone || 'UTC',
      // Device UI locale (en/es). Persisted in [system] ui_language and changed
      // only through the dedicated /api/system/language endpoint (which notifies
      // the board to re-render), never the generic settings save. Defaults to the
      // English source locale when unset.
      ui_language: data.system?.ui_language || 'en',
      // Whether the device keeps time from the internet. Owned by systemd, not
      // centaur.ini. GET /api/settings does not probe it; the System tab fills
      // this from GET /api/system/time. Until that returns the toggle sits off,
      // and the Device Clock card says Unknown when the read fails. Moving the
      // toggle sends an explicit value either way, through /api/system/ntp.
      ntp_enabled: parseConfigBool(data.system?.ntp_enabled, false),
      // Desired USB Ethernet gadget mode. The Connectivity card reads the live
      // value from GET /api/system/usb-gadget when that tab is open; this is
      // only the ini copy, used if a save path still sees the key.
      usb_gadget_mode: data.system?.usb_gadget_mode || 'off',
    },
  };
}

/**
 * Where to obtain an API key for the built-in agents. Keyed by agent id; a user
 * agent without an entry simply renders no extra guidance (the API-key field and
 * its "set/unset" status still show). ``url``/``linkLabel`` are omitted for
 * 'custom' because the endpoint is user-supplied and has no single canonical key
 * page.
 */
// Provider-specific API-key guidance. The prose (textKey/linkKey) lives in the
// i18n bundle (settingsPage.agentsUi.guidance.*) and is resolved with `t` at
// render; the URLs are stable provider endpoints.
const COACH_API_KEY_GUIDANCE = {
  openai: {
    textKey: 'settingsPage.agentsUi.guidance.openaiText',
    url: 'https://platform.openai.com/api-keys',
    linkKey: 'settingsPage.agentsUi.guidance.openaiLink',
  },
  anthropic: {
    textKey: 'settingsPage.agentsUi.guidance.anthropicText',
    url: 'https://console.anthropic.com/settings/keys',
    linkKey: 'settingsPage.agentsUi.guidance.anthropicLink',
  },
  custom: {
    textKey: 'settingsPage.agentsUi.guidance.customText',
    url: undefined,
    linkKey: undefined,
  },
} satisfies Record<string, { textKey: string; url?: string; linkKey?: string }>;

/**
 * Display metadata for a selectable coach, as returned by GET /api/coaches.
 * Mirrors Coach.get_info() on the backend.
 */
interface CoachInfo {
  id: string;
  name: string;
  elo: number;
  character_type: string;
  description: string;
}

/**
 * A configurable field an agent exposes, as returned in AgentInfo.fields. Mirrors
 * AgentSettingField on the backend. ``kind`` drives how the web renders the row:
 * 'secret' -> password input, 'model' -> live model dropdown, 'model_text' ->
 * free-text model, 'text' -> plain text (e.g. base URL).
 */
interface AgentSettingField {
  key_base: string;
  label: string;
  kind: string;
}

/**
 * Display/config metadata for a registered AI agent, as returned by GET
 * /api/agents. Mirrors Agent.get_info() plus the per-agent stored config: the API
 * key is never sent (only ``api_key_set``), while the non-secret model and base
 * URL are included so the Agents tab can show the current configuration.
 */
interface AgentInfo {
  id: string;
  name: string;
  description: string;
  // Documentation page for the service, declared by the agent itself so a
  // user-dropped agent module carries its own link. Empty when the agent declares
  // none, in which case its card shows no link.
  info_url: string;
  requires_base_url: boolean;
  default_model: string;
  supports_model_listing: boolean;
  fields: AgentSettingField[];
  api_key_set: boolean;
  // True when the agent has its API key plus every required setting (base URL for
  // agents that need one), so it can power the coach. Drives which agents the Game
  // > Agent selector offers.
  configured: boolean;
  model: string;
  base_url: string;
}

/**
 * Per-agent form edits held in the Agents tab. ``api_key`` starts blank (the
 * stored key is never fetched); a blank key on save means "leave unchanged", so
 * ``api_key_dirty`` records whether the user actually typed a new key. ``model``
 * and ``base_url`` are seeded from the stored config and always saved.
 */
interface AgentEdit {
  api_key: string;
  api_key_dirty: boolean;
  model: string;
  base_url: string;
}

/**
 * Settings page with tabbed navigation matching the Flask version.
 */
export function Settings() {
  const { t } = useTranslation();
  const { tab: tabParam } = useParams();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const activeTab = parseSettingsTab(tabParam);
  // Latest tab for callbacks that run after an await (auto-save) and must not
  // pull data for a tab the user has already left.
  const activeTabRef = useRef(activeTab);
  activeTabRef.current = activeTab;
  // The Engines tab shows the profile editor when the URL names an engine
  // (`?engine=`), including the Players/Centaur shortcut. Sidebar Chess Engines
  // navigates to /settings/engines with no query and closes it.
  const profileEngineName = (searchParams.get('engine') ?? '').trim();
  const profileQueryId = searchParams.get('profile');
  const fromParam = searchParams.get('from');
  const profileFrom = isEngineProfilesFrom(fromParam) ? fromParam : null;
  // Switch sub-nav via the URL so the selection survives a refresh and is
  // shareable. A history push (not replace) lets the browser Back button step
  // between visited tabs as users expect from in-page navigation.
  const setActiveTab = (tab: SettingsTab) => {
    navigate(`/settings/${tab}`);
  };
  const [catalog, setCatalog] = useState<MenuCatalog | null>(null);
  const [, setRawSettings] = useState<SettingsData>({});
  const [formSettings, setFormSettings] = useState<FormSettings>(defaultFormSettings);
  const [originalSettings, setOriginalSettings] = useState<FormSettings>(defaultFormSettings);
  const [engines, setEngines] = useState<EngineDefinition[]>([]);
  const [installedEngines, setInstalledEngines] = useState<EngineDefinition[]>([]);
  // Saved online accounts (GET /api/accounts), read on the Lichess tab only,
  // whose lobby picker lists them. Behind auth. `accountsState` distinguishes a
  // true empty store (`ready`) from a list the board refused without a login
  // (`unauthorized`) and a hard read failure (`failed`) -- collapsing those into
  // [] used to leave a Default-only picker that looked like "no accounts saved".
  const [accounts, setAccounts] = useState<AccountRecord[]>([]);
  const [accountsState, setAccountsState] = useState<'loading' | 'ready' | 'failed' | 'unauthorized'>('loading');
  // Per-engine profile picker rows from /levels: {value,label} where value is
  // the profile id persisted as the slot's `elo` and label is projected from that
  // profile's own option values (an uncapped "Default" shows as
  // "Default (Unlimited)"). The id is opaque, so the label is the only thing
  // here fit to show a user.
  const [engineLevels, setEngineLevels] = useState<{ [key: string]: MenuOption[] }>({});
  const [spriteSheets, setSpriteSheets] = useState<SpriteSheetRef[]>([{ id: 'default', version: '' }]);
  // Full IANA list for the System tab selector. Loaded from
  // GET /api/system/timezones only while that tab is open; the menu catalog
  // does not carry it.
  const [timezoneOptions, setTimezoneOptions] = useState<MenuOption[]>([]);
  // Every registered AI agent (built-in + user modules) from GET /api/agents,
  // with its non-secret config (model/base URL) and whether a key is stored. Backs
  // the Agents tab list and the Game tab's agent selector.
  const [agents, setAgents] = useState<AgentInfo[]>([]);
  // Per-agent form edits (API key / model / base URL), keyed by agent id. Held
  // separately from formSettings because the keys are namespaced per agent
  // (coach_*_<id>) and the API key is write-only (never fetched back).
  const [agentEdits, setAgentEdits] = useState<Record<string, AgentEdit>>({});
  // Live model ids per agent (via GET /api/coach/models?agent=<id>, using each
  // agent's server-stored key). Backs each agent's Model dropdown; empty until
  // fetched or for agents that use a free-text model.
  const [agentModels, setAgentModels] = useState<Record<string, string[]>>({});
  // Per-agent error text for a failed "clear saved key" request, shown inline
  // under that agent's API-key row. Keyed by agent id; cleared on a fresh attempt.
  const [agentKeyErrors, setAgentKeyErrors] = useState<Record<string, string>>({});
  // Selectable coaches (persona) from the coaches framework, and the coach the
  // current selection resolves to (so "Auto" can show which coach it picked).
  // Fetched from GET /api/coaches. Independent of the AI provider/key.
  const [coaches, setCoaches] = useState<CoachInfo[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  // Live save state for the inline indicator. Value settings save automatically
  // (debounced) on every change -- there is no explicit Save button -- so this
  // reports whether the last auto-save is in flight, succeeded, or failed.
  const [saveState, setSaveState] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle');
  const [saving, setSaving] = useState(false);
  // Agent ids with unsaved credential edits (API key / model / base URL). Agent
  // secrets are write-only, so they are NOT auto-saved on keystroke; each agent
  // card shows an explicit Save button while it is dirty.
  const [dirtyAgents, setDirtyAgents] = useState<Set<string>>(new Set());
  const [installingEngine, setInstallingEngine] = useState<string | null>(null);
  // Full structured status for the install banner/progress bar and the
  // interrupted-install Resume/Cancel controls. Null when nothing relevant is in
  // progress or pending.
  // The engine whose install this client is actively tracking. Set when an
  // install is observed active (from any client) or started/resumed here; used by
  // the status watcher to detect the active->inactive transition exactly once
  // (refresh + surface result) without re-acting on the finished state the status
  // endpoint keeps returning afterwards. A ref (not state) so the watcher reads
  // the latest value without re-subscribing.
  const installTrackRef = useRef<string | null>(null);
  // Engine action error, scoped to the engine it concerns so it can be rendered
  // in that engine's card (below its action button) instead of at the top of the
  // list, where it is easy to miss while scrolling/installing.
  const [engineError, setEngineError] = useState<{ engine: string; message: string } | null>(null);
  // Retry-after-login for every auth-gated write on this page except the
  // auto-save, which has its own: an agent's Save, the timezone and language
  // applies (each has its own endpoint), engine
  // install/uninstall/repair, adding a custom engine, resetting profiles,
  // dismissing a failure notice, and clearing a stuck install. Each queues a
  // closure recapturing its own arguments, so they need no shared shape.
  const { requireLogin, promptLogin, requireLoginToLoad } = useLoginRetry();
  // Busy/error for the custom-engine add forms. URL installs hand off to the
  // shared install-status watcher; uploads complete in-request and refresh.
  const [customEngineBusy, setCustomEngineBusy] = useState(false);
  const [customEngineError, setCustomEngineError] = useState<string | null>(null);

  // Debounce timer for the auto-save; a burst of edits collapses into one POST.
  const autoSaveTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // Form-level "section.key" identifiers with an in-flight (debounced or saving)
  // edit. A remote refresh preserves these so it cannot overwrite what the user
  // is still saving. Kept in a ref so the merge effect reads the latest set
  // without re-subscribing.
  const pendingFormKeysRef = useRef<Set<string>>(new Set());
  // Clock and NTP from GET /api/system/time. They are not in the settings
  // document, so a settings refresh must not put the toggle back to its default
  // or replace the live zone with the ini copy.
  const liveClockRef = useRef<{ timezone?: string; ntp_enabled?: boolean } | null>(null);
  const withLiveClock = useCallback((form: FormSettings): FormSettings => {
    const live = liveClockRef.current;
    if (!live) return form;
    const patch: Partial<FormSettings['system']> = {};
    if (
      typeof live.timezone === 'string' && live.timezone
      && !pendingFormKeysRef.current.has('system.timezone')
    ) {
      patch.timezone = live.timezone;
    }
    if (
      typeof live.ntp_enabled === 'boolean'
      && !pendingFormKeysRef.current.has('system.ntp_enabled')
    ) {
      patch.ntp_enabled = live.ntp_enabled;
    }
    if (Object.keys(patch).length === 0) return form;
    return { ...form, system: { ...form.system, ...patch } };
  }, []);
  // Latest saveSettings closure, so the debounced timer (and the per-agent Save)
  // always persist the current formSettings rather than a value captured when the
  // timer was scheduled.
  const saveSettingsRef = useRef<((opts?: { includeAgentKeys?: boolean }) => Promise<SettingsSaveOutcome>) | null>(null);
  // True once the initial load has populated the form, so the store-revision
  // merge effect only reacts to genuine remote refreshes (not the first paint).
  const initialLoadedRef = useRef(false);

  // Shared settings store: the single channel through which board / other-tab
  // changes arrive. GameStateProvider refreshes it on a settings_changed SSE
  // event and bumps `revision`; this page merges the new raw into the form.
  const storeRevision = useSettingsStore((s) => s.revision);
  const storeBeginPending = useSettingsStore((s) => s.beginPending);
  const storeEndPending = useSettingsStore((s) => s.endPending);
  // The device UI language drives the *server-localized* catalog: /api/menu-schema
  // returns labels/help/options in this locale. Tracked so a language change (from
  // the board or another tab) re-fetches the catalog in the new language.
  const deviceLanguage = useSettingsStore((s) => s.raw?.system?.ui_language);

  // Load the shared menu catalog. Its structure is fixed for the running backend
  // version, but its strings are localized server-side to the device UI language,
  // so it is fetched on mount and again whenever that language changes (below) --
  // not on every settings refresh. Treated as a required dependency: a failure
  // surfaces via the unreachable card rather than silently rendering hardcoded
  // labels that may have drifted from the catalog.
  const loadCatalog = useCallback(async () => {
    const data = await apiFetch('/api/menu-schema').then((r) => r.json());
    if (!data || data.error) {
      throw new Error('Menu catalog (GET /api/menu-schema) is unavailable');
    }
    setCatalog(data as MenuCatalog);
  }, []);

  // Auth-gated account list for the Lichess tab picker. Kept separate from
  // fetchSettings so Sign in / Retry can refresh accounts without reloading the
  // whole page. Outcomes mirror Connectivity's Accounts card: 401 opens the
  // login dialog, which reads the list again after it, and is `unauthorized`
  // (no empty claim) meanwhile; other errors are `failed`, success is `ready`
  // even when the list is empty.
  const fetchAccounts = useCallback(async function runFetchAccounts() {
    try {
      const r = await apiFetch('/api/accounts');
      if (requireLoginToLoad(r, runFetchAccounts)) {
        setAccounts([]);
        setAccountsState('unauthorized');
        return;
      }
      if (!r.ok) {
        setAccountsState('failed');
        return;
      }
      const data = await r.json();
      setAccounts(Array.isArray(data?.accounts) ? data.accounts : []);
      setAccountsState('ready');
    } catch {
      setAccountsState('failed');
    }
  }, [requireLoginToLoad]);

  // Fetch the mutable settings document. Reused for the initial load and the
  // SSE refresh. Engine lists, sprite sheets, accounts, agents, and live device
  // probes are not part of this: each is requested by the tab that displays it.
  const fetchSettings = useCallback(async () => {
    const settingsData = await apiFetch('/api/settings').then((r) => r.json());
    setRawSettings(settingsData);
    const parsed = withLiveClock(parseRawSettings(settingsData));
    setFormSettings(parsed);
    setOriginalSettings(parsed);
    return { settingsData };
  }, [withLiveClock]);

  // Fetch every registered agent and seed the per-agent edit forms. The API key
  // edit starts blank (write-only); model/base URL are seeded from the stored
  // config. An in-flight (unsaved) key edit is preserved across a refetch so a
  // background refresh does not wipe what the user is typing. Failures leave the
  // list empty; the Agents tab then shows nothing to configure.
  //
  // Exposed as a callback (not inlined in an effect) because an agent's
  // `configured` flag flips on an API-key save, which does not change any value
  // in `originalSettings` (keys are write-only and redacted). The Game tab's
  // Coach/Agent controls read that flag, so this must be re-run explicitly after
  // a save and on a background settings change -- otherwise a just-entered key
  // stays hidden until a full page reload.
  const fetchAgents = useCallback(async () => {
    try {
      const res = await apiFetch('/api/agents');
      const data = await res.json();
      const list: AgentInfo[] = Array.isArray(data.agents) ? (data.agents as AgentInfo[]) : [];
      setAgents(list);
      setAgentEdits((prev) => {
        const next: Record<string, AgentEdit> = {};
        for (const agent of list) {
          const priorDirty = prev[agent.id]?.api_key_dirty ?? false;
          next[agent.id] = {
            api_key: priorDirty ? prev[agent.id].api_key : '',
            api_key_dirty: priorDirty,
            model: agent.model,
            base_url: agent.base_url,
          };
        }
        return next;
      });
    } catch {
      setAgents([]);
      setAgentEdits({});
    }
  }, []);

  // React to a remote settings change (board menu or another browser tab). The
  // shared store -- refreshed by GameStateProvider's single EventSource on a
  // settings_changed SSE event -- bumps its `revision`; on each bump this merges
  // the authoritative raw into the form, field by field, keeping any value the
  // local user is mid-editing (tracked in pendingFormKeysRef) so a remote change
  // updates every untouched field without clobbering an in-flight edit. Agents
  // are not part of /api/settings, so refresh them too (a key added on the board
  // flips an agent to configured here).
  useEffect(() => {
    if (!initialLoadedRef.current) return;
    const raw = useSettingsStore.getState().raw;
    if (!raw) return;
    const incoming = withLiveClock(parseRawSettings(raw as SettingsData));
    setFormSettings((prev) => mergeFormPreservingPending(prev, incoming, pendingFormKeysRef.current));
    setOriginalSettings((prev) => mergeFormPreservingPending(prev, incoming, pendingFormKeysRef.current));
    if (activeTabRef.current === 'game' || activeTabRef.current === 'agents') {
      void fetchAgents();
    }
    // Runs on each store revision bump (a remote refresh). fetchAgents is a
    // stable useCallback, so listing it does not cause extra runs; parse/merge
    // helpers are module-level and the store/refs are read imperatively.
  }, [storeRevision, fetchAgents, withLiveClock]);

  // Re-fetch the catalog when the device UI language changes so the Settings
  // field labels, help, and option labels switch to the new locale. Skipped on
  // the initial load (the mount effect already fetched it); only a genuine later
  // change -- e.g. the language selector saved here, or a change on the board --
  // triggers a refetch. Failures are non-fatal: the previously loaded (other
  // language) catalog stays rendered rather than blanking the page.
  useEffect(() => {
    if (!initialLoadedRef.current) return;
    void loadCatalog().catch((e) => {
      console.error('Failed to reload localized catalog:', e);
    });
  }, [deviceLanguage, loadCatalog]);

  // Cancel a pending debounced save if the page unmounts, so a save never fires
  // against a torn-down component.
  useEffect(() => () => {
    if (autoSaveTimerRef.current) clearTimeout(autoSaveTimerRef.current);
  }, []);

  // Load the catalog and settings. Both are required to render the page, so
  // either failing shows the unreachable card (Retry re-runs this). Exposed as a
  // callback so Retry can call it without remounting. Effects cannot be async;
  // the work is awaited inside so state updates happen after the fetches, not
  // synchronously within the effect body.
  const loadPage = useCallback(async () => {
    setLoadFailed(false);
    setLoading(true);
    try {
      await Promise.all([loadCatalog(), fetchSettings()]);
      // Gate the remote-merge effect: only genuine remote refreshes after the
      // initial paint should overwrite the freshly loaded form.
      initialLoadedRef.current = true;
      setLoading(false);
    } catch (e) {
      console.error('Failed to load settings:', e);
      setLoadFailed(true);
      setLoading(false);
    }
  }, [fetchSettings, loadCatalog]);

  useEffect(() => {
    void loadPage();
  }, [loadPage]);

  // Mirror engineLevels into a ref so the cache check below can read the latest
  // cache without making loadEngineLevels depend on engineLevels. Depending on the
  // state directly made the callback identity change on every fetch, which re-ran
  // the levels-loading effect repeatedly (only the cache guard stopped a fetch
  // loop). Reading via the ref keeps loadEngineLevels stable so the effect runs
  // only when a selected engine actually changes.
  const engineLevelsRef = useRef(engineLevels);
  useEffect(() => {
    engineLevelsRef.current = engineLevels;
  }, [engineLevels]);

  // Load engine levels when engine changes
  const loadEngineLevels = useCallback(async (engineName: string) => {
    if (engineLevelsRef.current[engineName]) return engineLevelsRef.current[engineName];

    try {
      const response = await apiFetch(`/api/engines/${engineName}/levels`);
      const levels = await response.json();
      setEngineLevels((prev) => ({ ...prev, [engineName]: levels }));
      return levels;
    } catch {
      return [{ value: 'Default', label: t('settingsPage.players.defaultLevel') }];
    }
  }, [t]);

  // Load levels for the selected engines. Wrapped in an inline async function so
  // the state update inside loadEngineLevels happens after the awaited fetch, not
  // synchronously within the effect body (data fetching, not a render cascade).
  useEffect(() => {
    if (activeTab !== 'players') return;
    void (async () => {
      if (formSettings.player1.engine) await loadEngineLevels(formSettings.player1.engine);
      if (formSettings.player2.engine) await loadEngineLevels(formSettings.player2.engine);
    })();
  }, [activeTab, formSettings.player1.engine, formSettings.player2.engine, loadEngineLevels]);

  // Fetch the live model list for each agent that supports listing and has a key
  // stored. The endpoint uses each agent's *saved* key (server-side), so this runs
  // when the agent set/keys change (after a save). Only the Agents tab shows the
  // dropdown; other tabs must not call the provider. Agents without a key or that
  // use a free-text model get no fetch; their dropdown falls back to Default-only.
  useEffect(() => {
    if (activeTab !== 'agents') return;
    let cancelled = false;
    void (async () => {
      const results: Record<string, string[]> = {};
      await Promise.all(
        agents
          .filter((a) => a.supports_model_listing && a.api_key_set)
          .map(async (agent) => {
            try {
              // Authenticated: listing models calls the provider with the stored
              // API key, so the endpoint requires credentials.
              const res = await apiFetch(`/api/coach/models?agent=${encodeURIComponent(agent.id)}`);
              const data = await res.json();
              if (Array.isArray(data.models)) {
                results[agent.id] = data.models.map(String);
              }
            } catch {
              // Leave this agent's list empty; the dropdown still renders Default.
            }
          })
      );
      if (!cancelled) setAgentModels(results);
    })();
    return () => {
      cancelled = true;
    };
  }, [activeTab, agents]);

  // Fetch the selectable coaches and the coach the current selection resolves to.
  // The resolved coach depends on the *saved* selection and player Elos (server
  // side), so refetch after a save (originalSettings updates) and when the saved
  // player Elos change. Failures leave the list empty; the render falls back to
  // an Auto-only selector.
  useEffect(() => {
    if (activeTab !== 'game') return;
    let cancelled = false;
    void (async () => {
      try {
        const res = await apiFetch('/api/coaches');
        const data = await res.json();
        if (cancelled) return;
        setCoaches(Array.isArray(data.coaches) ? (data.coaches as CoachInfo[]) : []);
      } catch {
        if (!cancelled) {
          setCoaches([]);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [
    activeTab,
    originalSettings.game.coach_id,
    originalSettings.player1.elo,
    originalSettings.player2.elo,
    originalSettings.player1.type,
    originalSettings.player2.type,
  ]);

  // Debounce window for the auto-save. Collapses a burst of edits (e.g. dragging a
  // brightness slider) into a single POST, and is short enough that a change feels
  // immediate to a second screen watching for it.
  const AUTO_SAVE_DEBOUNCE_MS = 400;

  // Release the pending guard on `formKeys`, here and in the shared store, so a
  // remote refresh may update those fields again.
  const releasePendingFormKeys = (formKeys: string[]) => {
    pendingFormKeysRef.current = new Set(
      Array.from(pendingFormKeysRef.current).filter((k) => !formKeys.includes(k))
    );
    storeEndPending(formKeys.map(rawKeyForFormKey));
  };

  // The user cancelled the login a refused auto-save asked for, so the board
  // never received the edits: show its values again and drop the edits, with
  // no error, since nothing failed. A debounced save still waiting would
  // otherwise reopen the dialog just cancelled.
  const abandonUnsavedEdits = () => {
    if (autoSaveTimerRef.current) {
      clearTimeout(autoSaveTimerRef.current);
      autoSaveTimerRef.current = null;
    }
    releasePendingFormKeys(Array.from(pendingFormKeysRef.current));
    setFormSettings(originalSettings);
    setSaveState('idle');
  };
  // Its own login hold, so Cancel reverts only the auto-saved edits and an
  // explicit action refused on this page is not replaced by an auto-save.
  const { promptLogin: promptLoginToAutoSave } = useLoginRetry({ onAbandon: abandonUnsavedEdits });

  // Persist the current form now (value settings only -- never agent secrets),
  // reading the latest closures via refs because this runs from a debounced timer,
  // not inline. Every change is saved as chosen: a coach whose agent is not set up
  // is stored as such, and the board reads it as not configured and shows the
  // setup hint. Skipping the save instead left the page showing a value the board
  // never received, with no request and so no login prompt.
  //
  // A save the board refuses for want of a login is not a failure: the edits
  // stay pending and the status line clear while the login dialog is open, and
  // the login runs this again, which sends the form as it is then and still
  // without agent keys. Reporting it as an error showed "Could not save. Check
  // your connection" behind the dialog, and replaying the save with agent keys
  // wrote a key still being typed on the Agents tab.
  const performAutoSave = async (): Promise<void> => {
    // Snapshot the keys this save covers so edits arriving mid-save keep their
    // pending protection (and their own follow-up save) instead of being cleared.
    const savedFormKeys = Array.from(pendingFormKeysRef.current);
    setSaveState('saving');
    const outcome = (await saveSettingsRef.current?.({ includeAgentKeys: false })) ?? 'failed';
    if (outcome === 'refused') {
      setSaveState('idle');
      promptLoginToAutoSave(performAutoSave);
      return;
    }
    releasePendingFormKeys(savedFormKeys);
    setSaveState(outcome === 'saved' ? 'saved' : 'error');
  };

  const scheduleAutoSave = () => {
    if (autoSaveTimerRef.current) clearTimeout(autoSaveTimerRef.current);
    autoSaveTimerRef.current = setTimeout(() => {
      autoSaveTimerRef.current = null;
      void performAutoSave();
    }, AUTO_SAVE_DEBOUNCE_MS);
  };

  // Apply a value-setting change: update the form immediately (optimistic), mark
  // the touched keys pending so a concurrent remote refresh cannot clobber them,
  // and schedule the debounced save. There is no explicit Save button for value
  // settings -- the board saves each menu change the same way.
  const updateFormSettings = <T extends keyof FormSettings>(
    section: T,
    updates: Partial<FormSettings[T]>
  ) => {
    setFormSettings((prev) => ({
      ...prev,
      [section]: { ...prev[section], ...updates },
    }));
    Object.keys(updates).forEach((k) => pendingFormKeysRef.current.add(`${String(section)}.${k}`));
    storeBeginPending(rawKeysForFormUpdate(String(section), updates as Record<string, unknown>));
    scheduleAutoSave();
  };

  // Update one agent's edit form and mark that agent dirty. Agent credentials
  // (API key / model / base URL) are NOT auto-saved -- the key is a write-only
  // secret, so each agent card shows an explicit Save button while dirty. Editing
  // the API key sets its dirty flag so the save knows a blank value means "leave
  // unchanged" versus a real (typed) new key.
  const updateAgentEdit = (agentId: string, updates: Partial<AgentEdit>) => {
    setAgentEdits((prev) => {
      const base: AgentEdit = prev[agentId] ?? {
        api_key: '',
        api_key_dirty: false,
        model: '',
        base_url: '',
      };
      return { ...prev, [agentId]: { ...base, ...updates } };
    });
    setDirtyAgents((prev) => new Set(prev).add(agentId));
  };

  // Persist an agent's credentials explicitly (the full payload write includes
  // every agent's model/base URL and any dirty API key). Clears all agent dirty
  // flags on success because one full save persists them all; saveSettings itself
  // refetches the agent list so a just-saved key flips the agent to configured.
  // A refusal for want of a login runs this again after the login, so the
  // flags clear once the key is stored.
  const saveAgent = async (): Promise<void> => {
    const outcome = (await saveSettingsRef.current?.({ includeAgentKeys: true })) ?? 'failed';
    if (outcome === 'saved') setDirtyAgents(new Set());
    if (outcome === 'refused') promptLogin(saveAgent);
  };

  // Map a form-level "section.key" back to its raw centaur.ini identifier so a
  // completed save can release the store-level pending guard it set.
  const rawKeyForFormKey = (formKey: string): string => {
    const dot = formKey.indexOf('.');
    const section = formKey.slice(0, dot);
    const key = formKey.slice(dot + 1);
    return rawKeysForFormUpdate(section, { [key]: null })[0];
  };

  // Delete an agent's stored API key. A blank key on save means "leave unchanged"
  // (the secret is never fetched back), so removing a key needs an explicit call.
  // Acts immediately against the server rather than through the Save button so the
  // destructive intent is unambiguous; then refetches agents so api_key_set /
  // configured update (which may drop this agent from the Game > Agent selector and
  // re-point or disable the coach via the normalization effect). The local input is
  // reset so a since-cleared field cannot be re-saved as if unchanged. A
  // refusal for want of a login sends the request again after the login, past
  // the confirmation the user already answered.
  const clearAgentKey = async (agentId: string) => {
    if (!window.confirm(t('settingsPage.agentsUi.clearKeyConfirm'))) {
      return;
    }
    setAgentKeyErrors((prev) => {
      const next = { ...prev };
      delete next[agentId];
      return next;
    });
    const submit = async (): Promise<void> => {
      try {
        const res = await apiFetch(`/api/agents/${encodeURIComponent(agentId)}/clear-key`, {
          method: 'POST',
        });
        if (requireLogin(res, submit)) return;
        if (!res.ok) {
          throw new Error(`Request failed (${res.status})`);
        }
        setAgentEdits((prev) => ({
          ...prev,
          [agentId]: { ...(prev[agentId] ?? { model: '', base_url: '' }), api_key: '', api_key_dirty: false },
        }));
        await fetchAgents();
      } catch {
        setAgentKeyErrors((prev) => ({ ...prev, [agentId]: t('settingsPage.agentsUi.clearKeyFailed') }));
      }
    };
    await submit();
  };

  // Build the namespaced per-agent game keys to persist. Model/base URL are always
  // written (for agents that use them); the API key is written only when the user
  // typed a new one (blank = leave the stored secret unchanged, since it is never
  // fetched back). Mirrors coach_settings.namespaced_key(base, id) on the backend.
  const buildAgentKeyWrites = (): Record<string, string> => {
    const writes: Record<string, string> = {};
    for (const agent of agents) {
      const edit = agentEdits[agent.id];
      if (!edit) continue;
      writes[`coach_model_${agent.id}`] = edit.model;
      if (agent.requires_base_url) {
        writes[`coach_base_url_${agent.id}`] = edit.base_url;
      }
      if (edit.api_key_dirty && edit.api_key !== '') {
        writes[`coach_api_key_${agent.id}`] = edit.api_key;
      }
    }
    return writes;
  };

  // An agent can power the coach once it has an API key plus every required setting
  // -- either already saved (agent.configured) or entered in the current, unsaved
  // form (a pending, dirty key). Counting the pending key lets a user add a key and
  // pick that agent as the coach's in one go, before the key reaches the server.
  const agentReadyForCoach = (agent: AgentInfo): boolean => {
    if (agent.configured) return true;
    const edit = agentEdits[agent.id];
    if (!edit || !edit.api_key_dirty || edit.api_key === '') return false;
    return !agent.requires_base_url || edit.base_url !== '';
  };

  // Persist the whole form. ``includeAgentKeys`` is false for the automatic
  // value-setting save so a half-typed API key or unsaved model is never written
  // mid-edit; the explicit per-agent Save passes true to commit those secrets.
  // A refusal for want of a login is reported, not prompted for, because each
  // caller replays its own save: the auto-save must not replay with agent keys.
  const saveSettings = async (opts?: { includeAgentKeys?: boolean }): Promise<SettingsSaveOutcome> => {
    const includeAgentKeys = opts?.includeAgentKeys !== false;
    setSaving(true);
    try {
      const payload = {
        PlayerOne: formSettings.player1,
        PlayerTwo: formSettings.player2,
        game: {
          ...formSettings.game,
          ...(includeAgentKeys ? buildAgentKeyWrites() : {}),
          time_control: parseInt(formSettings.game.time_control),
        },
        // username is a read-only cached field (populated by the board on
        // authentication); never write it back, so a fresher board-resolved name
        // is not clobbered by this page's stale copy.
        // api_token is deliberately not written back: this page has no field for
        // it (the token is owned by the Accounts flow and the board), and the
        // unauthenticated GET redacts it to "". Echoing that blank back would ask
        // the server to erase a token the user never touched.
        lichess: { range: formSettings.lichess.range },
        sound: {
          sound: formSettings.sound.enabled ? 'on' : 'off',
          key_press: formSettings.sound.key_press ? 'on' : 'off',
          game_event: formSettings.sound.game_events ? 'on' : 'off',
          piece_event: formSettings.sound.piece_events ? 'on' : 'off',
          error: formSettings.sound.errors ? 'on' : 'off',
        },
        system: {
          inactivity_timeout: parseInt(formSettings.system.inactivity_timeout),
        },
        DATABASE: { database_uri: formSettings.system.database_uri },
      };

      const response = await apiFetch('/api/settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      
      if (response.status === 401) return 'refused';

      if (!response.ok) {
        const error = await response.json();
        console.error('Failed to save settings:', error);
        return 'failed';
      }
      
      setOriginalSettings(formSettings);
      // Refresh agents so a newly saved API key flips the agent to configured
      // right away -- the Game tab's Coach/Agent controls read that flag, and it
      // is not carried in /api/settings (keys are write-only). Other tabs do not
      // show that flag, so they do not wait on the agent list.
      if (activeTabRef.current === 'game' || activeTabRef.current === 'agents') {
        await fetchAgents();
      }
      return 'saved';
    } catch (e) {
      console.error('Failed to save settings:', e);
      return 'failed';
    } finally {
      setSaving(false);
    }
  };

  // Apply a timezone through the dedicated /api/system/timezone endpoint, which
  // both persists it and sets the OS clock. Kept separate from the generic
  // settings save because only this endpoint applies the change to the device;
  // the local form state is updated optimistically so the selector reflects the
  // choice immediately.
  const saveTimezone = async (tz: string) => {
    updateFormSettings('system', { timezone: tz });
    try {
      const response = await apiFetch('/api/system/timezone', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ timezone: tz }),
      });
      requireLogin(response, () => saveTimezone(tz));
    } catch (e) {
      console.error('Failed to set timezone:', e);
    }
  };

  // Change the device UI language through the dedicated /api/system/language
  // endpoint (auth-gated). Unlike the timezone there is no OS apply step -- the
  // locale only selects translations -- but the endpoint notifies the board so
  // its e-paper menu re-renders, and the resulting settings_changed refresh
  // switches this SPA's own language (via useDeviceLanguage) and re-fetches the
  // localized catalog. The form is updated optimistically so the selector and the
  // store-derived language reflect the choice immediately.
  const saveLanguage = async (code: string) => {
    updateFormSettings('system', { ui_language: code });
    try {
      const response = await apiFetch('/api/system/language', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ language: code }),
      });
      requireLogin(response, () => saveLanguage(code));
    } catch (e) {
      console.error('Failed to set language:', e);
    }
  };

  // Turn internet time sync on or off through the dedicated /api/system/ntp
  // endpoint (auth-gated), which runs the privileged helper and notifies the
  // board. Nothing about this lives in centaur.ini, so the generic settings save
  // must not carry it. The form is updated optimistically so the toggle responds
  // at once; the Device Clock card re-reads the real state on the settings_changed
  // refresh that follows, which is also what re-enables its "set from browser"
  // button when sync is switched off.
  const saveNtp = async (enabled: boolean) => {
    updateFormSettings('system', { ntp_enabled: enabled });
    try {
      const response = await apiFetch('/api/system/ntp', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled }),
      });
      requireLogin(response, () => saveNtp(enabled));
    } catch (e) {
      console.error('Failed to set network time sync:', e);
    }
  };

  // Keep the auto-save's ref pointing at the latest closure. Synced in an effect
  // (never mutated during render) so the debounced save and per-agent Save, which
  // run outside render, always see the current form.
  useEffect(() => {
    saveSettingsRef.current = saveSettings;
  });

  // Refresh the full engine list and the installed-engine subset used by the
  // player/analysis dropdowns. Returns the fetched list so callers can inspect
  // it (e.g. to resolve a display name) without waiting for the state update.
  const refreshEngines = useCallback(async (): Promise<EngineDefinition[]> => {
    const raw = await apiFetch('/api/engines/all').then((r) => r.json());
    const enginesData: EngineDefinition[] = Array.isArray(raw) ? raw : [];
    setEngines(enginesData);
    // Exclude installed-but-incomplete engines (a Maia awaiting repair) from the
    // playable set, mirroring the initial load.
    setInstalledEngines(enginesData.filter((e) => e.installed && !e.needs_repair));
    return enginesData;
  }, []);

  // Data that only one tab displays. The page shell (catalog + settings
  // document) is already on screen; these requests must not delay it, and a
  // tab that does not show the data must not make them.
  useEffect(() => {
    const wantsEngines = activeTab === 'players' || activeTab === 'game' || activeTab === 'engines';
    const wantsAccounts = activeTab === 'lichess';
    const wantsAgents = activeTab === 'game' || activeTab === 'agents';
    const wantsSprites = activeTab === 'display';
    if (wantsEngines) {
      void refreshEngines().catch(() => {
        // The shell is already up. A missed catalog leaves the engine
        // dropdowns empty; it must not surface as an unhandled rejection.
      });
    }
    if (wantsAccounts) void fetchAccounts();
    if (wantsAgents) void fetchAgents();
    if (!wantsSprites && activeTab !== 'system') return;

    let cancelled = false;
    void (async () => {
      if (wantsSprites) {
        try {
          const spritesData = await apiFetch('/api/sprites').then((r) => r.json());
          if (!cancelled) setSpriteSheets(parseSpriteSheets(spritesData));
        } catch {
          // Keep the default sheet already in state.
        }
      }
      if (activeTab !== 'system') return;
      try {
        const [timeRes, zonesRes] = await Promise.all([
          apiFetch('/api/system/time'),
          apiFetch('/api/system/timezones'),
        ]);
        if (cancelled) return;
        if (timeRes.ok) {
          const time = await timeRes.json() as { timezone?: unknown; ntp_enabled?: unknown };
          const next = { ...(liveClockRef.current ?? {}) };
          if (typeof time.timezone === 'string' && time.timezone) next.timezone = time.timezone;
          if (typeof time.ntp_enabled === 'boolean') next.ntp_enabled = time.ntp_enabled;
          liveClockRef.current = next;
          if (!cancelled) {
            setFormSettings((prev) => withLiveClock(prev));
            setOriginalSettings((prev) => withLiveClock(prev));
          }
        }
        if (zonesRes.ok) {
          const zones = await zonesRes.json() as { timezones?: MenuOption[] };
          if (!cancelled && Array.isArray(zones.timezones) && zones.timezones.length > 0) {
            setTimezoneOptions(zones.timezones);
          }
        }
      } catch {
        // The toggle stays at its default and the clock card reports its own failure.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [activeTab, refreshEngines, fetchAccounts, fetchAgents, withLiveClock]);

  // The stream is the ongoing source, shared by every open browser. A local
  // copy covers the moment after this page starts an install, before the next
  // sample arrives, and is dropped once the stream reports that engine active.
  const liveEngine = useLiveStatus()?.engine as unknown as EngineInstallStatus | null;
  const [optimisticInstall, setOptimisticInstall] = useState<EngineInstallStatus | null>(null);
  // Cancel clears the card before the next sample drops `interrupted`.
  const [hideInterrupted, setHideInterrupted] = useState(false);
  if (
    optimisticInstall &&
    liveEngine?.active &&
    liveEngine.engine === optimisticInstall.engine
  ) {
    setOptimisticInstall(null);
  }
  if (hideInterrupted && liveEngine && !liveEngine.interrupted) {
    setHideInterrupted(false);
  }
  const installStatus = liveEngine?.active
    ? liveEngine
    : hideInterrupted
      ? null
      : liveEngine?.interrupted
        ? liveEngine
        : optimisticInstall;
  const shownInstallingEngine =
    installingEngine ?? (installStatus?.active ? installStatus.engine : null);

  if (liveEngine?.active && liveEngine.engine) {
    installTrackRef.current = liveEngine.engine;
  }

  useEffect(() => {
    if (!liveEngine || liveEngine.active) return;
    const engineName = installTrackRef.current;
    if (!engineName) return;
    installTrackRef.current = null;
    void (async () => {
      const enginesData = await refreshEngines();
      setInstallingEngine(null);
      const result = liveEngine.result;
      if (result && result.success === false) {
        const label = enginesData.find((e) => e.name === engineName)?.display_name ?? engineName;
        setEngineError({
          engine: engineName,
          message: `${t('settingsPage.enginesUi.failInstall', { name: label })}${result.error ? ` ${result.error}` : ''}`,
        });
      } else if (result && result.success) {
        setEngineLevels((prev) => {
          const next = { ...prev };
          delete next[engineName];
          return next;
        });
      }
    })();
  }, [liveEngine, refreshEngines, t]);

  // Stop the running install. The build's process group is killed and its tree
  // is preserved, so the engine's card switches to offering Resume. The status
  // watcher owns the transition; nothing optimistic is set here because the
  // stop is cooperative and the install may take a moment to wind down.
  const stopInstall = useCallback(async () => {
    const engineName = installStatus?.engine;
    if (!engineName) return;
    setEngineError(null);
    const submit = async (): Promise<void> => {
      try {
        const response = await apiFetch('/api/engines/stop', { method: 'POST' });
        if (requireLogin(response, submit)) return;
        const data = await response.json().catch(() => ({}));
        if (!response.ok || data.success === false) {
          setEngineError({ engine: engineName, message: data.error || t('settingsPage.enginesUi.failStop', { name: engineName }) });
        }
      } catch (e) {
        console.error('Failed to stop engine install:', e);
        setEngineError({ engine: engineName, message: t('settingsPage.enginesUi.failStop', { name: engineName }) });
      }
    };
    await submit();
  }, [installStatus, requireLogin, t]);

  // Resume one paused install. The engine is named because several can be paused
  // at once; the backend takes the ref from that engine's own resume point, so
  // the rebuild reuses the preserved tree instead of re-cloning.
  const resumeInstall = useCallback(async (engineName: string) => {
    setEngineError(null);
    const submit = async (): Promise<void> => {
      try {
        const response = await apiFetch('/api/engines/resume', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ engine: engineName }),
        });
        if (requireLogin(response, submit)) return;
        const data = await response.json().catch(() => ({}));
        if (!response.ok || data.success === false) {
          setEngineError({ engine: engineName, message: data.error || t('settingsPage.enginesUi.failResume', { name: engineName }) });
          return;
        }
        // The board retires the engine's resume point when the build restarts, and
        // the paused controls are rendered from the engine list, so the list has to
        // be refetched for them to go away -- the same reason discard refetches.
        void refreshEngines();
        // Track this engine so the status watcher owns the in-progress UI and the
        // completion handling; show an immediate optimistic state until it polls.
        installTrackRef.current = engineName;
        setInstallingEngine(engineName);
        setOptimisticInstall({
          active: true,
          installing: true,
          engine: engineName,
          display_name: null,
          stage: 'starting',
          message: t('settingsPage.enginesUi.statusResuming'),
          percent: 0,
          interrupted: false,
          stopped: false,
          eta_seconds: null,
          result: null,
        });
      } catch (e) {
        console.error('Failed to resume engine install:', e);
        setEngineError({ engine: engineName, message: t('settingsPage.enginesUi.failResumeRetry', { name: engineName }) });
      }
    };
    await submit();
  }, [refreshEngines, requireLogin, t]);

  // Throw away a paused install: its build tree and its resume point. Confirmed
  // first because the tree can represent an hour of compiling, the deletion
  // cannot be undone, and this button sits beside Resume.
  const discardInstall = useCallback(async (engineName: string, displayName: string) => {
    if (!window.confirm(t('settingsPage.enginesUi.confirmDiscard', { name: displayName }))) return;
    setEngineError(null);
    const submit = async (): Promise<void> => {
      try {
        const response = await apiFetch('/api/engines/discard', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ engine: engineName }),
        });
        if (requireLogin(response, submit)) return;
        const data = await response.json().catch(() => ({}));
        if (!response.ok || data.success === false) {
          setEngineError({ engine: engineName, message: data.error || t('settingsPage.enginesUi.failDiscard', { name: displayName }) });
          return;
        }
        // The card's paused controls come from the engine list, so it has to be
        // refetched for them to disappear.
        void refreshEngines();
      } catch (e) {
        console.error('Failed to discard engine install:', e);
        setEngineError({ engine: engineName, message: t('settingsPage.enginesUi.failDiscard', { name: displayName }) });
      }
    };
    await submit();
  }, [refreshEngines, requireLogin, t]);

  // Dismiss an interrupted install: clears the persisted state so the banner
  // does not reappear on the next poll or reload.
  const cancelInstall = useCallback(async () => {
    const engineName = installStatus?.engine;
    setEngineError(null);
    // Named inner closure so a login-retry can re-run exactly this request. A
    // self-reference to the useCallback would have to be listed as its own
    // dependency, which the react-hooks rule rejects.
    const submit = async (): Promise<void> => {
      try {
        const response = await apiFetch('/api/engines/cancel', { method: 'POST' });
        if (requireLogin(response, submit)) return;
        const data = await response.json().catch(() => ({}));
        if (!response.ok || data.success === false) {
          if (engineName) {
            setEngineError({ engine: engineName, message: data.error || t('settingsPage.enginesUi.failCancel') });
          }
          return;
        }
        setHideInterrupted(true);
      } catch (e) {
        console.error('Failed to cancel engine install:', e);
        if (engineName) {
          setEngineError({ engine: engineName, message: t('settingsPage.enginesUi.failCancelRetry') });
        }
      }
    };
    await submit();
  }, [installStatus, requireLogin, t]);

  // The backend contract is POST /api/engines/{install,uninstall} with the
  // engine name in the JSON body (matching the legacy configure page). Install
  // runs asynchronously and is tracked via /api/engines/status; uninstall
  // completes synchronously in the request.
  const toggleEngine = useCallback(async (engineName: string, install: boolean, ref?: string) => {
    setEngineError(null);
    setInstallingEngine(engineName);
    const endpoint = install ? 'install' : 'uninstall';
    // Named inner closure so a login-retry replays this exact action; without
    // one the user would see only a red "auth required" message with no way to
    // authenticate. (A useCallback cannot queue itself as its own retry.)
    const submit = async (): Promise<void> => {
      try {
        // Only source-built installs carry a ref; uninstall and ref-less installs
        // send just the engine name (the backend treats a missing ref as canonical).
        const body: { engine: string; ref?: string } = { engine: engineName };
        if (install && ref) body.ref = ref;
        const response = await apiFetch(`/api/engines/${endpoint}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        if (response.status === 401) {
          // Clear the spinner before prompting: the action is paused on the
          // user, not in flight.
          setInstallingEngine(null);
          requireLogin(response, submit);
          return;
        }
        const data = await response.json().catch(() => ({}));
        if (!response.ok || data.success === false) {
          setInstallingEngine(null);
          setEngineError({
            engine: engineName,
            message: data.error || (install
              ? t('settingsPage.enginesUi.failInstall', { name: engineName })
              : t('settingsPage.enginesUi.failUninstall', { name: engineName })),
          });
          return;
        }
        if (install) {
          // Hand off to the status watcher: track this engine and show an immediate
          // optimistic progress state so the initiating client does not wait a full
          // poll interval. The watcher refines it and handles completion/failure.
          installTrackRef.current = engineName;
          setOptimisticInstall({
            active: true,
            installing: true,
            engine: engineName,
            display_name: null,
            stage: 'starting',
            message: t('settingsPage.enginesUi.statusStarting'),
            percent: 0,
            eta_seconds: null,
            interrupted: false,
            stopped: false,
            result: null,
          });
        } else {
          await refreshEngines();
          setInstallingEngine(null);
        }
      } catch (e) {
        console.error(`Failed to ${endpoint} engine:`, e);
        setInstallingEngine(null);
        setEngineError({
          engine: engineName,
          message: install
            ? t('settingsPage.enginesUi.failInstallRetry', { name: engineName })
            : t('settingsPage.enginesUi.failUninstallRetry', { name: engineName }),
        });
      }
    };
    await submit();
  }, [refreshEngines, requireLogin, t]);

  // Repair an installed-but-incomplete engine in place (a net-backed engine like
  // Maia whose weight download failed). The endpoint is @requires_auth and runs
  // asynchronously through the SAME install-status store as an install, so on
  // success this hands off to the shared status watcher exactly like a catalog
  // install (optimistic progress, completion/failure handled by the poll). On
  // 401 the action is re-queued and re-run after login, mirroring toggleEngine.
  const repairEngine = useCallback(async (engineName: string) => {
    setEngineError(null);
    setInstallingEngine(engineName);
    // Named inner closure so a login-retry replays the repair itself, rather
    // than an install/uninstall reconstructed from stashed arguments.
    const submit = async (): Promise<void> => {
      try {
        const response = await apiFetch('/api/engines/repair', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ engine: engineName }),
        });
        if (response.status === 401) {
          // Clear the spinner before prompting: the repair is paused on the
          // user, not in flight.
          setInstallingEngine(null);
          requireLogin(response, submit);
          return;
        }
        const data = await response.json().catch(() => ({}));
        if (!response.ok || data.success === false) {
          setInstallingEngine(null);
          setEngineError({ engine: engineName, message: data.error || t('settingsPage.enginesUi.failRepair', { name: engineName }) });
          return;
        }
        // Hand off to the status watcher exactly like an install.
        installTrackRef.current = engineName;
        setOptimisticInstall({
          active: true,
          installing: true,
          engine: engineName,
          display_name: null,
          stage: 'starting',
          message: t('settingsPage.enginesUi.statusStarting'),
          percent: 0,
          eta_seconds: null,
          interrupted: false,
          stopped: false,
          result: null,
        });
      } catch (e) {
        console.error('Failed to repair engine:', e);
        setInstallingEngine(null);
        setEngineError({ engine: engineName, message: t('settingsPage.enginesUi.failRepairRetry', { name: engineName }) });
      }
    };
    await submit();
  }, [requireLogin, t]);

  // Wipe and re-seed config/engines/<name>.uci from a live UCI probe. Busts the
  // cached Elo picker rows for that engine so the next open refetches /levels.
  const resetEngineProfiles = useCallback(async (engineName: string, displayName: string) => {
    if (!window.confirm(t('settingsPage.enginesUi.resetProfilesConfirm', { name: displayName }))) {
      return;
    }
    setEngineError(null);
    // Inner closure so a login-retry replays the reset without re-asking for the
    // confirmation the user has already given.
    const submit = async (): Promise<void> => {
      try {
        const response = await apiFetch(`/api/engines/${encodeURIComponent(engineName)}/profiles/reset`, {
          method: 'POST',
        });
        if (requireLogin(response, submit)) return;
        const data = await response.json().catch(() => ({}));
        if (!response.ok || data.success === false) {
          setEngineError({
            engine: engineName,
            message: data.error || t('settingsPage.enginesUi.resetProfilesFailed', { name: displayName }),
          });
          return;
        }
        setEngineLevels((prev) => {
          const next = { ...prev };
          delete next[engineName];
          return next;
        });
      } catch (e) {
        console.error('Failed to reset engine profiles:', e);
        setEngineError({
          engine: engineName,
          message: t('settingsPage.enginesUi.resetProfilesFailed', { name: displayName }),
        });
      }
    };
    await submit();
  }, [requireLogin, t]);

  // Acknowledge an engine's failure notice. The server owns the dismissed flag,
  // so this refreshes rather than hiding locally: a local-only hide would come
  // back on the next poll and make the button look broken. A failed dismiss is
  // logged and left alone -- the notice simply stays, which is the safe outcome
  // for a message about something being wrong.
  //
  // A 401 is the one failure that is not left alone: the flag is server-owned,
  // so without a login the button can never work, and this handler shows no
  // error, which would make it look simply broken.
  const dismissEngineFailure = useCallback(async (engineName: string) => {
    const submit = async (): Promise<void> => {
      try {
        const response = await apiFetch(`/api/engines/${encodeURIComponent(engineName)}/failure/dismiss`, {
          method: 'POST',
        });
        if (requireLogin(response, submit)) return;
        await refreshEngines();
      } catch (e) {
        console.error('Failed to dismiss engine failure:', e);
      }
    };
    await submit();
  }, [refreshEngines, requireLogin]);

  // Upload a custom engine binary or .tar.gz. The endpoint is @requires_auth and
  // completes in-request (no install thread), so on success the engine list is
  // refreshed immediately. On 401 the action is re-queued and re-run after login,
  // mirroring toggleEngine's flow. Returns true on success so the form can clear.
  const uploadCustomEngine = useCallback(async function runUploadCustomEngine(id: string, displayName: string, file: File): Promise<boolean> {
    setCustomEngineError(null);
    setCustomEngineBusy(true);
    try {
      const form = new FormData();
      form.append('id', id);
      form.append('display_name', displayName);
      // Browser sets the multipart Content-Type (with boundary); do not set it.
      form.append('file', file);
      const response = await apiFetch('/api/engines/upload', { method: 'POST', body: form });
      if (requireLogin(response, async () => { await runUploadCustomEngine(id, displayName, file); })) return false;
      const data = await response.json().catch(() => ({}));
      if (!response.ok || data.success === false) {
        setCustomEngineError(data.error || t('settingsPage.customEngines.uploadFailed'));
        return false;
      }
      await refreshEngines();
      return true;
    } catch (e) {
      console.error('Failed to upload custom engine:', e);
      setCustomEngineError(t('settingsPage.customEngines.uploadFailedRetry'));
      return false;
    } finally {
      setCustomEngineBusy(false);
    }
  }, [refreshEngines, requireLogin, t]);

  // Install a custom engine from an HTTPS URL. The endpoint is @requires_auth and
  // dispatches an async download/install tracked by the shared install-status
  // watcher, so on success this hands off (optimistic status) exactly like a
  // catalog install rather than refreshing here. Returns true so the form clears.
  const installCustomEngineFromUrl = useCallback(async function runInstallCustomEngineFromUrl(id: string, displayName: string, url: string): Promise<boolean> {
    setCustomEngineError(null);
    setCustomEngineBusy(true);
    try {
      const response = await apiFetch('/api/engines/install-url', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id, display_name: displayName, url }),
      });
      if (requireLogin(response, async () => { await runInstallCustomEngineFromUrl(id, displayName, url); })) return false;
      const data = await response.json().catch(() => ({}));
      if (!response.ok || data.success === false) {
        setCustomEngineError(data.error || t('settingsPage.customEngines.installFailed'));
        return false;
      }
      // Hand off to the status watcher with an immediate optimistic state.
      installTrackRef.current = id;
      setInstallingEngine(id);
      setOptimisticInstall({
        active: true,
        installing: true,
        engine: id,
        display_name: displayName,
        stage: 'starting',
        message: t('settingsPage.customEngines.starting'),
        percent: 0,
        eta_seconds: null,
        interrupted: false,
        stopped: false,
        result: null,
      });
      return true;
    } catch (e) {
      console.error('Failed to install custom engine from URL:', e);
      setCustomEngineError(t('settingsPage.customEngines.installFailedRetry'));
      return false;
    } finally {
      setCustomEngineBusy(false);
    }
  }, [requireLogin, t]);


  if (loading) {
    return (
      <div className="page container--lg">
        <div className="loading">{t('settingsPage.loading')}</div>
      </div>
    );
  }

  if (loadFailed) {
    return (
      <div className="page container--lg">
        <BoardUnreachableCard onRetry={() => void loadPage()} />
      </div>
    );
  }

  // The catalog is loaded once on mount and is required to render this page; the
  // loading/error gates above guarantee it is present here. This guard narrows
  // the type for the catalog-driven derivations below.
  if (!catalog) return null;

  const showHandBrainExplanation = 
    formSettings.player1.type === 'hand_brain' || 
    formSettings.player2.type === 'hand_brain';

  const engineOptions = installedEngines.map((e) => ({ value: e.name, label: e.display_name }));

  // Helper to get display name for an engine
  const getEngineDisplayName = (engineName: string): string => {
    const engine = installedEngines.find((e) => e.name === engineName);
    return engine?.display_name || engineName;
  };

  // Tabs, labels, icons and order all come from the shared catalog, so the board
  // menu and this page present the same sections in the same sequence.
  const lobbyNode = fieldById(catalog, 'players.lichess');
  const tabs: { id: SettingsTab; label: string; icon?: string }[] = [
    ...settingsTabsFromCatalog(catalog),
    // Lichess Lobby is a main-menu row on the board (above Original Centaur).
    // On the web it is a Settings tab in that same position: immediately before
    // the web-only Centaur tab. Label/icon come from the shared catalog node.
    { id: 'lichess', label: catalogLabel(catalog, 'players.lichess'), icon: typeof lobbyNode?.icon === 'string' ? lobbyNode.icon : 'lichess' },
    // Original Centaur is a web-only feature tab, so its label/icon come from the
    // web i18n rather than the shared board catalog. Always shown (discoverable)
    // even before Centaur is installed, so the import flow is reachable.
    { id: 'centaur', label: t('settingsPage.centaur.tabLabel'), icon: 'centaur' },
  ];

  const optionSet = (name: string): MenuOption[] => catalog.optionSets[name] ?? [];
  // The enhanced-clock preset list is generated server-side from the Python
  // preset registry (injected into /api/menu-schema) so it stays in lockstep
  // with the board. It is exposed to the Game tab through the `time_control_presets`
  // provider on gameMenuCtx; the custom-builder/base/notation/engine-delay lists
  // are authored option sets the menu engine resolves by name from the catalog,
  // so they no longer need per-list consts here.
  const timeControlPresetOptions = optionSet('time_control_presets');
  // Agent selector options (Game tab): every *configured* registered agent, built
  // from the live /api/agents list so a user-dropped agent module appears without
  // any catalog change. Only agents with a key and all required settings are
  // offered, since an unconfigured agent cannot power the coach. Disabling coaching
  // lives on the Coach persona selector (Coach = "Disabled"), not here.
  // Agents offerable as the coach's provider: those ready to power it, including one
  // whose key is typed but not yet saved, so it can be selected in the same save.
  const configuredAgents = agents.filter(agentReadyForCoach);
  const agentChoiceOptions: MenuOption[] = configuredAgents.map((agent) => ({
    value: agent.id,
    label: agent.name,
  }));
  // Never rewrite the stored provider on the user's behalf (adding/removing an API
  // key must not change the coach's agent). But a native <select> falls back to its
  // first option when its bound value is absent from the list, which would visually
  // show a configured agent that was never actually saved. So when the stored
  // provider is not among the configured agents (still "none" before any key, or an
  // agent whose key was removed), surface it as an explicit, honest option instead
  // of letting the control masquerade a different value.
  const currentProvider = formSettings.game.coach_provider;
  if (currentProvider && !configuredAgents.some((agent) => agent.id === currentProvider)) {
    const known = agents.find((agent) => agent.id === currentProvider);
    agentChoiceOptions.unshift({
      value: currentProvider,
      label: known ? t('settingsPage.agentsUi.agentNoKey', { name: known.name }) : t('settingsPage.agentsUi.selectAgent'),
    });
  }
  // The Coach selector always shows the real stored persona -- it is never masked
  // by agent availability. Masking it (forcing "Disabled" until an agent existed)
  // made the coach appear to flip from Disabled to Auto the moment an API key was
  // entered, because the un-masked default ("auto") was revealed. Entering a key
  // must never change the coach setting.
  const coachDisabled = formSettings.game.coach_id === 'off';
  // Build the Model dropdown options for one agent: a Default entry (blank -> the
  // agent's default model), then its live-fetched models. A currently-saved model
  // not in the live list is appended so it stays selectable rather than being
  // silently reset.
  const modelOptionsForAgent = (agentId: string, currentModel: string): MenuOption[] => {
    const models = agentModels[agentId] ?? [];
    const options: MenuOption[] = [
      { value: '', label: t('settingsPage.agentsUi.modelDefaultRecommended') },
      ...models.map((modelId) => ({ value: modelId, label: modelId })),
    ];
    if (currentModel && !models.includes(currentModel)) {
      options.push({ value: currentModel, label: t('settingsPage.agentsUi.modelCurrent', { model: currentModel }) });
    }
    return options;
  };

  // Field label/help come from the catalog (the single source of truth). Rich
  // help that needs JSX (links, <code>) is rendered inline at the call site; the
  // catalog only carries plain text. A missing id falls back to the id itself so
  // a catalog gap is visible rather than silently blank (guarded by a test).
  const fieldHelp = (id: string): string => fieldById(catalog, id)?.help ?? '';

  // Coach persona options for the provider-backed `coaches` select: Disabled +
  // Auto + every registered coach (name/elo/style). Same roster the board renders
  // from its `coaches` provider, so the two platforms cannot drift.
  const coachOptions: MenuOption[] = [
    { value: 'off', label: t('settingsPage.agentsUi.coachDisabled') },
    { value: 'auto', label: t('settingsPage.agentsUi.coachAuto') },
    ...coaches.map((c) => ({
      value: c.id,
      label: `${c.name} \u2014 ${c.elo} \u2014 ${c.character_type}`,
    })),
  ];

  // The web MenuContext: the injected side-effect boundary the catalog-driven
  // renderer reads/writes through. Stores map catalog stores to the form state
  // (with the analysis->game key translation the board adapter also does), and
  // providers back the runtime selects from the data this page already fetches.
  // Rebuilt each render so its getters read the latest form state; the engine is
  // pure over these getters, so visibility/enablement track edits immediately.
  const gameMenuCtx = new WebMenuContext(optionSet);
  gameMenuCtx.registerStore(
    'game',
    (key) => (formSettings.game as unknown as Record<string, FieldValue>)[key],
    (key, value) => {
      // The integer keys are edited as string selects; coerce them to the int
      // the backend stores. Toggles arrive as booleans and selects as strings,
      // matching what the hand-built rows persisted.
      const intRange = GAME_INT_SELECTS[key as keyof FormSettings['game']];
      const coerced = intRange ? parseIntInRange(String(value), intRange) : value;
      updateFormSettings('game', { [key]: coerced } as unknown as Partial<FormSettings['game']>);
    },
  );
  gameMenuCtx.registerStore(
    'analysis',
    (key) =>
      key === 'mode'
        ? formSettings.game.analysis_mode
        : key === 'engine'
          ? formSettings.game.analysis_engine
          : undefined,
    (key, value) => {
      if (key === 'mode') updateFormSettings('game', { analysis_mode: Boolean(value) });
      else if (key === 'engine') updateFormSettings('game', { analysis_engine: String(value) });
    },
  );
  gameMenuCtx.registerProvider('installed_engines', () => engineOptions);
  gameMenuCtx.registerProvider('time_control_presets', () => timeControlPresetOptions);
  gameMenuCtx.registerProvider('coaches', () => coachOptions);
  gameMenuCtx.registerProvider('agents_choices', () => agentChoiceOptions);
  // Piece-sprite picker (Display tab): the board's sprite list as image options,
  // so field.display.sprites renders as an image radio grid straight from the
  // catalog (CatalogField picks the image presentation from option.image). The
  // label is the humanized id; the image is the served sheet preview.
  gameMenuCtx.registerProvider('sprite_sheets', () =>
    spriteSheets.map((sheet) => ({
      value: sheet.id,
      label: sheet.id
        .split('_')
        .map((w) => (w ? w[0].toUpperCase() + w.slice(1) : w))
        .join(' '),
      image: buildApiUrl(spritePreviewPath(sheet)),
    })),
  );

  // Sound tab context: a single `sound` store over formSettings.sound. Every
  // sound row (master + per-category toggles) binds here, so the tab is rendered
  // entirely from the catalog's settings.sound children. The per-category
  // toggles carry an `enabledWhen` on `sound.enabled`, so they stay visible but
  // disabled while the master switch is off (a category has no effect then) --
  // the same catalog gate greys them here and renders them faded/non-selectable
  // on the board, so both platforms behave identically.
  const soundMenuCtx = new WebMenuContext(optionSet);
  soundMenuCtx.registerStore(
    'sound',
    (key) => (formSettings.sound as unknown as Record<string, FieldValue>)[key],
    (key, value) =>
      updateFormSettings('sound', { [key]: value } as Partial<FormSettings['sound']>),
  );

  // System tab device preferences (Sleep Timer, Timezone, Network Time,
  // Language), rendered from the catalog's `group.system.device`, which lists
  // the *shared* system.* nodes the board also renders -- so there is one node
  // set, not a web copy. The `system` store maps each shared bind key onto this
  // page's form/APIs: Sleep Timer's `sleep_seconds` is the form's
  // `inactivity_timeout` (applied live on Save), while Timezone, Network Time,
  // and Language each apply through their dedicated device endpoint rather than
  // the generic settings save. USB Gadget lives under Connectivity. The
  // `timezones` provider backs the node's `webProvider` override with the full
  // runtime list the board injects (the board itself uses its curated
  // `timezones_common`).
  const systemMenuCtx = new WebMenuContext(optionSet);
  systemMenuCtx.registerStore(
    'system',
    (key) =>
      key === 'sleep_seconds'
        ? formSettings.system.inactivity_timeout
        : (formSettings.system as unknown as Record<string, FieldValue>)[key],
    (key, value) => {
      if (key === 'timezone') saveTimezone(String(value));
      else if (key === 'ui_language') saveLanguage(String(value));
      else if (key === 'ntp_enabled') saveNtp(Boolean(value));
      else if (key === 'sleep_seconds')
        updateFormSettings('system', { inactivity_timeout: String(value) });
      else
        updateFormSettings('system', {
          [key]: value,
        } as unknown as Partial<FormSettings['system']>);
    },
  );
  systemMenuCtx.registerProvider('timezones', () =>
    timezoneOptions.length > 0 ? timezoneOptions : optionSet('timezones'),
  );

  // Per-slot Players context: each card is rendered from the shared catalog
  // container `settings.player_detail` (the same nodes the board renders), so the
  // web no longer hand-composes one CatalogField per player field. One context is
  // built per slot because the slot is the store scope -- the `player` store maps
  // the catalog's player.* keys onto that slot's form state, and the providers
  // (installed engines, per-engine levels, and the slot's account list) close over
  // the slot. Rebuilt each render so gating (visibleWhen/enabledWhen) tracks edits.
  const buildPlayerCtx = (playerKey: 'player1' | 'player2'): WebMenuContext => {
    const ctx = new WebMenuContext(optionSet);
    // The Name field defaults per slot ("Player 1"/"Player 2"), so its empty-state
    // hint comes from the context rather than a single shared catalog valueDefault
    // -- the web twin of the board's per-slot {fn:player_name} compute.
    ctx.registerPlaceholder('field.player.name', playerKey === 'player1' ? t('settingsPage.players.namePlaceholder1') : t('settingsPage.players.namePlaceholder2'));
    ctx.registerStore(
      'player',
      (key) => (formSettings[playerKey] as unknown as Record<string, FieldValue>)[key],
      (key, value) => {
        // Changing the engine resets the profile to Default: an engine's profiles
        // are engine-specific, so carrying the old selection to a new engine would
        // bind a profile it does not have. Think Time is stored as a number.
        if (key === 'engine')
          updateFormSettings(playerKey, { engine: String(value), elo: 'Default' });
        else if (key === 'think_time')
          updateFormSettings(playerKey, { think_time: parseThinkTime(String(value)) });
        else
          updateFormSettings(playerKey, { [key]: value } as unknown as Partial<PlayerSettings>);
      },
    );
    ctx.registerStore(
      'game',
      (key) => (formSettings.game as unknown as Record<string, FieldValue>)[key],
      (key, value) => {
        updateFormSettings('game', { [key]: value } as unknown as Partial<FormSettings['game']>);
      },
    );
    ctx.registerProvider('installed_engines', () => engineOptions);
    ctx.registerProvider(
      'engine_levels',
      () =>
        engineLevels[formSettings[playerKey].engine] ?? [{ value: 'Default', label: t('settingsPage.players.defaultLevel') }],
    );
    return ctx;
  };

  // Swap Sides (players.swap_sides) writes Player 1's colour, which is the
  // colour standing at the near end; it is rendered between the two cards
  // because it changes both seats. The card titles follow it, as the board's
  // {fn:player1_seat}/{fn:player2_seat} rows do.
  const swapSidesNode = fieldById(catalog, 'players.swap_sides');
  const swapSidesCtx = new WebMenuContext(optionSet);
  swapSidesCtx.registerStore(
    'player1',
    (key) => (formSettings.player1 as unknown as Record<string, FieldValue>)[key],
    (key, value) =>
      updateFormSettings('player1', { [key]: value } as unknown as Partial<PlayerOneSettings>),
  );
  const nearIsBlack = formSettings.player1.color === 'black';
  const colourName = (isBlack: boolean) => t(isBlack ? 'color.black' : 'color.white');
  const nearSideTitle = t('settingsPage.nearSideTitle', { color: colourName(nearIsBlack) });
  const farSideTitle = t('settingsPage.farSideTitle', { color: colourName(!nearIsBlack) });

  // One player card: the catalog-driven fields (from settings.player_detail, in
  // the board's order) inside the slot's Card, plus the human-only analysis-engine
  // hint (the Hand+Brain explainer is a separate card rendered once, below).
  const renderPlayerCard = (playerKey: 'player1' | 'player2', title: string) => {
    const ctx = buildPlayerCtx(playerKey);
    const rows = buildSections(catalog, 'settings.player_detail', ctx.get).flatMap((section) =>
      section.rows.map((node) =>
        renderCatalogRow(node, ctx, {
          helpExtra:
            node.id === 'field.player.elo' ? (
              <Link
                to={engineProfilesPath(formSettings[playerKey].engine, {
                  profile: formSettings[playerKey].elo,
                  from: 'players',
                })}
              >
                {t('settingsPage.players.editProfiles')}
              </Link>
            ) : undefined,
        }),
      ),
    );
    return (
      <Card className="mb-6">
        <CardHeader title={title} />
        {rows}
        {formSettings[playerKey].type === 'human' && (
          <p className="text-muted" style={{ fontSize: '0.875rem', marginTop: '0.5rem' }}>
            <Trans
              i18nKey="settingsPage.players.hintsWillUse"
              values={{ engine: getEngineDisplayName(formSettings.game.analysis_engine || 'stockfish') }}
              components={[<strong key="engine" />]}
            />
          </p>
        )}
      </Card>
    );
  };

  return (
    <>
      <div className="page">
      <div className="subnav-layout settings-layout">
        <aside className="subnav-sidebar">
        {tabs.map((tab) => (
          <button
            key={tab.id}
            className={`subnav-item ${activeTab === tab.id ? 'active' : ''}`}
            onClick={() => setActiveTab(tab.id)}
            title={tab.label}
          >
            <span className="subnav-icon">{tab.icon ? <MenuIcon name={tab.icon} /> : null}</span>
            <span className="subnav-label">{tab.label}</span>
          </button>
        ))}
      </aside>

      <main className="subnav-content">
        {/* PLAYERS TAB */}
        {activeTab === 'players' && (
          <section>
            <h2 className="page-title">{t('settingsPage.players.title')}</h2>
            <p className="text-muted mb-6">{t('settingsPage.players.description')}</p>

            {/* Both cards are rendered from the shared catalog container
                settings.player_detail via renderPlayerCard, so the web and board
                show the same fields, order, and gating. */}
            {renderPlayerCard('player1', nearSideTitle)}
            {swapSidesNode && (
              <Card className="mb-6">{renderCatalogRow(swapSidesNode, swapSidesCtx)}</Card>
            )}
            {renderPlayerCard('player2', farSideTitle)}

            {/* Hand+Brain Explanation */}
            {showHandBrainExplanation && (
              <Card variant="muted" className="mt-6">
                <h3 className="settings-group-title">{t('settingsPage.handBrain.title')}</h3>
                <p className="text-muted mb-4">
                  {t('settingsPage.handBrain.intro')}
                </p>
                <div className="grid grid--2 gap-4">
                  <div className="hb-mode-card hb-normal">
                    <strong>{t('settingsPage.handBrain.normalTitle')}</strong>
                    <p>
                      <strong>{t('settingsPage.handBrain.normalBrainLabel')}</strong> {t('settingsPage.handBrain.normalBrain')}<br />
                      <strong>{t('settingsPage.handBrain.normalHandLabel')}</strong> {t('settingsPage.handBrain.normalHand')}<br />
                      <em>{t('settingsPage.handBrain.normalNote')}</em>
                    </p>
                  </div>
                  <div className="hb-mode-card hb-reverse">
                    <strong>{t('settingsPage.handBrain.reverseTitle')}</strong>
                    <p>
                      <strong>{t('settingsPage.handBrain.reverseBrainLabel')}</strong> {t('settingsPage.handBrain.reverseBrain')}<br />
                      <strong>{t('settingsPage.handBrain.reverseHandLabel')}</strong> {t('settingsPage.handBrain.reverseHand')}<br />
                      <em>{t('settingsPage.handBrain.reverseNote')}</em>
                    </p>
                  </div>
                </div>
              </Card>
            )}
          </section>
        )}

        {/* GAME TAB */}
        {activeTab === 'game' && (
          <section>
            <h2 className="page-title">{t('settingsPage.game.title')}</h2>
            <p className="text-muted mb-6">{t('settingsPage.game.description')}</p>

            {/* The whole Game tab is now rendered from the shared catalog's
                `settings.game` container by the web menu engine: its `group`
                nodes (Chess Clock, Variant, Analysis, Pondering, Coach, Move
                History) become cards and each leaf becomes a control, driven by
                the same nodes the board flattens into rows. gameMenuCtx supplies
                values, runtime option lists, and gating (incl. the analysis->game
                key translation and coach enable gating). Adding or re-gating a
                node in menu.json (e.g. Analysis Time) now surfaces on both
                platforms with no hand-edited JSX. */}
            <MenuContainer catalog={catalog} containerId="settings.game" ctx={gameMenuCtx} />
          </section>
        )}

        {/* AGENTS TAB */}
        {activeTab === 'agents' && (
          <section>
            <h2 className="page-title">{t('settingsPage.agents.title')}</h2>
            <p className="text-muted mb-6">
              {t('settingsPage.agents.description')}
            </p>

            {agents.length === 0 ? (
              <Card className="mb-6">
                <p className="text-muted">{t('settingsPage.agentsUi.none')}</p>
              </Card>
            ) : (
              // One card per registered agent. Every agent stores its own key/model
              // (and base URL when required), independent of which agent is active,
              // so the user can pre-configure several and switch between them under
              // Game > Coach. The API key is write-only: the stored value is never
              // sent to the browser, so the field shows a "saved" placeholder and a
              // blank submit leaves the stored key unchanged.
              agents.map((agent) => {
                const edit = agentEdits[agent.id] ?? {
                  api_key: '',
                  api_key_dirty: false,
                  model: agent.model,
                  base_url: agent.base_url,
                };
                const isActive =
                  !coachDisabled && formSettings.game.coach_provider === agent.id;
                const guidance =
                  COACH_API_KEY_GUIDANCE[agent.id as keyof typeof COACH_API_KEY_GUIDANCE];
                const usesFreeTextModel = agent.fields.some(
                  (f) => f.key_base === 'coach_model' && f.kind === 'model_text'
                );
                // The agent (possibly a user-supplied module) declares this URL, so it
                // is scheme-checked before becoming an href; null means show no link.
                const infoHref = externalLinkHref(agent.info_url);
                return (
                  <Card key={agent.id} className="mb-6">
                    <CardHeader
                      title={agent.name}
                      action={isActive ? <Badge variant="success">{t('settingsPage.agentsUi.active')}</Badge> : undefined}
                    />
                    {/* Description and the agent's own documentation link share one
                        paragraph so the card keeps a single introductory block
                        whether the agent declares a link, a description, or both. */}
                    {(agent.description || infoHref) && (
                      <p className="text-muted mb-4" style={{ fontSize: '0.85em' }}>
                        {agent.description}
                        {agent.description && infoHref ? ' ' : null}
                        {infoHref && (
                          <a href={infoHref} target="_blank" rel="noopener noreferrer">
                            {t('settingsPage.moreInfo', { name: agent.name })}
                          </a>
                        )}
                      </p>
                    )}

                    <FormRow
                      label={t('settingsPage.agentsUi.apiKeyLabel')}
                      help={
                        // Keep all explanatory text in the left help column (which
                        // grows to fill the row) rather than in the fixed-width
                        // control column, where a long provider hint wraps into a
                        // tall, awkward block beside the input. Matches every other
                        // settings row's layout.
                        <>
                          {t('settingsPage.agentsUi.apiKeyHelp')}
                          {guidance && (
                            <>
                              {' '}
                              {t(guidance.textKey)}
                              {guidance.url && guidance.linkKey && (
                                <>
                                  {' '}
                                  <a href={guidance.url} target="_blank" rel="noreferrer">
                                    {t(guidance.linkKey)}
                                  </a>
                                </>
                              )}
                            </>
                          )}
                        </>
                      }
                    >
                      <div style={{ display: 'flex', flexDirection: 'column', gap: '0.4em' }}>
                        <Input
                          type="password"
                          autoComplete="off"
                          // Widened (~1.3x the default) so the longer "Key saved --
                          // leave blank to keep" placeholder is fully visible rather
                          // than clipped.
                          size={32}
                          placeholder={
                            agent.api_key_set
                              ? t('settingsPage.agentsUi.keyPlaceholderSaved')
                              : t('settingsPage.agentsUi.keyPlaceholderEnter')
                          }
                          value={edit.api_key}
                          onChange={(e) =>
                            updateAgentEdit(agent.id, { api_key: e.target.value, api_key_dirty: true })
                          }
                        />
                        {/* Deleting the stored key is only possible when one exists;
                            a blank save leaves it unchanged, so this is the only way
                            to remove a mistyped or rotated key. */}
                        {agent.api_key_set && (
                          <Button
                            variant="danger"
                            size="sm"
                            onClick={() => {
                              void clearAgentKey(agent.id);
                            }}
                          >
                            {t('settingsPage.agentsUi.clearKey')}
                          </Button>
                        )}
                        {agentKeyErrors[agent.id] && (
                          <p className="text-danger" style={{ fontSize: '0.8em', margin: 0 }}>
                            {agentKeyErrors[agent.id]}
                          </p>
                        )}
                      </div>
                    </FormRow>

                    {usesFreeTextModel ? (
                      // Free-text model: this agent has no canonical model list
                      // (e.g. a custom OpenAI-compatible endpoint with
                      // deployment-specific ids).
                      <FormRow label={t('settingsPage.agentsUi.modelLabel')} help={t('settingsPage.agentsUi.modelHelpFree')}>
                        <Input
                          type="text"
                          autoComplete="off"
                          placeholder={t('settingsPage.agentsUi.modelDefault')}
                          value={edit.model}
                          onChange={(e) => updateAgentEdit(agent.id, { model: e.target.value })}
                        />
                      </FormRow>
                    ) : (
                      // Live model dropdown fetched from the agent's endpoint (using
                      // its stored key) so only valid, available models are shown. A
                      // saved model no longer listed is kept as an explicit option.
                      <FormRow label={t('settingsPage.agentsUi.modelLabel')} help={t('settingsPage.agentsUi.modelHelpFetched')}>
                        <Select
                          value={edit.model}
                          options={modelOptionsForAgent(agent.id, edit.model)}
                          onChange={(e) => updateAgentEdit(agent.id, { model: e.target.value })}
                        />
                      </FormRow>
                    )}

                    {agent.requires_base_url && (
                      <FormRow label={t('settingsPage.agentsUi.baseUrlLabel')} help={t('settingsPage.agentsUi.baseUrlHelp')}>
                        <Input
                          type="text"
                          autoComplete="off"
                          placeholder={t('settingsPage.agentsUi.baseUrlPlaceholder')}
                          value={edit.base_url}
                          onChange={(e) => updateAgentEdit(agent.id, { base_url: e.target.value })}
                        />
                      </FormRow>
                    )}

                    {/* Agent credentials are write-only secrets, so unlike value
                        settings they are not auto-saved on keystroke; this explicit
                        Save commits the key/model/base URL once the user is done. */}
                    {dirtyAgents.has(agent.id) && (
                      <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: '0.5em' }}>
                        <Button
                          variant="success"
                          disabled={saving}
                          onClick={() => {
                            void saveAgent();
                          }}
                        >
                          {saving ? t('settingsPage.agentsUi.saving') : t('settingsPage.agentsUi.save')}
                        </Button>
                      </div>
                    )}
                  </Card>
                );
              })
            )}
          </section>
        )}

        {/* DISPLAY TAB */}
        {activeTab === 'display' && (
          <section>
            <h2 className="page-title">{t('settingsPage.display.title')}</h2>
            <p className="text-muted mb-6">{t('settingsPage.display.description')}</p>

            {/* The whole Display tab renders from the SAME settings.display
                container the board flattens onto its Display screen -- one shared
                tree, no web-only duplicate. Its transparent groups become the
                E-Paper Display and LEDs cards here (the board renders their rows
                flat). gameMenuCtx supplies the shared game/analysis stores and the
                sprite_sheets image provider: Text Size and Sprites use
                CatalogField's option-metadata presentations (font_size -> scaled
                text preview; image -> image radio grid), and the visibility
                toggles disable via their catalog enabledWhen on analysis.mode
                (Show Graph additionally requires Show Analysis). */}
            <MenuContainer catalog={catalog} containerId="settings.display" ctx={gameMenuCtx} />

            {/* E-paper waveform/refresh tuning. Lives under Display (not System)
                because it configures the display hardware. Always shown: a
                missing or failed panel is the recovery path, not a reason to
                hide the only control that can pick a waveform for the next boot. */}
            <DisplayTuningCard />
          </section>
        )}

        {/* SOUND TAB */}
        {activeTab === 'sound' && (
          <section>
            <h2 className="page-title">{t('settingsPage.sound.title')}</h2>
            <p className="text-muted mb-6">{t('settingsPage.sound.description')}</p>

            {/* Fully catalog-driven: row order, labels, help, and state icons all
                come from the settings.sound children in menu.json, rendered by the
                shared web menu engine -- the same nodes the board flattens into its
                Sound submenu. soundMenuCtx supplies the `sound` store. */}
            <MenuContainer catalog={catalog} containerId="settings.sound" ctx={soundMenuCtx} />
          </section>
        )}

        {/* CONNECTIVITY TAB */}
        {activeTab === 'connectivity' && <ConnectivityPanel catalog={catalog} />}

        {/* ENGINES TAB */}
        {activeTab === 'engines' && (
          <section>
            {profileEngineName ? (
              <EngineProfileEditor
                key={profileEngineName}
                engineName={profileEngineName}
                displayName={
                  engines.find((e) => e.name === profileEngineName)?.display_name
                  ?? profileEngineName
                }
                initialProfileId={profileQueryId}
                backLabel={profileFrom ? t(ENGINE_PROFILES_BACK_LABEL[profileFrom]) : undefined}
                onBack={() =>
                  navigate(
                    profileFrom
                      ? `/settings/${ENGINE_PROFILES_BACK_TAB[profileFrom]}`
                      : '/settings/engines',
                  )
                }
                onProfilesReset={() => {
                  setEngineLevels((prev) => {
                    const next = { ...prev };
                    delete next[profileEngineName];
                    return next;
                  });
                }}
              />
            ) : (
              <>
                <h2 className="page-title">{t('settingsPage.engines.title')}</h2>
                <p className="text-muted mb-6">{t('settingsPage.engines.description')}</p>

                <EngineDefaultsCard />
                <SyzygyCard />

                <EnginesList
                  engines={engines}
                  installingEngine={shownInstallingEngine}
                  installStatus={installStatus}
                  engineError={engineError}
                  onToggle={toggleEngine}
                  onRepair={repairEngine}
                  onStop={stopInstall}
                  onResume={resumeInstall}
                  onDiscard={discardInstall}
                  onCancel={cancelInstall}
                  onConfigureProfiles={(engine) => navigate(engineProfilesPath(engine.name))}
                  onResetProfiles={resetEngineProfiles}
                  onDismissFailure={dismissEngineFailure}
                />

                <CustomEnginesPanel
                  customEngines={engines.filter((e) => e.is_custom)}
                  installingEngine={shownInstallingEngine}
                  busy={customEngineBusy}
                  error={customEngineError}
                  onUpload={uploadCustomEngine}
                  onInstallUrl={installCustomEngineFromUrl}
                  onUninstall={(name) => toggleEngine(name, false)}
                />
              </>
            )}
          </section>
        )}

        {/* SYSTEM TAB */}
        {activeTab === 'system' && (
          <section>
            <h2 className="page-title">{t('settingsPage.system.title')}</h2>
            <p className="text-muted mb-6">{t('settingsPage.system.description')}</p>

            <SystemInfoCard />

            {/* Device card: Sleep Timer, Timezone, Network Time, and Language.
                These are the shared catalog's `group.system.device` nodes -- the
                same system.* nodes the board's System menu renders. systemMenuCtx
                maps each bind: Sleep Timer -> [system] inactivity_timeout
                (applied live on Save & Apply); Timezone/Network Time/Language ->
                their dedicated device endpoints. The timezone list is the full
                runtime set (the node's webProvider override); the board uses its
                curated list. USB Gadget is under Connectivity.

                The rows are rendered directly (buildSections + renderCatalogRow,
                the same pattern the Players tab uses) so the page supplies the
                titled Card shell. Passing `group.system.device` to MenuContainer
                would emit an untitled card, since a group used as the container
                yields its children as ungrouped (title-less) rows. */}
            <Card className="mb-6">
              <CardHeader title={t('settingsPage.system.deviceTitle')} />
              <p className="text-muted mb-4">{t('settingsPage.system.deviceDescription')}</p>
              {buildSections(catalog, 'group.system.device', systemMenuCtx.get).flatMap((section) =>
                section.rows.map((node) => renderCatalogRow(node, systemMenuCtx)),
              )}
            </Card>

            {/* Sits directly under the Network Time toggle it reports on: the
                toggle sets the policy, this card shows what the board's clock
                actually reads and offers the manual correction for when sync is
                off (the case that produced a board hours behind the browser). */}
            <DeviceClockCard />

            <Card className="mb-6">
              <CardHeader title={t('settingsPage.updates.cardTitle')} />
              <UpdateManager catalog={catalog} />
            </Card>

            <PasswordChange />
            <CertificateCard />
            <ResetActions />

            {/* Game Database and Diagnostics live near the end as secondary,
                collapsed-by-default sections: rarely-changed setup and
                troubleshooting tools kept out of the way until opened. */}
            <CollapsibleCard title={t('settingsPage.gameDatabase.title')}>
              <p className="text-muted mb-4">
                <Trans i18nKey="settingsPage.gameDatabase.intro" components={[<code key="code" />]} />
              </p>
              <FormRow label={catalogLabel(catalog, 'field.system.database_uri')} help={fieldHelp('field.system.database_uri')}>
                <Input
                  value={formSettings.system.database_uri}
                  placeholder={t('settingsPage.gameDatabase.placeholder')}
                  onChange={(e) => updateFormSettings('system', { database_uri: e.target.value })}
                />
              </FormRow>
              <Card variant="muted" className="mt-4">
                <strong>{t('settingsPage.gameDatabase.supportedTitle')}</strong>
                <ul className="mt-2 ml-4 list-disc text-muted">
                  {DATABASE_URI_EXAMPLES.map(({ uri, engineKey }) => (
                    <li key={uri}><code>{uri}</code> - {t(engineKey)}</li>
                  ))}
                </ul>
              </Card>
            </CollapsibleCard>

            <DiagnosticsCard />

            {/* Power (Shutdown/Reboot) sits at the very bottom of the tab: it
                takes the board and web UI offline, so it is placed after the
                routine settings and the collapsed setup/diagnostics sections. */}
            <PowerActions />
          </section>
        )}

        {/* LICHESS LOBBY TAB -- board main-menu counterpart, immediately before Centaur */}
        {activeTab === 'lichess' && (
          <section>
            <LichessLobbyCard
              catalog={catalog}
              accounts={accounts}
              accountsState={accountsState}
              accountId={formSettings.game.lichess_account}
              onAccountChange={(id) => {
                updateFormSettings('game', { lichess_account: id });
              }}
              onAccountsChanged={() => {
                void fetchAccounts();
              }}
              rated={formSettings.game.lichess_rated}
              onRatedChange={(value) => {
                updateFormSettings('game', { lichess_rated: value });
              }}
              clock={formSettings.game.lichess_clock}
              onClockChange={(value) => {
                updateFormSettings('game', { lichess_clock: value });
              }}
              color={formSettings.game.lichess_color}
              onColorChange={(value) => {
                updateFormSettings('game', { lichess_color: value });
              }}
            />
          </section>
        )}

        {/* ORIGINAL CENTAUR TAB */}
        {activeTab === 'centaur' && <CentaurSettings />}
      </main>

      {/* Auto-save indicator. Value settings save automatically on change (no
          Save button); this transient status confirms the write reached the
          board. A failure surfaces here rather than silently dropping the edit. */}
      {saveState !== 'idle' && (
        <div className={`save-indicator save-indicator-${saveState}`} role="status" aria-live="polite">
          {saveState === 'saving' && t('settingsPage.saving')}
          {saveState === 'saved' && t('settingsPage.saved')}
          {saveState === 'error' && t('settingsPage.saveError')}
        </div>
      )}
      </div>
      </div>
    </>
  );
}

// Helper Components

// Add/manage operator-supplied engines: upload a binary/.tar.gz or install one
// from an HTTPS URL, and uninstall existing ones. Catalog engines are handled by
// EnginesList; this panel only ever deals with engines flagged `is_custom`.
type CustomEngineMode = 'upload' | 'url';

function CustomEnginesPanel({
  customEngines,
  installingEngine,
  busy,
  error,
  onUpload,
  onInstallUrl,
  onUninstall,
}: {
  customEngines: EngineDefinition[];
  installingEngine: string | null;
  busy: boolean;
  error: string | null;
  onUpload: (id: string, displayName: string, file: File) => Promise<boolean>;
  onInstallUrl: (id: string, displayName: string, url: string) => Promise<boolean>;
  onUninstall: (name: string) => void;
}) {
  const { t } = useTranslation();
  const [mode, setMode] = useState<CustomEngineMode>('upload');
  const [id, setId] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [url, setUrl] = useState('');
  const [file, setFile] = useState<File | null>(null);
  // Bumped after a successful upload to reset the uncontrolled file input (its
  // value cannot be cleared by React state alone).
  const [fileInputKey, setFileInputKey] = useState(0);

  const resetForm = () => {
    setId('');
    setDisplayName('');
    setUrl('');
    setFile(null);
    setFileInputKey((k) => k + 1);
  };

  const canSubmit =
    !busy &&
    id.trim() !== '' &&
    displayName.trim() !== '' &&
    (mode === 'upload' ? file !== null : url.trim() !== '');

  const handleSubmit = async () => {
    if (!canSubmit) return;
    const ok =
      mode === 'upload'
        ? await onUpload(id.trim(), displayName.trim(), file as File)
        : await onInstallUrl(id.trim(), displayName.trim(), url.trim());
    if (ok) resetForm();
  };

  return (
    <Card className="mb-6">
      <CardHeader title={t('settingsPage.customEngines.title')} />
      <p className="text-muted mb-4">
        <Trans i18nKey="settingsPage.customEngines.intro" components={[<code key="code" />]} />
      </p>

      {customEngines.length > 0 && (
        <div className="engines-grid mb-6">
          {customEngines.map((engine) => (
            <div key={engine.name} className="custom-engine-row">
              <div>
                <div className="custom-engine-name">{engine.display_name}</div>
                <div className="text-muted custom-engine-meta">
                  {engine.name} &middot; {engine.description}
                </div>
              </div>
              <Button
                variant="danger"
                onClick={() => onUninstall(engine.name)}
                disabled={installingEngine !== null}
              >
                {t('settingsPage.customEngines.uninstall')}
              </Button>
            </div>
          ))}
        </div>
      )}

      <div className="custom-engine-mode-toggle mb-4">
        <Button variant={mode === 'upload' ? 'primary' : 'secondary'} onClick={() => setMode('upload')}>
          {t('settingsPage.customEngines.uploadBinary')}
        </Button>
        <Button variant={mode === 'url' ? 'primary' : 'secondary'} onClick={() => setMode('url')}>
          {t('settingsPage.customEngines.fromUrl')}
        </Button>
      </div>

      <FormRow label={t('settingsPage.customEngines.engineIdLabel')} help={t('settingsPage.customEngines.engineIdHelp')}>
        <Input value={id} placeholder={t('settingsPage.customEngines.engineIdPlaceholder')} onChange={(e) => setId(e.target.value)} />
      </FormRow>
      <FormRow label={t('settingsPage.customEngines.displayNameLabel')} help={t('settingsPage.customEngines.displayNameHelp')}>
        <Input value={displayName} placeholder={t('settingsPage.customEngines.displayNamePlaceholder')} onChange={(e) => setDisplayName(e.target.value)} />
      </FormRow>

      {mode === 'upload' ? (
        <FormRow label={t('settingsPage.customEngines.engineFileLabel')} help={t('settingsPage.customEngines.engineFileHelp')}>
          <input
            key={fileInputKey}
            type="file"
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
          />
        </FormRow>
      ) : (
        <FormRow label={t('settingsPage.customEngines.downloadUrlLabel')} help={t('settingsPage.customEngines.downloadUrlHelp')}>
          <Input
            value={url}
            placeholder={t('settingsPage.customEngines.downloadUrlPlaceholder')}
            onChange={(e) => setUrl(e.target.value)}
          />
        </FormRow>
      )}

      {error && <div className="error mt-2">{error}</div>}

      <div className="mt-4">
        <Button variant="success" onClick={handleSubmit} disabled={!canSubmit}>
          {busy ? t('settingsPage.customEngines.working') : mode === 'upload' ? t('settingsPage.customEngines.uploadEngine') : t('settingsPage.customEngines.installFromUrl')}
        </Button>
      </div>
    </Card>
  );
}

function EnginesList({
  engines,
  installingEngine,
  installStatus,
  engineError,
  onToggle,
  onRepair,
  onStop,
  onResume,
  onDiscard,
  onCancel,
  onConfigureProfiles,
  onResetProfiles,
  onDismissFailure,
}: {
  engines: EngineDefinition[];
  installingEngine: string | null;
  installStatus: EngineInstallStatus | null;
  engineError: { engine: string; message: string } | null;
  onToggle: (name: string, install: boolean, ref?: string) => void;
  onRepair: (name: string) => void;
  onStop: () => void;
  onResume: (name: string) => void;
  onDiscard: (name: string, displayName: string) => void;
  onCancel: () => void;
  onConfigureProfiles: (engine: EngineDefinition) => void;
  onResetProfiles: (engineName: string, displayName: string) => void;
  onDismissFailure: (engineName: string) => void;
}) {
  const { t } = useTranslation();
  // Which group each engine belongs to is decided server-side, from its rating
  // and the ELO floors these headings publish. It used to be decided here, from
  // two hardcoded engine-name arrays with everything unnamed falling through to
  // Specialty -- which is how Reckless, the strongest engine in the catalog, came
  // to be listed among the novelty engines, and how any engine added later would
  // have been misfiled too.
  const tiers = {
    top: { title: t('settingsPage.enginesUi.tierTop'), engines: [] as EngineDefinition[] },
    strong: { title: t('settingsPage.enginesUi.tierStrong'), engines: [] as EngineDefinition[] },
    specialty: { title: t('settingsPage.enginesUi.tierSpecialty'), engines: [] as EngineDefinition[] },
  } satisfies Record<EngineTier, { title: string; engines: EngineDefinition[] }>;

  engines.forEach((engine) => {
    // Custom engines render in their own panel (CustomEnginesPanel), not in the
    // catalog tiers.
    if (engine.is_custom) {
      return;
    }
    tiers[engine.tier].engines.push(engine);
  });

  return (
    <div className="engines-list">
      {Object.values(tiers).map((tier) => {
        if (tier.engines.length === 0) return null;
        return (
          <Card key={tier.title} className="mb-6">
            <CardHeader title={tier.title} />
            <div className="engines-grid">
              {tier.engines.map((engine) => (
                <EngineCard
                  key={engine.name}
                  engine={engine}
                  isInstalling={installingEngine === engine.name}
                  installInProgress={installingEngine !== null}
                  status={installStatus?.engine === engine.name ? installStatus : null}
                  error={engineError?.engine === engine.name ? engineError.message : null}
                  onToggle={onToggle}
                  onRepair={onRepair}
                  onStop={onStop}
                  onResume={onResume}
                  onDiscard={onDiscard}
                  onCancel={onCancel}
                  // Only one engine may build at a time (the backend answers 409),
                  // so a paused engine's Resume is offered but inert while another
                  // install runs, rather than being a control that cannot work.
                  anyInstallActive={installStatus?.active === true}
                  onConfigureProfiles={onConfigureProfiles}
                  onResetProfiles={onResetProfiles}
                  onDismissFailure={onDismissFailure}
                />
              ))}
            </div>
          </Card>
        );
      })}
    </div>
  );
}

// Localized explanation per failure reason. Each sentence names the repair, so
// the notice is actionable rather than merely alarming. An unrecognised token
// (a backend newer than this build) falls back to the generic launch failure
// rather than rendering a raw key.
const FAILURE_REASON_KEYS: Record<string, string> = {
  binary_missing: 'settingsPage.enginesUi.reasonBinaryMissing',
  not_executable: 'settingsPage.enginesUi.reasonNotExecutable',
  incompatible_binary: 'settingsPage.enginesUi.reasonIncompatibleBinary',
  crashed_at_startup: 'settingsPage.enginesUi.reasonCrashedAtStartup',
  handshake_timeout: 'settingsPage.enginesUi.reasonHandshakeTimeout',
  launch_failed: 'settingsPage.enginesUi.reasonLaunchFailed',
  build_failed: 'settingsPage.enginesUi.reasonBuildFailed',
};

/**
 * The dismissible "last error" notice under an engine's description.
 *
 * Sits on the card rather than only in the log because the failure it reports
 * is most often discovered by someone who cannot read the board's journal. The
 * summary stays one sentence; the exact tokens a maintainer needs are one click
 * away and screenshottable. Dismissal acknowledges this occurrence only -- the
 * engine's usability is reported separately by the badge, and every occurrence
 * remains in the system event log.
 */
function EngineFailureNotice({
  engine,
  failure,
  onDismiss,
}: {
  engine: EngineDefinition;
  failure: EngineFailure;
  onDismiss: (engineName: string) => void;
}) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(false);

  const title = failure.phase === 'install'
    ? t('settingsPage.enginesUi.failureInstallTitle', { name: engine.display_name })
    : t('settingsPage.enginesUi.failureInitializeTitle', { name: engine.display_name });
  const reasonKey = FAILURE_REASON_KEYS[failure.reason_code]
    ?? 'settingsPage.enginesUi.reasonLaunchFailed';
  // Only an engine whose binary is on disk can be uninstalled, and only its card
  // shows the Uninstall button the suggestion names. An install that never
  // produced a binary offers Install instead, so the same sentence there would
  // point at a control the user cannot find.
  //
  // Deliberately a suggestion, not a diagnosis. A reason code says what the
  // operating system reported, never why it happened -- a board whose C
  // toolchain links the wrong startup objects crashes engines identically to a
  // genuinely damaged build, and reinstalling does not help there. Promising an
  // outcome would send that user through repeated reinstalls.
  const remedy = failure.phase === 'initialize'
    ? t('settingsPage.enginesUi.failureRemedy')
    : null;

  return (
    <div className="engine-failure-notice" role="alert">
      <div className="engine-failure-notice-summary">
        <span className="engine-failure-notice-text">
          <strong>{title}</strong> {t(reasonKey)}
          {remedy && <> {remedy}</>}
        </span>
        <span className="engine-failure-notice-actions">
          <Button
            variant="secondary"
            size="sm"
            onClick={() => setExpanded((prev) => !prev)}
            aria-expanded={expanded}
          >
            {t(expanded ? 'settingsPage.hideDetails' : 'settingsPage.showDetails')}
          </Button>
          <Button variant="secondary" size="sm" onClick={() => onDismiss(engine.name)}>
            {t('settingsPage.enginesUi.dismiss')}
          </Button>
        </span>
      </div>
      {expanded && (
        <dl className="engine-failure-details">
          <dt>{t('settingsPage.enginesUi.failureEngine')}</dt>
          <dd>{engine.name}</dd>
          <dt>{t('settingsPage.enginesUi.failureReasonCode')}</dt>
          <dd>{failure.reason_code}</dd>
          {failure.detail && (
            <>
              <dt>{t('settingsPage.enginesUi.failureTechnicalDetail')}</dt>
              <dd>{failure.detail}</dd>
            </>
          )}
          {failure.failed_at !== null && (
            <>
              <dt>{t('settingsPage.enginesUi.failureRecordedAt')}</dt>
              <dd>{formatDateTime(new Date(failure.failed_at * 1000).toISOString())}</dd>
            </>
          )}
        </dl>
      )}
    </div>
  );
}

function EngineCard({
  engine,
  isInstalling,
  installInProgress,
  status,
  error,
  onToggle,
  onRepair,
  onStop,
  onResume,
  onDiscard,
  onCancel,
  anyInstallActive,
  onConfigureProfiles,
  onResetProfiles,
  onDismissFailure,
}: {
  engine: EngineDefinition;
  isInstalling: boolean;
  // True while any engine on the page is installing. The backend installs one
  // engine at a time (returns 409 otherwise), so every action button is
  // disabled for the duration -- not just the one being installed.
  installInProgress: boolean;
  // Structured install status when this card's engine is the one being
  // installed or pending resume; null otherwise.
  status: EngineInstallStatus | null;
  // Action error message for this engine, rendered below its button; null when
  // there is no error for this card.
  error: string | null;
  onToggle: (name: string, install: boolean, ref?: string) => void;
  onRepair: (name: string) => void;
  onStop: () => void;
  onResume: (name: string) => void;
  onDiscard: (name: string, displayName: string) => void;
  onCancel: () => void;
  // True while any engine on the page is building. Gates this card's Resume,
  // which the backend would answer with 409 during another install.
  anyInstallActive: boolean;
  onConfigureProfiles: (engine: EngineDefinition) => void;
  onResetProfiles: (engineName: string, displayName: string) => void;
  onDismissFailure: (engineName: string) => void;
}) {
  const { t } = useTranslation();
  // Whether the engine comes from an apt package, which is what makes it
  // permanently present and un-installable from here. Read from the payload
  // rather than matched on the name: the flag is authoritative, and the name
  // check silently mishandled any other system-packaged engine.
  const isSystem = engine.is_system_package;
  const infoHref = externalLinkHref(engine.info_url);
  const sourceHref = externalLinkHref(engine.source_url);
  const isActiveInstall = status?.active === true;
  // A paused install with a preserved build tree. Read from the engine's own
  // record rather than the install-status poll: that poll describes one install,
  // and several engines can be paused simultaneously.
  //
  // An engine that is building is not paused, whatever the engine record still
  // says. The two sources refresh independently -- status is polled every few
  // seconds, the list only on an action or a completed install -- so a client
  // that has not refetched since the install resumed holds a stale resume point.
  // Preferring the live status resolves that without depending on the order the
  // two fetches happen to land in.
  const pausedInstall = isActiveInstall ? null : engine.resume_point;
  const isInterrupted = status?.interrupted === true && pausedInstall === null;

  // An unacknowledged failure to bring the engine up after a successful install.
  // Withholds the profile editor, which cannot load for such an engine -- the
  // reported symptom was a user repeatedly opening it and being told the engine
  // was not installed while its card said it was. "Reset profiles" stays: it is
  // the documented repair for a stuck config and now answers with the real
  // reason when it cannot help.
  const unresolvedInitFailure =
    engine.last_failure && engine.last_failure.phase === 'initialize'
      ? engine.last_failure
      : null;
  const notice = engine.last_failure && !engine.last_failure.dismissed
    ? engine.last_failure
    : null;

  // Release (git ref) picker state. Only source-built engines expose it. Tags are
  // fetched lazily -- on first interaction with the select -- so the engine list
  // does not fire a GitHub request per card on page load. Until then the select
  // shows just the recommended ref. `selectedRef` starts at the recommended ref
  // (the canonical pin/default), so a plain Install keeps the prior behavior.
  // Unsupported engines cannot be installed here, so the release picker (which
  // only feeds an install) is omitted along with the Install button below.
  const showRefPicker = !isSystem && engine.source_installable && !engine.installed && engine.supported;
  const [refs, setRefs] = useState<EngineRef[] | null>(null);
  const [refsLoading, setRefsLoading] = useState(false);
  const [selectedRef, setSelectedRef] = useState<string>(engine.recommended_ref ?? '');

  const loadRefs = useCallback(async () => {
    if (refs !== null || refsLoading) return; // fetch once per card
    setRefsLoading(true);
    try {
      const data: EngineRefsResponse = await apiFetch(`/api/engines/${engine.name}/refs`).then((r) => r.json());
      setRefs(data.refs);
    } catch (e) {
      console.error(`Failed to load refs for ${engine.name}:`, e);
      setRefs([]); // empty list: the picker falls back to the recommended option
    } finally {
      setRefsLoading(false);
    }
  }, [engine.name, refs, refsLoading]);

  // During an install the engine is not yet installed; during an uninstall it
  // still is. This distinguishes the two in-flight labels for this card.
  const isUninstalling = isInstalling && engine.installed;
  const buttonLabel = isUninstalling
    ? t('settingsPage.enginesUi.uninstalling', { name: engine.display_name })
    : isInstalling
      ? t('settingsPage.enginesUi.installing', { name: engine.display_name })
      : engine.installed
        ? t('settingsPage.enginesUi.uninstall')
        : t('settingsPage.enginesUi.install');

  // The default-branch sentinel is shown by a human label, not the raw "default".
  const refDisplayLabel = (value: string | null): string =>
    !value ? '' : value === 'default' ? t('settingsPage.enginesUi.defaultBranch') : value;

  // Picker options. Before the lazy fetch resolves, show just the recommended ref
  // so the control is populated and a plain Install still works; once loaded, list
  // every selectable ref with markers for known-working / pinned / installed.
  const refOptions = (refs && refs.length > 0)
    ? refs.map((r) => ({
        value: r.ref,
        label:
          r.label +
          (r.is_pin ? t('settingsPage.enginesUi.refKnownGoodPinned') : r.known_working ? t('settingsPage.enginesUi.refKnownGood') : '') +
          (r.installed ? t('settingsPage.enginesUi.refInstalled') : ''),
      }))
    : engine.recommended_ref
      ? [{ value: engine.recommended_ref, label: t('settingsPage.enginesUi.refRecommended', { label: refDisplayLabel(engine.recommended_ref) }) }]
      : [];

  return (
    <div className="engine-card">
      <div className="engine-card-header">
        <div className="engine-card-title">
          <strong>{engine.display_name}</strong>
          {isSystem ? (
            <Badge variant="success">{t('settingsPage.enginesUi.badgeSystemPackage')}</Badge>
          ) : engine.needs_repair ? (
            // Installed but missing required files (e.g. Maia's nets): the binary
            // is present but it cannot play until repaired, so it is neither a
            // plain "Installed" nor "Not Installed" state.
            <Badge variant="warning">{t('settingsPage.enginesUi.badgeNeedsRepair')}</Badge>
          ) : engine.installed && !engine.profiles_ready ? (
            // The binary exists but produced no strength ladder, so nothing
            // behind the badge works: no Elo rungs, no profile editor, no game.
            // Ordered before `installed` because `installed` is true here and
            // would otherwise claim the engine is healthy -- the contradiction
            // this state exists to remove.
            <Badge variant="warning">{t('settingsPage.enginesUi.badgeProfilesUnavailable')}</Badge>
          ) : engine.installed ? (
            <Badge variant="success">{t('settingsPage.enginesUi.badgeInstalled')}</Badge>
          ) : !engine.supported ? (
            // An engine the device cannot build/run shows its own terminal state
            // instead of "Not Installed", since it cannot be installed here.
            <Badge variant="danger">{t('settingsPage.enginesUi.badgeNotSupported')}</Badge>
          ) : (
            <Badge variant="default">{t('settingsPage.enginesUi.badgeNotInstalled')}</Badge>
          )}
        </div>
      </div>
      <p className="engine-summary">{engine.summary}</p>
      <p className="engine-description">
        {engine.description}
        {/* The URL arrives as payload data, so it is scheme-checked before becoming
            an href; a null result (or an engine with no page) shows no link. */}
        {infoHref && (
          <>
            {' '}
            <a href={infoHref} target="_blank" rel="noopener noreferrer">
              {t('settingsPage.moreInfo', { name: engine.display_name })}
            </a>
          </>
        )}
      </p>
      {engine.license_id && (
        <p className="engine-license">
          {t('settingsPage.enginesUi.license', { license: engine.license_id })}
          {/* Payload data like info_url, so scheme-checked the same way. */}
          {sourceHref && (
            <>
              {' '}
              <a href={sourceHref} target="_blank" rel="noopener noreferrer">
                {t('settingsPage.enginesUi.buildSource')}
              </a>
            </>
          )}
        </p>
      )}
      {notice && (
        <EngineFailureNotice engine={engine} failure={notice} onDismiss={onDismissFailure} />
      )}
      {/* Only for an install that is actually ahead of the user and takes time: a
          system package and an already-installed engine have nothing to wait for,
          and a bundled engine reports 0 minutes (its install writes a shim).

          The estimate is the source-build time and is quoted unqualified:
          whether a prebuilt applies is known only once the install looks at the
          newest engine release (it may not carry this engine for this arch, and
          an ARMv6 board never uses one). Noting a prebuilt here would present
          the estimate as an avoidable worst case on boards that build anyway. */}
      {!isSystem && !engine.installed && engine.estimated_install_minutes > 0 && (
        <p className="engine-install-time">
          {t('settingsPage.enginesUi.estimatedInstall', { minutes: engine.estimated_install_minutes })}
        </p>
      )}
      {/* Show which release is installed so the device's actual version is known
          (and which release the picker should default to re-selecting). */}
      {!isSystem && engine.installed && engine.source_installable && engine.installed_ref && (
        <p className="engine-installed-ref">
          {t('settingsPage.enginesUi.installedRelease')} <strong>{refDisplayLabel(engine.installed_ref)}</strong>
        </p>
      )}
      {/* Render the actions row for any engine that has install/uninstall
          controls (non-system) OR that exposes the profile editor. A system
          package (Stockfish) has no install controls but is still editable, so
          it reaches this block solely for the "Configure profiles" button. */}
      {(!isSystem || (engine.has_profiles && engine.installed)) && (
        <div className="engine-card-actions">
          {/* Install / uninstall / stop / resume controls apply only to
              source-built and prebuilt engines. A system package has none. */}
          {!isSystem && isActiveInstall && (
            <Button variant="secondary" size="sm" onClick={onStop}>
              {t('settingsPage.enginesUi.stopInstall')}
            </Button>
          )}
          {!isSystem && (pausedInstall !== null ? (
            <>
              {/* Resume, not Install: starting fresh would discard the preserved
                  tree, which is what the explicit Discard is for. */}
              <Button
                variant="primary"
                size="sm"
                disabled={anyInstallActive}
                onClick={() => onResume(engine.name)}
              >
                {t('settingsPage.enginesUi.resumeInstallAt', { percent: pausedInstall.percent })}
              </Button>
              <Button
                variant="secondary"
                size="sm"
                disabled={anyInstallActive}
                onClick={() => onDiscard(engine.name, engine.display_name)}
              >
                {t('settingsPage.enginesUi.discardInstall')}
              </Button>
            </>
          ) : isInterrupted ? (
            <>
              <Button variant="secondary" size="sm" onClick={onCancel}>
                {t('settingsPage.enginesUi.cancel')}
              </Button>
            </>
          ) : (
            <>
              {/* Release picker, to the left of Install, for source-built engines
                  only. Lets a newer (or older) tag be tried; the recommended pin
                  is the default and is marked "known good". */}
              {showRefPicker && (
                <Select
                  className="engine-ref-select"
                  aria-label={t('settingsPage.enginesUi.releaseAria', { name: engine.display_name })}
                  disabled={installInProgress || !engine.supported || refsLoading}
                  options={refOptions}
                  value={selectedRef}
                  onMouseDown={loadRefs}
                  onFocus={loadRefs}
                  onChange={(e) => setSelectedRef(e.target.value)}
                />
              )}
              {/* Hide the action entirely for an engine the device can't
                  build/run and that is not already installed: there is nothing
                  to install and nothing to uninstall. An unsupported engine that
                  is still installed (installed before a support change) keeps its
                  Uninstall button so it can be removed. */}
              {(engine.installed || engine.supported) && (
                <Button
                  variant={engine.installed ? 'danger' : 'primary'}
                  size="sm"
                  disabled={installInProgress}
                  // Forward the chosen ref only when installing a source engine; a
                  // ref-less call (or uninstall) keeps the canonical behavior.
                  onClick={() => onToggle(
                    engine.name,
                    !engine.installed,
                    showRefPicker ? (selectedRef || undefined) : undefined,
                  )}
                >
                  {buttonLabel}
                </Button>
              )}
            </>
          ))}
          {/* Net fetch entry point. The same in-place weights-only download backs
              two cases the backend distinguishes: a BROKEN install (needs_repair:
              no usable net) shows an alarming primary "Repair"; a USABLE install
              still missing some expected nets (a straggler a flaky download
              skipped) shows a quiet secondary "Download N missing weight(s)"
              top-up. Both call onRepair; the backend fetches only what is
              missing. Shown only when can_repair. */}
          {engine.can_repair && !isInterrupted && (
            <Button
              variant={engine.needs_repair ? 'primary' : 'secondary'}
              size="sm"
              disabled={installInProgress}
              onClick={() => onRepair(engine.name)}
            >
              {engine.needs_repair
                ? t('settingsPage.enginesUi.repair')
                : t('settingsPage.enginesUi.downloadMissing', { count: engine.missing_net_count })}
            </Button>
          )}
          {/* Profile editor entry point: shown for any installed engine that
              exposes an editable UCI schema, including the Stockfish system
              package. The backend marks such engines has_profiles=true. */}
          {engine.has_profiles && engine.installed && !isInterrupted && (
            <>
              {!unresolvedInitFailure && (
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={installInProgress}
                  onClick={() => onConfigureProfiles(engine)}
                >
                  {t('settingsPage.enginesUi.configureProfiles')}
                </Button>
              )}
              <Button
                variant="secondary"
                size="sm"
                disabled={installInProgress}
                onClick={() => onResetProfiles(engine.name, engine.display_name)}
              >
                {t('settingsPage.enginesUi.resetProfiles')}
              </Button>
            </>
          )}
          {!isSystem && isInstalling && !isUninstalling && !isActiveInstall && (
            <span className="engine-install-note">
              <span className="spinner spinner--sm" />
              {t('settingsPage.enginesUi.mayTakeMinutes')}
            </span>
          )}
        </div>
      )}
      {!isSystem && isActiveInstall && status && (
        <div className="engine-install-progress">
          <ProgressBar
            percent={status.percent}
            label={status.message || t('settingsPage.enginesUi.installingProgress', { name: engine.display_name })}
          />
          {/* Projected from work already observed, so it is rounded to whole
              minutes: showing seconds would imply a precision an extrapolation
              does not have and would read as a jittering countdown. */}
          {status.eta_seconds !== null && (
            <span className="engine-install-note">
              {status.eta_seconds < 60
                ? t('settingsPage.enginesUi.timeRemainingUnderMinute')
                : t('settingsPage.enginesUi.timeRemaining', {
                    count: Math.round(status.eta_seconds / 60),
                  })}
            </span>
          )}
        </div>
      )}
      {!isSystem && !engine.installed && !engine.supported && engine.unsupported_reason && (
        <p className="engine-card-error" role="note">
          {engine.unsupported_reason}
        </p>
      )}
      {engine.needs_repair && !isActiveInstall && (
        <p className="engine-install-note" role="note">
          {t('settingsPage.enginesUi.needsRepairNote')}
        </p>
      )}
      {!engine.needs_repair && engine.can_repair && engine.missing_net_count > 0 && !isActiveInstall && (
        <p className="engine-install-note" role="note">
          {t('settingsPage.enginesUi.missingWeightsNote', { count: engine.missing_net_count })}
        </p>
      )}
      {!isSystem && isInterrupted && (
        <p className="engine-install-note engine-install-note--interrupted">
          {t('settingsPage.enginesUi.interruptedNote')}
        </p>
      )}
      {/* Says what resuming will and will not do. The preserved tree is the
          reason Resume is worth pressing rather than Install, and the reason
          Discard exists at all, so the card states how much work is held. */}
      {!isSystem && pausedInstall !== null && (
        <p className="engine-install-note engine-install-note--interrupted">
          {pausedInstall.reason === 'interrupted'
            ? t('settingsPage.enginesUi.pausedByRestartNote', { percent: pausedInstall.percent })
            : t('settingsPage.enginesUi.pausedNote', { percent: pausedInstall.percent })}
        </p>
      )}
      {error && (
        <p className="engine-card-error" role="alert">{error}</p>
      )}
    </div>
  );
}


// ============================================================================
// Update Manager Component
// ============================================================================

interface UpdateStatus {
  channel: string;
  auto_update: boolean;
  current_version: string;
  available_version: string | null;
  has_pending_update: boolean;
  last_check: string | null;
  is_checking: boolean;
  is_downloading: boolean;
  is_installing: boolean;
}

// How recent the persisted last_check must be for the on-open check to be
// skipped. Opening the Updates screen normally runs a fresh upstream release
// check; this window rate-limits that so rapidly re-opening or navigating back
// to the page within a few minutes reuses the previous result instead of hitting
// the release API again. Chosen well below the days-scale release cadence, so a
// reused result inside the window cannot mask a materially newer release, while
// covering the burst of re-opens that motivated the limit.
const UPDATE_CHECK_FRESHNESS_MS = 5 * 60 * 1000;

function UpdateManager({ catalog }: { catalog: MenuCatalog }) {
  const { t } = useTranslation();
  const [error, setError] = useState<string | null>(null);
  // Informational (non-error) message, e.g. an async install that was started.
  // Kept separate from `error` so it is not rendered as a failure.
  const [notice, setNotice] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [installing, setInstalling] = useState(false);
  // True once a fresh update check has completed in this page session (the
  // on-open check, or the manual "Check for Updates" button). The up-to-date
  // confirmation is gated on this rather than on the persisted last_check so it
  // can only claim "latest version" based on a check made now -- never a stale
  // historical one that predates a newer release.
  const [sessionChecked, setSessionChecked] = useState(false);
  const { requireLogin, requireLoginToLoad } = useLoginRetry();
  // Set when an install is launched from this session so the status poll can
  // flip the notice to "complete" once the install finishes. The install runs
  // asynchronously and restarts the web service; the poll auto-reconnects.
  const awaitingInstallRef = useRef(false);
  const [fetchedStatus, setStatus] = useState<UpdateStatus | null>(null);
  // The stream is the ongoing source. The on-open fetch still writes
  // fetchedStatus so a page opened before the first sample is not blank.
  const liveUpdates = useLiveStatus()?.updates as unknown as UpdateStatus | null;
  const status = liveUpdates ?? fetchedStatus;

  const fetchStatus = useCallback(async (): Promise<UpdateStatus | null> => {
    try {
      const response = await fetch(buildApiUrl('/api/updates/status'));
      if (response.ok) {
        const data = await response.json();
        setStatus(data);
        // Do not clear `error` here. The 10s poll and the post-check status
        // refresh used to wipe "Check failed", so a GitHub/DNS failure flashed
        // then vanished -- or, with the on-open check, never appeared at all
        // -- while the page either claimed "latest version" or sat quiet.
        // Check/download/install already call setError(null) when the user
        // starts a new attempt.
        return data;
      }
    } catch (e) {
      console.error('Failed to fetch update status:', e);
    }
    return null;
  }, []);

  useEffect(() => {
    // On open, make the up-to-date confirmation reflect a recent check without
    // hitting the upstream release API on every visit. Read the current status
    // first: if it carries a check newer than UPDATE_CHECK_FRESHNESS_MS, trust it
    // (mark the session checked, no network check); otherwise run a fresh check.
    // Gating the confirmation on sessionChecked is what prevents a stale or
    // missing last_check from claiming "latest version" until a check has
    // actually completed. The check requires auth; a 401 opens the login dialog,
    // which runs the check again after it, and the confirmation stays hidden
    // until then. Any other failure (the board cannot reach GitHub) must not be
    // silent: claiming "latest version" after a failed fetch is how a USB-gadget
    // Client board with no internet looked current. The recurring poll only
    // refreshes status (never re-checks).
    const runOpenCheck = async (): Promise<void> => {
      setChecking(true);
      try {
        const response = await apiFetch('/api/updates/check', { method: 'POST' });
        if (response.ok) {
          setSessionChecked(true);
        } else if (!requireLoginToLoad(response, runOpenCheck)) {
          setError(t('settingsPage.updates.checkFailed'));
        }
      } catch {
        setError(t('settingsPage.updates.networkError'));
      } finally {
        await fetchStatus();
        setChecking(false);
      }
    };
    void (async () => {
      const current = await fetchStatus();
      const lastCheckMs = current?.last_check ? Date.parse(current.last_check) : NaN;
      const isFresh =
        !Number.isNaN(lastCheckMs) && Date.now() - lastCheckMs < UPDATE_CHECK_FRESHNESS_MS;
      if (isFresh) {
        setSessionChecked(true);
        return;
      }
      await runOpenCheck();
    })();
  }, [fetchStatus, requireLoginToLoad, t]);

  // Detect completion of an install started from this session. The install
  // succeeded once it is no longer running (is_installing false) and the
  // pending marker has been cleared (has_pending_update false) -- the install
  // script clears pending only on success, so this distinguishes success from
  // a still-pending failure.
  useEffect(() => {
    if (!status) return;
    if (awaitingInstallRef.current && !status.is_installing && !status.has_pending_update) {
      awaitingInstallRef.current = false;
      setNotice(t('settingsPage.updates.complete', { version: status.current_version || t('settingsPage.updates.latestVersion') }));
    }
  }, [status, t]);

  const checkForUpdates = async () => {
    setChecking(true);
    setError(null);
    try {
      const response = await apiFetch('/api/updates/check', { method: 'POST' });
      if (requireLogin(response, checkForUpdates)) return;
      if (!response.ok) {
        setError(t('settingsPage.updates.checkFailed'));
      } else {
        setSessionChecked(true);
      }
      await fetchStatus();
    } catch {
      setError(t('settingsPage.updates.networkError'));
    } finally {
      setChecking(false);
    }
  };

  const downloadUpdate = async () => {
    setDownloading(true);
    setError(null);
    try {
      const response = await apiFetch('/api/updates/download', { method: 'POST' });
      if (requireLogin(response, downloadUpdate)) return;
      if (!response.ok) {
        const data = await response.json();
        setError(data.error || t('settingsPage.updates.downloadFailed'));
      }
      await fetchStatus();
    } catch {
      setError(t('settingsPage.updates.networkError'));
    } finally {
      setDownloading(false);
    }
  };

  const installUpdate = async () => {
    if (!confirm(t('settingsPage.updates.confirmInstall'))) return;
    
    setInstalling(true);
    setError(null);
    setNotice(null);
    try {
      const response = await apiFetch('/api/updates/install', { method: 'POST' });
      if (requireLogin(response, installUpdate)) return;
      if (!response.ok) {
        const data = await response.json();
        setError(data.error || t('settingsPage.updates.installFailed'));
      } else {
        // The install runs asynchronously; the board and web interface
        // restart when it finishes, so this page may briefly disconnect. The
        // "Update in progress…" card (driven by status.is_installing) already
        // conveys this, so no toast is shown here to avoid a redundant, nearly
        // identical message. The status poll flips awaitingInstallRef to a
        // completion notice once the install finishes (see effect above).
        awaitingInstallRef.current = true;
      }
    } catch {
      setError(t('settingsPage.updates.networkError'));
    } finally {
      setInstalling(false);
    }
  };

  const setChannel = async (channel: string) => {
    try {
      const response = await apiFetch('/api/updates/channel', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ channel }),
      });
      if (requireLogin(response, () => setChannel(channel))) return;
      await fetchStatus();
    } catch {
      setError(t('settingsPage.updates.channelFailed'));
    }
  };

  const setAutoUpdate = async (enabled: boolean) => {
    try {
      const response = await apiFetch('/api/updates/auto', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled }),
      });
      if (requireLogin(response, () => setAutoUpdate(enabled))) return;
      await fetchStatus();
    } catch {
      setError(t('settingsPage.updates.autoFailed'));
    }
  };

  if (!status) {
    return <p className="text-muted">{t('settingsPage.updates.loadingStatus')}</p>;
  }

  const isLoading = checking || downloading || installing || status.is_checking || status.is_downloading || status.is_installing;

  // "Up to date" is derived from the live status rather than a transient toast so
  // it stays accurate across the 10s poll and self-corrects if an update later
  // appears. It is only claimed once a check has completed *in this session*
  // (sessionChecked) -- the on-open check or the manual button -- so it reflects
  // a check made now, never a stale persisted last_check that could predate a
  // newer release. Suppressed while any update work is in flight so it does not
  // flash between the check and its result.
  const isUpToDate =
    sessionChecked &&
    !status.available_version &&
    !status.has_pending_update &&
    !isLoading;

  // Channel + auto-download are shared catalog settings (updates.channel /
  // updates.auto), the same nodes the board renders in its Updates menu. Render
  // them through the engine over an `update` store adapter so their label, help,
  // options, and control type come from the one catalog definition; the adapter
  // maps reads to the live status and writes to the dedicated /api/updates
  // endpoints. Only these two are catalog-driven; the version readout, install
  // progress, and the check/download/install actions stay bespoke here because
  // they are web-only affordances (the board runs those as its own action rows).
  const updateCtx = new WebMenuContext((name) => catalog.optionSets[name] ?? []);
  updateCtx.registerStore(
    'update',
    (key) => {
      if (key === 'channel') return status.channel;
      if (key === 'auto_update') return status.auto_update;
      return undefined;
    },
    (key, value) => {
      if (key === 'channel') void setChannel(String(value));
      else if (key === 'auto_update') void setAutoUpdate(Boolean(value));
    },
  );
  const channelNode = fieldById(catalog, 'updates.channel');
  const autoNode = fieldById(catalog, 'updates.auto');

  return (
    <>
      <div className="update-manager">
        {/* Current Version */}
        <div className="update-version-info mb-4">
          <div className="update-version">
            <strong>{t('settingsPage.updates.currentVersion')}</strong>{' '}
            <code>{status.current_version || t('settingsPage.updates.unknown')}</code>
          </div>
          {formatDateTime(status.last_check) && (
            <div className="update-last-check text-muted">
              {t('settingsPage.updates.lastChecked', { time: formatDateTime(status.last_check) })}
            </div>
          )}
        </div>

        {/* An install is already running (possibly started before this page
            loaded, or from the board). Show progress and suppress the Install /
            Download actions below so a second press cannot collide with the
            in-flight install. is_installing comes from the transient install
            unit, so it is correct after a refresh and across processes. */}
        {status.is_installing && (
          <Card variant="primary" className="mb-4">
            <strong>{t('settingsPage.updates.inProgressTitle')}</strong>
            <p className="text-muted mt-2">
              {t('settingsPage.updates.inProgressBody')}
            </p>
          </Card>
        )}

        {/* Update Status */}
        {status.has_pending_update && !status.is_installing && (
          <Card variant="primary" className="mb-4">
            <strong>{t('settingsPage.updates.readyTitle', {
              version: status.available_version || t('settingsPage.updates.unknown'),
            })}</strong>
            <p className="text-muted mt-2">
              {t('settingsPage.updates.readyBody')}
            </p>
            <Button
              variant="success"
              onClick={installUpdate}
              disabled={isLoading}
              className="mt-2"
            >
              {installing ? t('settingsPage.updates.installing') : t('settingsPage.updates.installNow')}
            </Button>
          </Card>
        )}

        {status.available_version && !status.has_pending_update && !status.is_installing && (
          <Card variant="muted" className="mb-4">
            <strong>{t('settingsPage.updates.availableTitle', { version: status.available_version })}</strong>
            <Button
              variant="primary"
              onClick={downloadUpdate}
              disabled={isLoading}
              className="mt-2 ml-4"
            >
              {downloading ? t('settingsPage.updates.downloading') : t('settingsPage.updates.downloadUpdate')}
            </Button>
          </Card>
        )}

        {isUpToDate && !notice && (
          <Card variant="success" className="mb-4">
            {t('settingsPage.updates.upToDate')}
          </Card>
        )}

        {notice && (
          <Card variant="primary" className="mb-4">
            {notice}
          </Card>
        )}

        {error && (
          <Card variant="danger" className="mb-4">
            <strong>{t('settingsPage.updates.errorLabel')}</strong> {error}
          </Card>
        )}

        {/* Channel Selection + Auto Download: rendered from the shared catalog
            nodes (updates.channel / updates.auto), disabled while an update
            operation is in flight. */}
        {channelNode && renderCatalogRow(channelNode, updateCtx, { disabled: isLoading })}
        {autoNode && renderCatalogRow(autoNode, updateCtx, { disabled: isLoading })}

        {/* Check Button */}
        <div className="mt-4">
          <Button
            variant="secondary"
            onClick={checkForUpdates}
            disabled={isLoading}
          >
            {checking ? t('settingsPage.updates.checking') : t('settingsPage.updates.check')}
          </Button>
        </div>

        <OsUpgradePanel />
      </div>
    </>
  );
}


// ============================================================================
// System Actions (Reset / Power / Original Centaur)
// ============================================================================
// These mirror the board's System Reset, Power (Shutdown/Reboot) and the main
// menu's Original Centaur action. Each POSTs to /api/system/* which forwards the
// command to the board over IPC, so the board runs the exact same code path as
// the on-board menu. Shutdown, reboot and Original Centaur make the web UI
// unavailable, so each is gated behind an explicit confirmation.

function PasswordChange() {
  const { t } = useTranslation();
  const isHttps = window.location.protocol === 'https:';
  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const { requireLogin } = useLoginRetry();

  const handleSubmit = async () => {
    setError(null);
    setSuccess(null);

    const problem = passwordChangeProblem(currentPassword, newPassword, confirmPassword);
    if (problem) {
      setError(t(`settingsPage.password.${problem}`));
      return;
    }

    setBusy(true);
    try {
      const response = await apiFetch('/api/system/change-password', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          current_password: currentPassword,
          new_password: newPassword,
        }),
      });

      if (requireLogin(response, handleSubmit)) return;

      const data = await response.json().catch(() => ({}));

      if (response.ok && data.success) {
        setSuccess(t('settingsPage.password.success'));
        setCurrentPassword('');
        setNewPassword('');
        setConfirmPassword('');
      } else if (response.status === 403) {
        setError(t('settingsPage.password.httpsRequired'));
      } else {
        setError(data.error || t('settingsPage.password.changeFailed'));
      }
    } catch {
      setError(t('settingsPage.password.networkError'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <Card className="mb-6">
        <CardHeader title={t('settingsPage.password.title')} />
        {!isHttps ? (
          <Card variant="muted">
            <p className="text-muted">
              <Trans
                i18nKey="settingsPage.password.insecureBody"
                values={{ host: window.location.hostname }}
                components={[
                  <a key="https" href={`https://${window.location.hostname}`} />,
                  <a key="install" href={`http://${window.location.hostname}/`} />,
                ]}
              />
            </p>
          </Card>
        ) : (
          <>
            <p className="text-muted mb-4">
              {t('settingsPage.password.secureIntro')}
            </p>
            {success && <Card variant="primary" className="mb-4">{success}</Card>}
            {error && <Card variant="danger" className="mb-4">{error}</Card>}
            <div className="form-group" style={{ marginBottom: '0.75rem' }}>
              <label>{t('settingsPage.password.current')}</label>
              <input
                type="password"
                value={currentPassword}
                onChange={(e) => { setCurrentPassword(e.target.value); setError(null); }}
                placeholder={t('settingsPage.password.currentPlaceholder')}
                autoComplete="current-password"
              />
            </div>
            <div className="form-group" style={{ marginBottom: '0.75rem' }}>
              <label>{t('settingsPage.password.new')}</label>
              <input
                type="password"
                value={newPassword}
                onChange={(e) => { setNewPassword(e.target.value); setError(null); }}
                placeholder={t('settingsPage.password.newPlaceholder')}
                autoComplete="new-password"
              />
            </div>
            <div className="form-group" style={{ marginBottom: '1rem' }}>
              <label>{t('settingsPage.password.confirm')}</label>
              <input
                type="password"
                value={confirmPassword}
                onChange={(e) => { setConfirmPassword(e.target.value); setError(null); }}
                placeholder={t('settingsPage.password.confirmPlaceholder')}
                autoComplete="new-password"
              />
            </div>
            <Button
              variant="primary"
              disabled={busy || !currentPassword || !newPassword || !confirmPassword}
              onClick={handleSubmit}
            >
              {busy ? t('settingsPage.password.changing') : t('settingsPage.password.change')}
            </Button>
          </>
        )}
      </Card>
    </>
  );
}


// Debug card: a serial-capture switch plus a one-click debug-log download, used
// for remote support (notably v1 boards whose LED startup circles never stop
// because discovery never completes). Self-contained - it reads/writes the
// [system] debug_serial flag through its own endpoints rather than the page's
// Save & Apply flow, so toggling it never collides with unsaved settings.
// One row from GET /api/system/event-log (services.event_log JSON record).
// `duration_ms` is present only for events that measured a duration.
interface EventLogEntry {
  ts: string;
  level: string;
  category: string;
  message: string;
  duration_ms?: number;
}

// i18n keys for the event categories the backend emits. Resolved with `t` at
// render time; falls back to the raw token for any future category not yet
// listed here.
const EVENT_CATEGORY_LABEL_KEYS: Record<string, string> = {
  display: 'settingsPage.eventLog.categoryDisplay',
  engine_install: 'settingsPage.eventLog.categoryEngineInstall',
  engine_init: 'settingsPage.eventLog.categoryEngineInit',
  engine_uninstall: 'settingsPage.eventLog.categoryEngineUninstall',
  bluez_selfheal: 'settingsPage.eventLog.categoryBluetooth',
  update: 'settingsPage.eventLog.categoryUpdate',
  system: 'settingsPage.eventLog.categorySystem',
  centaur_import: 'settingsPage.eventLog.categoryCentaurImport',
  centaur: 'settingsPage.eventLog.categoryCentaur',
};

// Map a severity to a Badge variant. Unknown levels render as a neutral badge.
function eventLevelVariant(level: string): 'default' | 'danger' | 'primary' {
  if (level === 'error') return 'danger';
  if (level === 'warning') return 'primary';
  return 'default';
}

function eventLogNeedsEpaperRecapture(message: string): boolean {
  return (
    message.includes('settings/epaper.info')
    || message.includes('Invalid epaper definition file')
  );
}

// Compact elapsed-time label (e.g. "152s" -> "2m 32s"); null hides the column.
function formatEventDuration(ms?: number): string | null {
  if (ms === undefined || ms === null) return null;
  const totalSeconds = Math.round(ms / 1000);
  if (totalSeconds < 60) return `${totalSeconds}s`;
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${minutes}m ${seconds}s`;
}

// Render the stored UTC instant in the viewer's local time via the shared
// formatter (which assumes UTC for a zoneless string). Fall back to the raw
// string if it does not parse, so a malformed ts is still visible.
function formatEventTimestamp(ts: string): string {
  return formatDateTime(ts) || ts;
}

function useSharedLogViewerLabels(
  title: string,
  intro: string,
  none: string,
  loadFailed: string,
): LogViewerShellLabels {
  const { t } = useTranslation();
  return {
    title,
    intro,
    none,
    loadFailed,
    errorLabel: t('settingsPage.eventLog.errorLabel'),
    refresh: t('settingsPage.eventLog.refresh'),
    refreshing: t('settingsPage.eventLog.refreshing'),
    networkError: t('settingsPage.eventLog.networkError'),
  };
}

// System -> Event Log viewer. Shows the persistent record of important events
// (engine installs and how long they took, BlueZ self-heal, updates, reboots)
// from /api/system/event-log. Auth chrome lives in LogViewerShell.
function LogViewer() {
  const { t } = useTranslation();
  const labels = useSharedLogViewerLabels(
    t('settingsPage.eventLog.title'),
    t('settingsPage.eventLog.intro'),
    t('settingsPage.eventLog.none'),
    t('settingsPage.eventLog.loadFailed'),
  );

  const fetchLog = useCallback(
    async ({ requireLogin, retryLoad }: LogViewerFetchContext): Promise<LogFetchResult<EventLogEntry[]>> => {
      const response = await apiFetch('/api/system/event-log?limit=200');
      if (requireLogin(response, retryLoad)) return { kind: 'pending' };
      if (!response.ok) return { kind: 'error', message: labels.loadFailed };
      const data = await response.json().catch(() => ({ events: [] }));
      const events = Array.isArray(data.events) ? data.events as EventLogEntry[] : [];
      return events.length === 0 ? { kind: 'empty' } : { kind: 'ok', data: events };
    },
    [labels.loadFailed],
  );

  return (
    <LogViewerShell labels={labels} fetchLog={fetchLog} isEmpty={(events) => events.length === 0}>
      {(events) => (
        <div className="event-log-list">
          {events.map((event) => {
            const duration = formatEventDuration(event.duration_ms);
            // Key from the record's content (never the array index): the log is
            // append-only and replaced wholesale on refresh, so a content key
            // is stable across reorders. Rows hold no state, so the only cost of
            // a (astronomically rare) same-second duplicate is a dev warning.
            const key = `${event.ts}|${event.level}|${event.category}|${event.duration_ms ?? ''}|${event.message}`;
            return (
              <div key={key} className="event-log-row">
                <span className="event-log-time">{formatEventTimestamp(event.ts)}</span>
                <Badge variant={eventLevelVariant(event.level)}>
                  {EVENT_CATEGORY_LABEL_KEYS[event.category] ? t(EVENT_CATEGORY_LABEL_KEYS[event.category]) : event.category}
                </Badge>
                <span className="event-log-message">
                  {event.message}
                  {eventLogNeedsEpaperRecapture(event.message) && (
                    <>
                      {' '}
                      <Link to="/settings/centaur">
                        {t('settingsPage.systemActions.epaperRecaptureEventLogCta')}
                      </Link>
                    </>
                  )}
                </span>
                {duration && <span className="event-log-duration">{duration}</span>}
              </div>
            );
          })}
        </div>
      )}
    </LogViewerShell>
  );
}

type CentaurLogPayload = { text: string; truncated: boolean };

// Original Centaur -> Troubleshooting: selectable dump of centaur.log so a user
// stuck on the handoff Loading splash can copy or screenshot the crash text
// without SSH. Shares LogViewerShell with the System Event Log.
function CentaurLaunchLogViewer() {
  const { t } = useTranslation();
  const labels = useSharedLogViewerLabels(
    t('settingsPage.systemActions.centaurLogTitle'),
    t('settingsPage.systemActions.centaurLogIntro'),
    t('settingsPage.systemActions.centaurLogNone'),
    t('settingsPage.systemActions.centaurLogLoadFailed'),
  );

  const fetchLog = useCallback(
    async ({ requireLogin, retryLoad }: LogViewerFetchContext): Promise<LogFetchResult<CentaurLogPayload>> => {
      const response = await apiFetch('/api/system/centaur-log');
      if (requireLogin(response, retryLoad)) return { kind: 'pending' };
      if (response.status === 404) return { kind: 'empty' };
      if (!response.ok) return { kind: 'error', message: labels.loadFailed };
      const data = await response.json().catch(() => null);
      if (!data || typeof data.text !== 'string') {
        return { kind: 'error', message: labels.loadFailed };
      }
      return {
        kind: 'ok',
        data: { text: data.text, truncated: Boolean(data.truncated) },
      };
    },
    [labels.loadFailed],
  );

  return (
    <LogViewerShell labels={labels} fetchLog={fetchLog}>
      {(payload) => (
        <>
          {payload.truncated && (
            <p className="text-muted mb-2">{t('settingsPage.systemActions.centaurLogTruncated')}</p>
          )}
          <pre className="centaur-launch-log" tabIndex={0}>{payload.text}</pre>
        </>
      )}
    </LogViewerShell>
  );
}


function DebugCard() {
  const { t } = useTranslation();
  const [enabled, setEnabled] = useState(false);
  const [busy, setBusy] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const { requireLogin } = useLoginRetry();

  useEffect(() => {
    fetch(buildApiUrl('/api/system/debug-serial'))
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => {
        if (data && typeof data.enabled === 'boolean') setEnabled(data.enabled);
      })
      .catch(() => {
        // Best-effort initial read; the switch defaults to off if unavailable.
      });
  }, []);

  // The flag is read only at board startup, so a toggle has no effect until the
  // next reboot. This reboots via the same endpoint the Power card uses; a 401
  // reuses the card's login-retry plumbing so the reboot resumes after login.
  const reboot = async () => {
    const response = await apiFetch('/api/system/reboot', { method: 'POST' });
    if (requireLogin(response, reboot)) return;
    const data = await response.json().catch(() => ({}));
    if (response.ok && data.success) {
      setNotice(t('settingsPage.debug.rebooting'));
    } else {
      setError(data.error || t('settingsPage.debug.rebootFailed'));
    }
  };

  const setSerialDebug = async (next: boolean) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const response = await apiFetch('/api/system/debug-serial', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: next }),
      });
      if (requireLogin(response, () => setSerialDebug(next))) return;
      if (!response.ok) {
        setError(t('settingsPage.debug.updateFailed'));
        return;
      }
      setEnabled(next);
      // The change only takes effect on the next boot, so offer to reboot now.
      const rebootPrompt = next
        ? t('settingsPage.debug.rebootPromptEnable')
        : t('settingsPage.debug.rebootPromptDisable');
      if (confirm(rebootPrompt)) {
        await reboot();
      } else {
        setNotice(
          next
            ? t('settingsPage.debug.noticeEnable')
            : t('settingsPage.debug.noticeDisable')
        );
      }
    } catch {
      setError(t('settingsPage.debug.networkError'));
    } finally {
      setBusy(false);
    }
  };

  const downloadLog = async () => {
    setDownloading(true);
    setError(null);
    setNotice(null);
    try {
      const response = await apiFetch('/api/system/debug-log');
      if (requireLogin(response, downloadLog)) return;
      if (response.status === 404) {
        setError(t('settingsPage.debug.noLog'));
        return;
      }
      if (!response.ok) {
        setError(t('settingsPage.debug.downloadFailed'));
        return;
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'debug.log';
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch {
      setError(t('settingsPage.debug.networkError'));
    } finally {
      setDownloading(false);
    }
  };

  return (
    <>
      <section className="mt-6">
        <h4 className="settings-group-title">{t('settingsPage.debug.title')}</h4>
        <p className="text-muted mb-4">
          {t('settingsPage.debug.intro')}
        </p>
        {notice && <Card variant="primary" className="mb-4">{notice}</Card>}
        {error && (
          <Card variant="danger" className="mb-4">
            <strong>{t('settingsPage.eventLog.errorLabel')}</strong> {error}
          </Card>
        )}
        <Toggle
          label={t('settingsPage.debug.toggleLabel')}
          help={t('settingsPage.debug.toggleHelp')}
          checked={enabled}
          onChange={(v) => setSerialDebug(v)}
          disabled={busy}
        />
        <div className="mt-4">
          <Button variant="secondary" onClick={downloadLog} disabled={downloading}>
            {downloading ? t('settingsPage.debug.preparing') : t('settingsPage.debug.downloadLog')}
          </Button>
        </div>
      </section>
    </>
  );
}

interface CollapsibleCardProps {
  title: string;
  defaultExpanded?: boolean;
  children: ReactNode;
}

/**
 * Copy-pasteable shell command shown in the Original Centaur troubleshooting
 * card. `pre` supplies the block chrome; inner `code` is unstyled so the two
 * do not stack backgrounds from the global `code`/`pre` rules.
 */
function ShellCommand({ command }: { command: string }) {
  return (
    <pre className="centaur-troubleshoot-cmd">
      <code>{command}</code>
    </pre>
  );
}

/**
 * Card whose body collapses behind a header toggle, collapsed by default. Keeps
 * long or secondary sections (Game Database, Diagnostics, Original Centaur
 * display-driver scan and troubleshooting) out of the way until opened. Mirrors
 * the SystemInfoCard toggle: a small secondary button carrying aria-expanded,
 * with the shared Show/Hide details labels.
 */
function CollapsibleCard({ title, defaultExpanded = false, children }: CollapsibleCardProps) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(defaultExpanded);
  return (
    <Card className="mb-6">
      <CardHeader
        title={title}
        action={
          <Button
            variant="secondary"
            size="sm"
            onClick={() => setExpanded((prev) => !prev)}
            aria-expanded={expanded}
          >
            {t(expanded ? 'settingsPage.hideDetails' : 'settingsPage.showDetails')}
          </Button>
        }
      />
      {expanded && children}
    </Card>
  );
}

/**
 * Diagnostics card: groups the Event Log and Debug sections under one titled
 * card. Both are troubleshooting tools (a high-level event history and the
 * low-level serial capture), so they read as one "Diagnostics" group rather
 * than two sibling cards. Each child renders its own LoginDialog (a fixed
 * overlay) and a `settings-group-title` subheading in place of a card header.
 * Collapsed by default (a secondary section opened only when troubleshooting).
 */
function DiagnosticsCard() {
  const { t } = useTranslation();
  return (
    <CollapsibleCard title={t('settingsPage.diagnostics.title')}>
      <LogViewer />
      <DebugCard />
    </CollapsibleCard>
  );
}


// Facts extracted from the imported original Centaur binary/tree (not from
// Universal Chess's epdconfig). Pin numbers are null when that build stores
// only names; the UI must not fill in UC's BCM map.
interface CentaurDisplayPins {
  rst: number | null;
  dc: number | null;
  busy: number | null;
  cs: number | null;
}

interface CentaurDisplayDiagnostics {
  installed: boolean;
  scanned: boolean;
  panel_driver: string | null;
  driver_modules: string[];
  controller_family: string | null;
  spi_devices: string[];
  spi_path_template: string | null;
  spi_library: string | null;
  gpio_numbering: string | null;
  gpio_backend: string | null;
  pin_identifiers: string[];
  pins: CentaurDisplayPins;
  observed_gpio_pins: number[];
  observed_spi_devices: string[];
}

const CENTAUR_PIN_ROLES = {
  rst: 'RST',
  dc: 'DC',
  busy: 'BUSY',
  cs: 'CS',
} satisfies Record<keyof CentaurDisplayPins, string>;

const CENTAUR_PIN_NAME_PATTERNS = {
  rst: /^(EPAPER_RESET|RST_PIN)$/,
  dc: /^(EPAPER_DC|DC_PIN)$/,
  busy: /^(EPAPER_BUSY|BUSY_PIN)$/,
  cs: /^(EPAPER_CS|CS_PIN)$/,
} satisfies Record<keyof CentaurDisplayPins, RegExp>;

function formatCentaurPinNumbers(
  pins: CentaurDisplayPins,
  numbering: string | null,
  identifiers: string[],
): string | null {
  const prefix = numbering === 'BCM' ? 'BCM ' : '';
  const parts = (Object.keys(CENTAUR_PIN_ROLES) as Array<keyof CentaurDisplayPins>)
    .filter((role) => typeof pins[role] === 'number')
    .map((role) => {
      const numbered = `${CENTAUR_PIN_ROLES[role]} ${prefix}${pins[role]}`;
      const name = identifiers.find((id) => CENTAUR_PIN_NAME_PATTERNS[role].test(id));
      return name ? `${numbered} (${name})` : numbered;
    });
  return parts.length > 0 ? parts.join(', ') : null;
}

function formatObservedRuntimePins(
  observed: number[],
  pins: CentaurDisplayPins,
  identifiers: string[],
): string {
  const roleByNumber = new Map<number, keyof CentaurDisplayPins>();
  (Object.keys(CENTAUR_PIN_ROLES) as Array<keyof CentaurDisplayPins>).forEach((role) => {
    const number = pins[role];
    if (typeof number === 'number') roleByNumber.set(number, role);
  });

  const usedNames = new Set<string>();
  let anyLabeled = false;
  const parts = observed.map((bcm) => {
    const role = roleByNumber.get(bcm);
    if (!role) return `BCM ${bcm}`;
    anyLabeled = true;
    const name = identifiers.find((id) => CENTAUR_PIN_NAME_PATTERNS[role].test(id));
    if (name) usedNames.add(name);
    const numbered = `${CENTAUR_PIN_ROLES[role]} BCM ${bcm}`;
    return name ? `${numbered} (${name})` : numbered;
  });

  const unpairedNames = identifiers.filter((id) => !usedNames.has(id));
  const joined = anyLabeled ? parts.join(', ') : `BCM ${observed.join(', ')}`;
  if (unpairedNames.length === 0) return joined;
  return `${joined} (${unpairedNames.join(', ')})`;
}

function formatCentaurSpi(diag: CentaurDisplayDiagnostics, notFound: string, templateLabel: (t: string) => string): string {
  if ((diag.observed_spi_devices ?? []).length > 0) return diag.observed_spi_devices.join(', ');
  if (diag.spi_devices.length > 0) return diag.spi_devices.join(', ');
  if (diag.spi_path_template) return templateLabel(diag.spi_path_template);
  if (diag.spi_library) return diag.spi_library;
  return notFound;
}

/**
 * Original Centaur tab card: SPI, GPIO, and panel class taken from the
 * imported original app (whatever version was uploaded). Collapsed until
 * Show details; the scan fetch runs on expand so opening the tab does not
 * walk the uploaded binary. Reloads when `reloadToken` changes while the
 * body is open so a successful re-import refreshes the facts.
 * Pins used at runtime come from the last Translate Mode launch.
 */
function CentaurDisplayDriverCard({ reloadToken }: { reloadToken: number }) {
  const { t } = useTranslation();
  return (
    <CollapsibleCard title={t('settingsPage.systemActions.displayDiagTitle')}>
      <CentaurDisplayDriverDetails reloadToken={reloadToken} />
    </CollapsibleCard>
  );
}

function CentaurDisplayDriverDetails({ reloadToken }: { reloadToken: number }) {
  const { t } = useTranslation();
  const [diag, setDiag] = useState<CentaurDisplayDiagnostics | null>(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    let active = true;
    fetch(buildApiUrl('/api/system/centaur-display-diagnostics'))
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => {
        if (!active) return;
        if (!data || typeof data.installed !== 'boolean') {
          setDiag(null);
          setError(true);
          return;
        }
        setError(false);
        setDiag({
          ...(data as CentaurDisplayDiagnostics),
          observed_gpio_pins: Array.isArray(data.observed_gpio_pins)
            ? data.observed_gpio_pins.filter((n: unknown) => typeof n === 'number')
            : [],
          observed_spi_devices: Array.isArray(data.observed_spi_devices)
            ? data.observed_spi_devices.filter((s: unknown) => typeof s === 'string')
            : [],
        });
      })
      .catch(() => {
        if (active) {
          setDiag(null);
          setError(true);
        }
      });
    return () => {
      active = false;
    };
  }, [reloadToken]);

  const notFound = t('settingsPage.systemActions.displayDiagNotFound');
  const observedPins = diag?.observed_gpio_pins ?? [];
  const pinNumbers = diag
    ? formatCentaurPinNumbers(
        diag.pins ?? { rst: null, dc: null, busy: null, cs: null },
        diag.gpio_numbering,
        diag.pin_identifiers ?? [],
      )
    : null;

  const rows: { id: string; label: string; value: string }[] = [];
  if (diag?.scanned) {
    rows.push({
      id: 'driver',
      label: t('settingsPage.systemActions.displayDiagDriver'),
      value: diag.panel_driver || notFound,
    });
    rows.push({
      id: 'controller',
      label: t('settingsPage.systemActions.displayDiagController'),
      value: diag.controller_family || notFound,
    });
    if (diag.driver_modules.length > 0) {
      rows.push({
        id: 'modules',
        label: t('settingsPage.systemActions.displayDiagModules'),
        value: diag.driver_modules.join(', '),
      });
    }
    rows.push({
      id: 'spi',
      label: t('settingsPage.systemActions.displayDiagSpi'),
      value: formatCentaurSpi(
        diag,
        notFound,
        (template) => t('settingsPage.systemActions.displayDiagSpiTemplate', { template }),
      ),
    });
    rows.push({
      id: 'gpio-num',
      label: t('settingsPage.systemActions.displayDiagGpioNumbering'),
      value: diag.gpio_numbering || notFound,
    });
    rows.push({
      id: 'gpio-lib',
      label: t('settingsPage.systemActions.displayDiagGpioBackend'),
      value: diag.gpio_backend || notFound,
    });
    rows.push({
      id: 'observed-pins',
      label: t('settingsPage.systemActions.displayDiagObservedPins'),
      value: observedPins.length > 0
        ? formatObservedRuntimePins(
            observedPins,
            diag.pins ?? { rst: null, dc: null, busy: null, cs: null },
            diag.pin_identifiers ?? [],
          )
        : t('settingsPage.systemActions.displayDiagObservedPinsEmpty'),
    });
    rows.push({
      id: 'pins',
      label: t('settingsPage.systemActions.displayDiagPins'),
      value:
        pinNumbers
        || (diag.pin_identifiers.length > 0
          ? t('settingsPage.systemActions.displayDiagPinsNotNumeric')
          : notFound),
    });
    if (!pinNumbers && diag.pin_identifiers.length > 0) {
      rows.push({
        id: 'pin-names',
        label: t('settingsPage.systemActions.displayDiagPinNames'),
        value: diag.pin_identifiers.join(', '),
      });
    }
  }

  return (
    <>
      <p className="text-muted mb-4">{t('settingsPage.systemActions.displayDiagIntro')}</p>
      {error && <p className="text-muted">{t('settingsPage.systemActions.displayDiagUnavailable')}</p>}
      {!error && !diag && <p className="text-muted">{t('settingsPage.systemActions.displayDiagLoading')}</p>}
      {diag && !diag.scanned && (
        <p className="text-muted">{t('settingsPage.systemActions.displayDiagNotInstalled')}</p>
      )}
      {diag?.scanned && (
        <>
          <dl className="system-info-grid">
            {rows.map((row) => (
              <div key={row.id} style={{ display: 'contents' }}>
                <dt className="text-muted">{row.label}</dt>
                <dd>{row.value}</dd>
              </div>
            ))}
          </dl>
          {observedPins.length > 0 && (
            <p className="text-muted mt-2">{t('settingsPage.systemActions.displayDiagObservedPinsHint')}</p>
          )}
          <p className="text-muted mt-4">{t('settingsPage.systemActions.displayDiagDirectModeNote')}</p>
        </>
      )}
    </>
  );
}


// A waveform as reported by /api/system/display-tuning. The dropdown is
// driven entirely by the backend registry (waveform_profiles.py), filtered to
// the active controller, so adding a waveform there is enough -- no change here.
// `source`/`url` credit the waveform's origin and are shown in the card.
interface WaveformProfile {
  key: string;
  label: string;
  source: string;
  url: string;
  controller: string;
}

// Active controller as reported by the backend (waveform_profiles.CONTROLLER_*).
// 'uc8151d' is the primary V2 driver; 'ssd16xx' is the V1-family fallback.
type WaveformController = 'uc8151d' | 'ssd16xx';

// Per-controller card copy i18n keys, plus `unknown` for when no panel has
// reported. Exhaustive lookup (no default) so a newly added controller family
// forces an explicit entry rather than silently inheriting the wrong wording.
// Resolved with `t` at render time.
const DISPLAY_TUNING_COPY_KEYS = {
  uc8151d: {
    titleKey: 'settingsPage.displayTuning.titleUc8151d',
    descriptionKey: 'settingsPage.displayTuning.descriptionUc8151d',
  },
  ssd16xx: {
    titleKey: 'settingsPage.displayTuning.titleSsd16xx',
    descriptionKey: 'settingsPage.displayTuning.descriptionSsd16xx',
  },
  unknown: {
    titleKey: 'settingsPage.displayTuning.titleUnknown',
    descriptionKey: 'settingsPage.displayTuning.descriptionUnknown',
  },
  fixed: {
    titleKey: 'settingsPage.displayTuning.titleFixed',
    descriptionKey: 'settingsPage.displayTuning.descriptionFixed',
  },
  bwr: {
    titleKey: 'settingsPage.displayTuning.titleBwr',
    descriptionKey: 'settingsPage.displayTuning.descriptionBwr',
  },
  gray: {
    titleKey: 'settingsPage.displayTuning.titleGray',
    descriptionKey: 'settingsPage.displayTuning.descriptionGray',
  },
} satisfies Record<WaveformController | 'unknown' | 'fixed' | 'bwr' | 'gray', { titleKey: string; descriptionKey: string }>;

// Server PanelModel.panel_mode values.
const PANEL_MODES = ['auto', 'tunable', 'fixed', 'bwr', 'gray'] as const;
type PanelMode = (typeof PANEL_MODES)[number];

function isPanelMode(value: unknown): value is PanelMode {
  return typeof value === 'string' && (PANEL_MODES as readonly string[]).includes(value);
}

// Card copy per panel mode. null takes the live controller's copy: Automatic
// and a panel with a waveform dropdown are described by their waveform family.
const PANEL_MODE_COPY = {
  auto: null,
  tunable: null,
  fixed: 'fixed',
  bwr: 'bwr',
  gray: 'gray',
} satisfies Record<PanelMode, 'fixed' | 'bwr' | 'gray' | null>;

interface PanelChoice {
  key: string;
  label: string;
  source: string;
  url: string;
}

function DisplayTuningCard() {
  const { t } = useTranslation();
  const [activeController, setActiveController] = useState<WaveformController | null>(null);
  const [profiles, setProfiles] = useState<WaveformProfile[]>([]);
  const [selected, setSelected] = useState<string>('');
  const [threeColor, setThreeColor] = useState(false);
  const [threeColorSupported, setThreeColorSupported] = useState(false);
  const [batchUpdates, setBatchUpdates] = useState(true);
  const [partialOnly, setPartialOnly] = useState(false);
  const [partialOnlySupported, setPartialOnlySupported] = useState(false);
  const [panels, setPanels] = useState<PanelChoice[]>([]);
  const [selectedPanel, setSelectedPanel] = useState('');
  const [panelMode, setPanelMode] = useState<PanelMode>('auto');
  const [waveformApplicable, setWaveformApplicable] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const { requireLogin } = useLoginRetry();

  useEffect(() => {
    fetch(buildApiUrl('/api/system/display-tuning'))
      .then((r) => {
        if (!r.ok) {
          throw new Error('display-tuning GET failed');
        }
        return r.json();
      })
      .then((data) => {
        if (!data) return;
        if (data.active_controller === 'uc8151d' || data.active_controller === 'ssd16xx') {
          setActiveController(data.active_controller);
        } else {
          setActiveController(null);
        }
        if (Array.isArray(data.profiles)) setProfiles(data.profiles);
        if (typeof data.selected === 'string') setSelected(data.selected);
        if (typeof data.three_color === 'boolean') setThreeColor(data.three_color);
        if (typeof data.three_color_supported === 'boolean') setThreeColorSupported(data.three_color_supported);
        if (typeof data.batch_updates === 'boolean') setBatchUpdates(data.batch_updates);
        if (typeof data.partial_only === 'boolean') setPartialOnly(data.partial_only);
        if (typeof data.partial_only_supported === 'boolean') setPartialOnlySupported(data.partial_only_supported);
        if (Array.isArray(data.panels)) setPanels(data.panels);
        if (typeof data.selected_panel === 'string') setSelectedPanel(data.selected_panel);
        if (isPanelMode(data.panel_mode)) setPanelMode(data.panel_mode);
        if (typeof data.waveform_applicable === 'boolean') setWaveformApplicable(data.waveform_applicable);
      })
      .catch(() => {
        // The card stays on screen: a failed read must not hide the recovery
        // controls. Persist still works once the GET succeeds on a later visit.
        setError(t('settingsPage.displayTuning.networkError'));
      });
  }, [t]);

  // Persist the selection and apply it live: the board re-inits the panel and
  // forces a full refresh, so the change takes effect without a reboot. On 401
  // the login dialog opens and the same apply is retried after authentication.
  // Field-based so each control (profile / three-color / batching) sends
  // only its change, merged with the current state for the others.
  const apply = async (updates: { profile?: string; three_color?: boolean; batch_updates?: boolean; panel?: string; partial_only?: boolean }) => {
    const profile = updates.profile ?? selected;
    const tricolor = updates.three_color ?? threeColor;
    const batching = updates.batch_updates ?? batchUpdates;
    const partial = updates.partial_only ?? partialOnly;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const payload: Record<string, string | boolean> = {
        batch_updates: batching,
        partial_only: partial,
      };
      // A panel change pins that glass's waveform on the server. Sending the
      // previous waveform in the same request would overwrite the pin. A
      // panel without a waveform dropdown runs its pinned recipe, and the
      // server rejects any waveform for it. The red switch belongs to the
      // current glass: the server rejects turning it on for a panel without
      // red ink, so a panel change leaves it out.
      if (updates.panel === undefined) {
        if (waveformApplicable) payload.profile = profile;
        if (threeColorSupported) payload.three_color = tricolor;
      } else {
        payload.panel = updates.panel;
      }
      const response = await apiFetch('/api/system/display-tuning', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (requireLogin(response, () => apply(updates))) return;
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.success) {
        setError(data.error || t('settingsPage.displayTuning.updateFailed'));
        return;
      }
      setSelected(data.selected ?? profile);
      setThreeColor(typeof data.three_color === 'boolean' ? data.three_color : tricolor);
      setBatchUpdates(typeof data.batch_updates === 'boolean' ? data.batch_updates : batching);
      setPartialOnly(typeof data.partial_only === 'boolean' ? data.partial_only : partial);
      if (typeof data.partial_only_supported === 'boolean') setPartialOnlySupported(data.partial_only_supported);
      if (typeof data.selected_panel === 'string') setSelectedPanel(data.selected_panel);
      if (isPanelMode(data.panel_mode)) setPanelMode(data.panel_mode);
      if (typeof data.waveform_applicable === 'boolean') setWaveformApplicable(data.waveform_applicable);
      if (typeof data.three_color_supported === 'boolean') setThreeColorSupported(data.three_color_supported);
      const enabledRed = updates.three_color === true;
      setNotice(
        !data.applied_live
          ? t('settingsPage.displayTuning.savedOffline')
          : enabledRed
            ? t('settingsPage.displayTuning.threeColorOn')
            : t('settingsPage.displayTuning.applied'),
      );
    } catch {
      setError(t('settingsPage.displayTuning.networkError'));
    } finally {
      setBusy(false);
    }
  };

  // Always shown. A missing panel is the recovery path, not a reason to hide
  // the only control that can persist a waveform for the next boot. Copy
  // adapts when a live controller is known; otherwise the unknown keys explain
  // that the selection is saved for the next init.
  const copy = DISPLAY_TUNING_COPY_KEYS[PANEL_MODE_COPY[panelMode] ?? activeController ?? 'unknown'];
  const selectedProfile = profiles.find((p) => p.key === selected);
  const selectedPanelChoice = panels.find((p) => p.key === selectedPanel);

  return (
    <>
      <Card className="mb-6">
        <CardHeader title={t(copy.titleKey)} />
        <p className="text-muted mb-4">{t(copy.descriptionKey)}</p>
        {notice && <Card variant="primary" className="mb-4">{notice}</Card>}
        {error && (
          <Card variant="danger" className="mb-4">
            <strong>{t('settingsPage.eventLog.errorLabel')}</strong> {error}
          </Card>
        )}
        {panels.length > 0 && (
          <FormRow
            label={t('settingsPage.displayTuning.panelLabel')}
            help={t('settingsPage.displayTuning.panelHelp')}
          >
            <Select
              value={selectedPanel}
              onChange={(e) => apply({ panel: e.target.value })}
              disabled={busy}
              options={panels.map((p) => ({ value: p.key, label: p.label }))}
            />
          </FormRow>
        )}
        {selectedPanelChoice && selectedPanelChoice.url && (
          <p className="text-muted mb-4" style={{ fontSize: '0.85em' }}>
            {t('settingsPage.displayTuning.panelSource')}{' '}
            <a href={selectedPanelChoice.url} target="_blank" rel="noreferrer">
              {selectedPanelChoice.source}
            </a>
          </p>
        )}
        {waveformApplicable && (
        <FormRow
          label={t('settingsPage.displayTuning.waveformLabel')}
          help={t('settingsPage.displayTuning.waveformHelp')}
        >
          <Select
            value={selected}
            onChange={(e) => apply({ profile: e.target.value })}
            disabled={busy}
            options={profiles.map((p) => ({ value: p.key, label: p.label }))}
          />
        </FormRow>
        )}
        {waveformApplicable && selectedProfile && (
          <p className="text-muted mb-4" style={{ fontSize: '0.85em' }}>
            {t('settingsPage.displayTuning.waveformSource')} {selectedProfile.url ? (
              <a href={selectedProfile.url} target="_blank" rel="noreferrer">
                {selectedProfile.source}
              </a>
            ) : (
              selectedProfile.source
            )}
          </p>
        )}
        <Toggle
          label={t('settingsPage.displayTuning.batchLabel')}
          help={t('settingsPage.displayTuning.batchHelp')}
          checked={batchUpdates}
          onChange={(v) => apply({ batch_updates: v })}
          disabled={busy}
        />
        {partialOnlySupported && (
          <Toggle
            label={t('settingsPage.displayTuning.partialOnlyLabel')}
            help={t('settingsPage.displayTuning.partialOnlyHelp')}
            checked={partialOnly}
            onChange={(v) => apply({ partial_only: v })}
            disabled={busy}
          />
        )}
        {threeColorSupported && (
          <Toggle
            label={t('settingsPage.displayTuning.threeColorLabel')}
            help={t('settingsPage.displayTuning.threeColorHelp')}
            checked={threeColor}
            onChange={(v) => apply({ three_color: v })}
            disabled={busy}
          />
        )}
      </Card>
    </>
  );
}


/**
 * Shared plumbing for the authenticated system actions used by both the System
 * tab (Reset/Power) and the Original Centaur tab. ``runAction`` covers the
 * confirm -> POST -> outcome pattern; ``requireLogin`` is re-exposed for the
 * bespoke flows (direct mode, engine save, image upload) that POST differently
 * but share the same login-and-replay behaviour.
 */
function useAuthedSystemAction() {
  const { t } = useTranslation();
  const [busy, setBusy] = useState<string | null>(null);
  // Outcome of a card action, tagged with the scope that produced it so it
  // renders inline beside that control rather than in a detached page-top banner.
  const [actionOutcome, setActionOutcome] = useState<{ scope: string; ok: boolean; text: string } | null>(null);
  const { requireLogin, promptLogin } = useLoginRetry();
  const connectionStatus = useGameStore((state) => state.connectionStatus);
  const previousConnectionStatusRef = useRef(connectionStatus);

  // A successful Shutdown/Reboot tells the user the web UI is unavailable. The
  // SPA (especially an installed PWA) stays on this page through the outage, so
  // the banner would still read "unavailable" after the navbar status is already
  // Connected. Clear it on that transition -- not while still Connected, because
  // the POST returns success before the board actually drops.
  useEffect(() => {
    const previous = previousConnectionStatusRef.current;
    previousConnectionStatusRef.current = connectionStatus;
    if (
      previous !== 'connected' &&
      connectionStatus === 'connected' &&
      actionOutcome?.ok === true &&
      actionOutcome.scope === 'power'
    ) {
      setActionOutcome(null);
    }
  }, [connectionStatus, actionOutcome]);

  // Run a system action: confirm, POST, and surface the outcome. ``scope`` tags
  // where the outcome renders. The confirmation is answered before the POST, so
  // a login-retry replays only the POST and does not ask again.
  const runAction = useCallback(
    async (scope: string, key: string, endpoint: string, confirmText: string, successText: string) => {
      if (!confirm(confirmText)) return;
      setBusy(key);
      setActionOutcome(null);
      const submit = async (): Promise<void> => {
        try {
          const response = await apiFetch(`/api/system/${endpoint}`, { method: 'POST' });
          if (requireLogin(response, submit)) return;
          const data = await response.json().catch(() => ({}));
          if (response.ok && data.success) {
            setActionOutcome({ scope, ok: true, text: successText });
          } else {
            setActionOutcome({ scope, ok: false, text: data.error || t('settingsPage.systemActions.actionFailed') });
          }
        } catch {
          setActionOutcome({ scope, ok: false, text: t('settingsPage.systemActions.networkError') });
        } finally {
          setBusy(null);
        }
      };
      await submit();
    },
    [t, requireLogin]
  );

  // Inline outcome banner for a single action; renders only for its scope, so
  // each control reports its own result in place.
  const renderOutcome = useCallback(
    (scope: string) =>
      actionOutcome && actionOutcome.scope === scope ? (
        <Card variant={actionOutcome.ok ? 'primary' : 'danger'} className="mt-4">
          {actionOutcome.ok ? actionOutcome.text : <><strong>{t('settingsPage.eventLog.errorLabel')}</strong> {actionOutcome.text}</>}
        </Card>
      ) : null,
    [actionOutcome, t]
  );

  return { busy, setActionOutcome, runAction, requireLogin, promptLogin, renderOutcome };
}


// System Reset maintenance action on the System tab. The Original Centaur
// handover lives in its own tab (CentaurSettings); all share the authenticated
// action plumbing via useAuthedSystemAction. Power (Shutdown/Reboot) is a
// separate component (PowerActions) so it can sit at the very bottom of the tab,
// keeping the disruptive controls out of the way of routine settings.
function ResetActions() {
  const { t } = useTranslation();
  const { busy, runAction, renderOutcome } = useAuthedSystemAction();

  return (
    <>
      <Card className="mb-6">
        <CardHeader title={t('settingsPage.systemActions.resetTitle')} />
        <p className="text-muted mb-4">
          {t('settingsPage.systemActions.resetIntro')}
        </p>
        <Button
          variant="danger"
          disabled={busy !== null}
          onClick={() =>
            runAction(
              'reset',
              'reset',
              'reset',
              t('settingsPage.systemActions.resetConfirm'),
              t('settingsPage.systemActions.resetSuccess')
            )
          }
        >
          {busy === 'reset' ? t('settingsPage.systemActions.resetting') : t('settingsPage.systemActions.resetButton')}
        </Button>
        {renderOutcome('reset')}
      </Card>
    </>
  );
}

// Power (Shutdown/Reboot) controls. Rendered at the bottom of the System tab:
// these make the board and web UI unavailable, so they are kept below the
// routine settings and the collapsed setup/diagnostics sections. Uses its own
// useAuthedSystemAction instance so its login-retry and inline outcome are
// self-contained.
function PowerActions() {
  const { t } = useTranslation();
  const { busy, runAction, renderOutcome } = useAuthedSystemAction();

  return (
    <>
      <Card className="mb-6">
        <CardHeader title={t('settingsPage.systemActions.powerTitle')} />
        <p className="text-muted mb-4">
          {t('settingsPage.systemActions.powerIntro')}
        </p>
        <div className="flex gap-4">
          <Button
            variant="secondary"
            disabled={busy !== null}
            onClick={() =>
              runAction(
                'power',
                'shutdown',
                'shutdown',
                t('settingsPage.systemActions.shutdownConfirm'),
                t('settingsPage.systemActions.shutdownSuccess')
              )
            }
          >
            {busy === 'shutdown' ? t('settingsPage.systemActions.shuttingDown') : t('settingsPage.systemActions.shutdown')}
          </Button>
          <Button
            variant="secondary"
            disabled={busy !== null}
            onClick={() =>
              runAction(
                'power',
                'reboot',
                'reboot',
                t('settingsPage.systemActions.rebootConfirm'),
                t('settingsPage.systemActions.rebootSuccess')
              )
            }
          >
            {busy === 'reboot' ? t('settingsPage.systemActions.rebooting') : t('settingsPage.systemActions.reboot')}
          </Button>
        </div>
        {renderOutcome('power')}
      </Card>
    </>
  );
}


// Original Centaur tab: hand the board over to the DGT Centaur software. Always
// shown (discoverable) so the import flow is reachable even before Centaur is
// installed; the body switches between the installed controls and the importer.
function CentaurSettings() {
  const { t } = useTranslation();
  const { busy, runAction, requireLogin, promptLogin, setActionOutcome, renderOutcome } = useAuthedSystemAction();
  const [centaurAvailable, setCentaurAvailable] = useState(false);
  const [needsEpaperRecapture, setNeedsEpaperRecapture] = useState(false);
  const [centaurRunning, setCentaurRunning] = useState(false);
  const [directMode, setDirectMode] = useState(false);
  const [directBusy, setDirectBusy] = useState(false);

  // Import-from-SD state. The image is large (~200 MB), so the upload uses XHR
  // (for upload progress) rather than fetch. showImport reveals the importer for
  // a re-import when Centaur is already installed.
  const [importBusy, setImportBusy] = useState(false);
  const [importProgress, setImportProgress] = useState(0);
  // Import outcome shown inline next to the upload button so the success/error
  // is visible right where the action happened.
  const [importResult, setImportResult] = useState<{ ok: boolean; text: string } | null>(null);
  const [showImport, setShowImport] = useState(false);
  const importInputRef = useRef<HTMLInputElement>(null);
  // Post-upload install progress. Non-null once the upload finishes and the
  // background install begins; drives the progress bar's stage text/percent
  // (polled) until the import reaches a terminal result. Null during the upload
  // phase (the bar then shows upload bytes) and when idle.
  const [importStatus, setImportStatus] = useState<{ message: string; percent: number } | null>(null);
  const importPollTimerRef = useRef<number | null>(null);
  const importPollCancelRef = useRef(false);

  // Centaur engine-proxy config (translate mode): which UC engine Centaur drives
  // and its profile -- a generated "Profile-<hex>", or the reserved "Default",
  // chosen exactly like a player's profile. The profile resolves to UCI options
  // server-side; the proxy clamps Hash to the memory floor for every engine but
  // Original DGT Stockfish, which gets the Hash Centaur asks for. Every engine
  // gets the MultiPV Centaur sends for its level.
  const [engineList, setEngineList] = useState<{ value: string; label: string }[]>([]);
  const [centaurEngine, setCentaurEngine] = useState('stockfish');
  const [centaurLevel, setCentaurLevel] = useState('Default');
  const [engineLevels, setEngineLevels] = useState<{ value: string; label: string }[]>([]);
  const [engineBusy, setEngineBusy] = useState(false);
  // Bumped after a successful import so the display-driver card re-reads the
  // newly copied original app instead of keeping the previous scan.
  const [displayDiagNonce, setDisplayDiagNonce] = useState(0);

  useEffect(() => {
    fetch(buildApiUrl('/api/system/info'))
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => {
        if (data && typeof data.centaur_available === 'boolean') {
          setCentaurAvailable(data.centaur_available);
        }
        if (data && typeof data.centaur_needs_epaper_recapture === 'boolean') {
          setNeedsEpaperRecapture(data.centaur_needs_epaper_recapture);
          if (data.centaur_needs_epaper_recapture) setShowImport(true);
        }
      })
      .catch(() => {
        // Capability probe is best-effort; default to hiding the Centaur action.
      });
    fetch(buildApiUrl('/api/system/centaur-mode'))
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => {
        if (data && typeof data.direct_mode === 'boolean') setDirectMode(data.direct_mode);
      })
      .catch(() => {
        // Best-effort; the toggle defaults to off (translate mode) if unavailable.
      });
    fetch(buildApiUrl('/api/engines/all'))
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => {
        if (Array.isArray(data)) {
          setEngineList(
            data
              .filter((e) => e.installed)
              .map((e) => ({ value: e.name, label: e.display_name || e.name }))
          );
        }
      })
      .catch(() => {
        // Best-effort; the selector falls back to showing the stored engine name.
      });
    fetch(buildApiUrl('/api/system/centaur-engine'))
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => {
        if (!data) return;
        if (data.engine) setCentaurEngine(data.engine);
        if (data.level) setCentaurLevel(String(data.level));
      })
      .catch(() => {
        // Best-effort; fields default to engine defaults if unavailable.
      });
  }, []);

  // Load the selectable profiles for the chosen engine, mirroring the
  // player profile picker. Reruns when the engine changes so the dropdown always
  // reflects that engine's profiles; falls back to the currently-selected profile
  // as a single option if the list cannot be fetched.
  useEffect(() => {
    let active = true;
    fetch(buildApiUrl(`/api/engines/${encodeURIComponent(centaurEngine)}/levels`))
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => {
        if (active && Array.isArray(data)) setEngineLevels(data);
      })
      .catch(() => {
        // Best-effort; the Select falls back to the stored level below.
      });
    return () => {
      active = false;
    };
  }, [centaurEngine]);

  // Poll whether centaur is currently running so the Original Centaur card shows
  // a single state-aware control: "Switch to Original Centaur" when stopped and
  // "Return to Universal Chess" when running. The web service stays up while
  // centaur runs (only the board's main process is handed over), so this poll
  // keeps working and flips the button after a start or a return completes.
  useEffect(() => {
    let active = true;
    const poll = () => {
      fetch(buildApiUrl('/api/system/centaur-status'))
        .then((r) => (r.ok ? r.json() : null))
        .then((data) => {
          if (active && data && typeof data.running === 'boolean') setCentaurRunning(data.running);
        })
        .catch(() => {
          // Best-effort; keep the last known state on a transient failure (e.g.
          // the brief window while the board service restarts).
        });
    };
    poll();
    const id = setInterval(poll, 3000);
    return () => {
      active = false;
      clearInterval(id);
    };
  }, []);

  // Persist the Direct Mode toggle. On 401 reuse the card's login-retry plumbing
  // so the change resumes after a successful login.
  const updateDirectMode = async (next: boolean) => {
    setDirectBusy(true);
    setActionOutcome(null);
    try {
      const response = await apiFetch('/api/system/centaur-mode', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ direct_mode: next }),
      });
      if (requireLogin(response, () => updateDirectMode(next))) return;
      if (!response.ok) {
        setActionOutcome({ scope: 'centaur', ok: false, text: t('settingsPage.systemActions.directModeFailed') });
        return;
      }
      setDirectMode(next);
    } catch {
      setActionOutcome({ scope: 'centaur', ok: false, text: t('settingsPage.systemActions.networkError') });
    } finally {
      setDirectBusy(false);
    }
  };

  // Persist the Centaur engine and profile as soon as either dropdown changes
  // (no Save button -- the same contract as other value settings and Direct Mode
  // on this card). The dedicated endpoint still resolves the level to UCI
  // options; the proxy reads them at its next launch. Values are passed in so
  // the POST is not a stale closure from before setState. On 401, reuse the
  // shared login-retry. Success is silent; failures surface inline.
  const saveCentaurEngine = async (engine: string, level: string) => {
    setEngineBusy(true);
    setActionOutcome(null);
    try {
      const response = await apiFetch('/api/system/centaur-engine', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ engine, level }),
      });
      if (requireLogin(response, () => saveCentaurEngine(engine, level))) return;
      if (!response.ok) {
        setActionOutcome({ scope: 'engine', ok: false, text: t('settingsPage.systemActions.engineSaveFailed') });
        return;
      }
    } catch {
      setActionOutcome({ scope: 'engine', ok: false, text: t('settingsPage.systemActions.networkError') });
    } finally {
      setEngineBusy(false);
    }
  };

  // Changing the engine resets the profile to Default: an engine's profiles are
  // engine-specific, so carrying the old selection would bind a profile it does
  // not have. Same reset Players applies when its engine dropdown changes.
  const updateCentaurEngine = (nextEngine: string) => {
    setCentaurEngine(nextEngine);
    setCentaurLevel('Default');
    void saveCentaurEngine(nextEngine, 'Default');
  };

  const updateCentaurLevel = (nextLevel: string) => {
    setCentaurLevel(nextLevel);
    void saveCentaurEngine(centaurEngine, nextLevel);
  };

  // Download the SD image-generator script for the given platform. Served as an
  // attachment, so a synthetic anchor click triggers the download without
  // leaving the page. 'unix' is the macOS/Linux shell script; 'windows' is the
  // PowerShell script (both emit the same centaur-sd.img.gz).
  const downloadImportScript = (platform: 'unix' | 'windows') => {
    const a = document.createElement('a');
    a.href = buildApiUrl(`/api/system/centaur-import-script?platform=${platform}`);
    a.download = platform === 'windows' ? 'make-centaur-image.ps1' : 'make-centaur-image.sh';
    document.body.appendChild(a);
    a.click();
    a.remove();
  };

  // Poll the server-side import progress after the upload completes. The install
  // runs on a background thread (decompress/mount/copy plus, on a 64-bit host, an
  // armhf apt install), so the bar switches from upload bytes to the live stage
  // message the backend reports, advancing until the import reaches a terminal
  // result. A chained setTimeout (cancelled on unmount) keeps it lightweight.
  const pollImportStatus = useCallback(() => {
    importPollCancelRef.current = false;
    const tick = async () => {
      try {
        const s: CentaurImportStatus = await apiFetch('/api/system/centaur-import/status').then((r) => r.json());
        if (importPollCancelRef.current) return;
        if (s.active) {
          setImportStatus({ message: s.message || t('settingsPage.systemActions.importWorking'), percent: s.percent ?? 0 });
        } else if (s.result) {
          // Terminal: the import finished. Stop polling and surface the outcome.
          setImportStatus(null);
          setImportBusy(false);
          if (s.result.success) {
            setImportResult({ ok: true, text: t('settingsPage.systemActions.importedSuccess') });
            setCentaurAvailable(true);
            setShowImport(true);
            setDisplayDiagNonce((n) => n + 1);
            fetch(buildApiUrl('/api/system/info'))
              .then((r) => (r.ok ? r.json() : null))
              .then((data) => {
                if (data && typeof data.centaur_needs_epaper_recapture === 'boolean') {
                  setNeedsEpaperRecapture(data.centaur_needs_epaper_recapture);
                }
              })
              .catch(() => {
                // Best-effort; the recapture card stays until the next tab load.
              });
          } else {
            setImportResult({ ok: false, text: s.result.error || t('settingsPage.systemActions.importFailed') });
          }
          return;
        } else if (s.interrupted) {
          // The process/board restarted mid-import; there is no resume.
          setImportStatus(null);
          setImportBusy(false);
          setImportResult({ ok: false, text: t('settingsPage.systemActions.importInterrupted') });
          return;
        }
        // Not active yet and no result: the store was just started; keep waiting.
      } catch {
        // Best-effort: a failed poll retries; the import keeps running server-side.
      }
      if (!importPollCancelRef.current) {
        importPollTimerRef.current = window.setTimeout(tick, 1500);
      }
    };
    void tick();
  }, [t]);

  // Cancel any in-flight import poll when the page unmounts so the chained
  // timeout does not fire against a torn-down component.
  useEffect(() => () => {
    importPollCancelRef.current = true;
    if (importPollTimerRef.current !== null) window.clearTimeout(importPollTimerRef.current);
  }, []);

  // Upload a centaur-sd.img.gz image and install it. Uses XHR for upload
  // progress on the large image. On 401 (no/expired session) the login
  // dialog opens and the upload retries after login, mirroring runAction.
  // The session is checked first so a signed-out browser is not made to send
  // the whole image just to be refused; an unknown session is tried anyway.
  const uploadCentaurImage = async (file: File) => {
    const session = await fetchLoginSession();
    if (session && !session.authenticated) {
      promptLogin(async () => uploadCentaurImage(file));
      return;
    }
    setImportBusy(true);
    setImportProgress(0);
    setImportResult(null);
    setImportStatus(null);

    const xhr = new XMLHttpRequest();
    xhr.open('POST', buildApiUrl('/api/system/import-centaur'));
    if (isCrossOriginApi()) xhr.withCredentials = true;
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) setImportProgress(Math.round((e.loaded / e.total) * 100));
    };
    xhr.onload = () => {
      if (xhr.status === 401) {
        setImportBusy(false);
        promptLogin(async () => uploadCentaurImage(file));
        return;
      }
      let data: { success?: boolean; error?: string; status?: string } = {};
      try {
        data = JSON.parse(xhr.responseText);
      } catch {
        // Non-JSON body (e.g. proxy error page); fall through to a generic error.
      }
      if (xhr.status >= 200 && xhr.status < 300 && data.success) {
        // Upload finished; the server has started the import on a background
        // thread. Switch from the upload bar to polling the install progress,
        // keeping importBusy true so the controls stay disabled through install.
        setImportStatus({ message: t('settingsPage.systemActions.startingImport'), percent: 0 });
        pollImportStatus();
      } else if (xhr.status === 413) {
        // Reverse proxy rejected the body before it reached the app.
        setImportBusy(false);
        setImportResult({ ok: false, text: t('settingsPage.systemActions.imageTooLarge') });
      } else {
        setImportBusy(false);
        setImportResult({ ok: false, text: data.error || t('settingsPage.systemActions.importHttpFailed', { status: xhr.status }) });
      }
    };
    xhr.onerror = () => {
      setImportBusy(false);
      setImportStatus(null);
      setImportResult({ ok: false, text: t('settingsPage.systemActions.importNetworkError') });
    };

    const form = new FormData();
    form.append('image', file);
    xhr.send(form);
  };

  // The importer UI: download the generator script, then upload its output.
  // Reused for the initial install (Centaur absent) and re-import (Centaur
  // present). The upload is disabled while centaur is running, since a re-import
  // would replace files in use.
  const importPanel = (
    <div className="mt-2 space-y-3">
      <ol className="text-muted text-sm list-decimal ml-5 space-y-1">
        <li>
          <Trans i18nKey="settingsPage.systemActions.importStep1" components={[<code key="code" />]} />
        </li>
        <li>
          <Trans i18nKey="settingsPage.systemActions.importStep2" components={[<code key="code" />]} />
        </li>
      </ol>
      <div className="flex flex-wrap gap-3 items-center">
        <Button variant="secondary" disabled={importBusy} onClick={() => downloadImportScript('unix')}>
          {t('settingsPage.systemActions.downloadUnix')}
        </Button>
        <Button variant="secondary" disabled={importBusy} onClick={() => downloadImportScript('windows')}>
          {t('settingsPage.systemActions.downloadWindows')}
        </Button>
        <input
          ref={importInputRef}
          type="file"
          accept=".gz"
          className="hidden"
          onChange={(e) => {
            const f = e.target.files?.[0];
            e.target.value = '';
            if (f) void uploadCentaurImage(f);
          }}
        />
        <Button
          variant="primary"
          disabled={importBusy || centaurRunning}
          onClick={() => importInputRef.current?.click()}
        >
          {importBusy ? (importStatus ? t('settingsPage.systemActions.installing') : t('settingsPage.systemActions.uploading')) : t('settingsPage.systemActions.uploadSdImage')}
        </Button>
      </div>
      {importBusy && (
        importStatus
          ? <ProgressBar percent={importStatus.percent} label={importStatus.message} />
          : <ProgressBar percent={importProgress} label={t('settingsPage.systemActions.uploadingImage')} />
      )}
      {importResult && (
        <p
          className={`text-sm ${importResult.ok ? 'text-success' : 'text-danger'}`}
          role={importResult.ok ? undefined : 'alert'}
        >
          {importResult.ok ? null : <strong>{t('settingsPage.systemActions.importError')}</strong>}
          {importResult.text}
        </p>
      )}
    </div>
  );

  return (
    <section>
      <h2 className="page-title">{t('settingsPage.centaur.title')}</h2>
      <p className="text-muted mb-6">{t('settingsPage.centaur.description')}</p>

      <Card className="mb-6">
        {centaurAvailable ? (
          <>
            {needsEpaperRecapture && (
              // Incomplete SD import (missing epaper.info): notice, not a hard
              // failure -- Translate Mode often still runs. Keep Switch enabled.
              <Card variant="primary" className="mb-4" role="status">
                <h4 className="settings-group-title">{t('settingsPage.systemActions.epaperRecaptureTitle')}</h4>
                <p className="mb-0">{t('settingsPage.systemActions.epaperRecaptureBody')}</p>
              </Card>
            )}
            <p className="text-muted mb-4">
              {t('settingsPage.systemActions.centaurIntro')}{centaurRunning ? t('settingsPage.systemActions.centaurIntroRunning') : t('settingsPage.systemActions.centaurIntroStopped')}
            </p>
            <Toggle
              label={t('settingsPage.systemActions.directModeLabel')}
              help={t('settingsPage.systemActions.directModeHelp')}
              checked={directMode}
              onChange={(v) => updateDirectMode(v)}
              disabled={directBusy || busy !== null || centaurRunning}
            />
            {/* Engine + profile apply only in translate mode, where Centaur
                plays through the UC engine proxy; in direct mode Centaur uses its
                own engine, so these controls are hidden to avoid implying they
                take effect. */}
            {!directMode && (
              <div className="mt-6">
                <h4 className="settings-group-title">{t('settingsPage.systemActions.engineTitle')}</h4>
                <p className="text-muted mb-4">
                  {t('settingsPage.systemActions.engineIntro')}
                </p>
                <FormRow label={t('settingsPage.systemActions.engineLabel')}>
                  <Select
                    value={centaurEngine}
                    options={engineList.length ? engineList : [{ value: centaurEngine, label: centaurEngine }]}
                    onChange={(e) => updateCentaurEngine(e.target.value)}
                    disabled={engineBusy || centaurRunning}
                  />
                </FormRow>
                <FormRow
                  label={t('settingsPage.systemActions.profileLabel')}
                  help={
                    <>
                      {t('settingsPage.systemActions.profileHelp')}{' '}
                      <Link
                        to={engineProfilesPath(centaurEngine, {
                          profile: centaurLevel,
                          from: 'centaur',
                        })}
                      >
                        {t('settingsPage.players.editProfiles')}
                      </Link>
                    </>
                  }
                >
                  <Select
                    value={centaurLevel}
                    options={engineLevels.length ? engineLevels : [{ value: centaurLevel, label: centaurLevel }]}
                    onChange={(e) => updateCentaurLevel(e.target.value)}
                    disabled={engineBusy || centaurRunning}
                  />
                </FormRow>
                {renderOutcome('engine')}
              </div>
            )}
            <div className="mt-6">
              {centaurRunning ? (
                <Button
                  variant="primary"
                  disabled={busy !== null}
                  onClick={() =>
                    runAction(
                      'centaur',
                      'return',
                      'return-to-universal',
                      t('settingsPage.systemActions.returnConfirm'),
                      t('settingsPage.systemActions.returnSuccess')
                    )
                  }
                >
                  {busy === 'return' ? t('settingsPage.systemActions.returning') : t('settingsPage.systemActions.returnButton')}
                </Button>
              ) : (
                <Button
                  variant="danger"
                  disabled={busy !== null}
                  onClick={() =>
                    runAction(
                      'centaur',
                      'centaur',
                      'run-centaur',
                      t('settingsPage.systemActions.switchConfirm'),
                      // Only translate mode can offer the board-side exit: it runs
                      // the serial tap that watches for a held BACK. Direct mode
                      // gives the port to Centaur outright, so naming the gesture
                      // there would send the user to a button nothing listens to.
                      directMode
                        ? t('settingsPage.systemActions.switchSuccess')
                        : t('settingsPage.systemActions.switchSuccessHoldBack')
                    )
                  }
                >
                  {busy === 'centaur' ? t('settingsPage.systemActions.switching') : t('settingsPage.systemActions.switchButton')}
                </Button>
              )}
            </div>
            {renderOutcome('centaur')}
            <div className="mt-4">
              <button
                type="button"
                className="text-sm text-muted underline"
                disabled={importBusy || centaurRunning}
                onClick={() => setShowImport((s) => !s)}
              >
                {showImport ? t('settingsPage.systemActions.hideReimport') : t('settingsPage.systemActions.reimport')}
              </button>
              {showImport && importPanel}
            </div>
          </>
        ) : (
          <>
            <p className="text-muted mb-4">
              {t('settingsPage.systemActions.notInstalledIntro')}
            </p>
            {importPanel}
          </>
        )}
      </Card>

      <CentaurDisplayDriverCard reloadToken={displayDiagNonce} />

      {/* Collapsed by default: the import steps stay short, and this card is
          always on the tab (not gated on the importer) so a Windows user who
          already downloaded the script can still find the PowerShell remedies. */}
      <CollapsibleCard title={t('settingsPage.systemActions.troubleshootingTitle')}>
        <CentaurLaunchLogViewer />
        <h4 className="settings-group-title">{t('settingsPage.systemActions.troubleshootingWindowsHeading')}</h4>
        <div className="centaur-troubleshoot">
          <p>
            <Trans
              i18nKey="settingsPage.systemActions.troubleshootingDotSource"
              components={[<code key="dotSourced" />, <code key="bare" />]}
            />
          </p>
          <p>{t('settingsPage.systemActions.troubleshootingUnsigned')}</p>
          <p>{t('settingsPage.systemActions.troubleshootingBypassIntro')}</p>
          <ShellCommand command={t('settingsPage.systemActions.troubleshootingBypassCommand')} />
          <p>{t('settingsPage.systemActions.troubleshootingUnblockIntro')}</p>
          <ShellCommand command={t('settingsPage.systemActions.troubleshootingUnblockCommand')} />
          <ShellCommand command={t('settingsPage.systemActions.troubleshootingRunCommand')} />
          <p>{t('settingsPage.systemActions.troubleshootingPolicyIntro')}</p>
          <ShellCommand command={t('settingsPage.systemActions.troubleshootingPolicyCommand')} />
          <p>{t('settingsPage.systemActions.troubleshootingAdmin')}</p>
        </div>
      </CollapsibleCard>
    </section>
  );
}


// Live system telemetry from GET /api/system/stats. Read-only and
// unauthenticated, so no login flow is needed. Values match the e-paper About
// screen because both read the same universalchess.board.system_info source.
interface SystemStats {
  hostname: string;
  cpu_percent: number;
  cpu_temperature_celsius: number | null;
  memory_used_bytes: number;
  memory_total_bytes: number;
  memory_percent: number;
  disk_used_bytes: number;
  disk_total_bytes: number;
  disk_percent: number;
  uptime_seconds: number;
  load_average_1m: number | null;
}

// Boot-stable hardware identity from GET /api/system/hardware. Fetched once
// (these facts do not change while the board runs), unlike the polled stats.
type HotspotHealth = 'ok' | 'affected' | 'unknown';
type DisplayStatus = 'ok' | 'failed' | 'unknown';
// Active bluetoothd stack. Mirrors the board's managers/bluez_patch_status
// closed set: only 'patched' warns (a substituted binary that forgoes distro
// security updates); 'stock' is healthy and 'unknown' means no marker was read.
type BluezStack = 'stock' | 'patched' | 'unknown';

interface HardwareInfo {
  pi_model: string | null;
  kernel_release: string;
  os_pretty_name: string | null;
  os_variant: string | null;
  wireless_chip: string | null;
  wifi_firmware_version: string | null;
  wifi_firmware_package: string | null;
  bluez_version: string | null;
  bluez_stack: BluezStack;
  bluez_stack_summary: string;
  hotspot_health: HotspotHealth;
  hotspot_summary: string;
  display_model: string;
  display_controller: string;
  display_driver: string;
  display_resolution: string;
  display_status: DisplayStatus;
  display_detail: string;
}

// Exhaustive mapping over the closed HotspotHealth union (no default branch, so
// a new health state would fail to type-check here rather than render wrongly).
const HOTSPOT_HEALTH_BADGE = {
  ok: { variant: 'success', labelKey: 'settingsPage.systemInfo.hotspotOk' },
  affected: { variant: 'danger', labelKey: 'settingsPage.systemInfo.hotspotAffected' },
  unknown: { variant: 'default', labelKey: 'settingsPage.systemInfo.hotspotUnknown' },
} satisfies Record<HotspotHealth, { variant: 'success' | 'danger' | 'default'; labelKey: string }>;

// Exhaustive mapping over the closed DisplayStatus union. The panel identity is
// fixed, but whether it initialized is reported live by the board: a V1 /
// unresponsive panel latches 'failed' so the card never falsely claims "OK".
const DISPLAY_STATUS_BADGE = {
  ok: { variant: 'success', labelKey: 'settingsPage.systemInfo.displayOk' },
  failed: { variant: 'danger', labelKey: 'settingsPage.systemInfo.displayFailed' },
  unknown: { variant: 'default', labelKey: 'settingsPage.systemInfo.displayUnknown' },
} satisfies Record<DisplayStatus, { variant: 'success' | 'danger' | 'default'; labelKey: string }>;

// Exhaustive mapping over the closed BluezStack union. 'patched' is the only
// warning state (substituted binary, no distro security updates); 'stock' is
// healthy and 'unknown' is non-alarming (no marker read).
const BLUEZ_STACK_BADGE = {
  stock: { variant: 'success', labelKey: 'settingsPage.systemInfo.bluezStock' },
  patched: { variant: 'danger', labelKey: 'settingsPage.systemInfo.bluezPatched' },
  unknown: { variant: 'default', labelKey: 'settingsPage.systemInfo.bluezUnknown' },
} satisfies Record<BluezStack, { variant: 'success' | 'danger' | 'default'; labelKey: string }>;

const SYSTEM_STATS_POLL_MS = 5000;
const EM_DASH = '\u2014';

// Telemetry rows kept visible while the card is collapsed. CPU and memory are the
// live health signals worth an at-a-glance check, so they always show; the rest
// (hostname, storage, hardware identity, display, bluetooth) is detail revealed
// only on expand. Ids match the row ids built below.
const ALWAYS_VISIBLE_STAT_IDS = ['cpu', 'memory'];

// Rows that describe wireless hardware, gated on that hardware existing. A plain
// Pi Zero has no wireless die, so these report on nothing -- and the advertising
// row would read "unknown", which is easily taken for "possibly broken" and sends
// someone diagnosing a board that is simply not equipped.
//
// Split per radio rather than one wireless group: the combo-die and firmware rows
// are worth reporting whenever either radio is fitted (a dongle for one of them
// makes the wireless stack live again), while BlueZ and advertising mean nothing
// without a controller.
const WIRELESS_ROW_IDS = ['wifiBtChip', 'wifiFirmware'];
const BLUETOOTH_ROW_IDS = ['bluez', 'bluezStack', 'btAdvertising'];

// Render a nullable string field as itself or an em dash, never an empty cell.
function orDash(value: string | null): string {
  return value && value.trim() ? value : EM_DASH;
}

// Which package carries the radio's firmware is distribution-specific
// (firmware-brcm80211 on a Raspberry Pi, armbian-firmware on an Orange Pi), so
// the version is shown with the package it came from -- a bare version does not
// say what to upgrade.
function formatWifiFirmware(version: string | null, packageName: string | null): string {
  if (!version || !version.trim()) return EM_DASH;
  return packageName && packageName.trim() ? `${version} (${packageName})` : version;
}

// Distro pretty name plus Lite/Desktop/Server when the collector named an edition.
// Either part may be absent (unreadable os-release, or a Debian server that is
// not Raspberry Pi OS Lite); an empty cell is never shown.
function formatOsEdition(pretty: string | null, variant: string | null): string {
  const name = pretty?.trim() ?? '';
  const edition = variant?.trim() ?? '';
  if (name && edition) return `${name}, ${edition}`;
  if (name) return name;
  if (edition) return edition;
  return EM_DASH;
}

function formatStatPercent(value: number | null): string {
  return value == null ? EM_DASH : `${Math.round(value)}%`;
}

function formatStatTemperature(celsius: number | null): string {
  return celsius == null ? EM_DASH : `${Math.round(celsius)}\u00b0C`;
}

function formatStatGiB(bytes: number): string {
  return `${(bytes / 1024 ** 3).toFixed(1)} GiB`;
}

// Mirrors board.system_info.format_uptime: floor to whole units, switch to
// day/hour granularity at the day boundary so the value stays compact.
function formatStatUptime(seconds: number): string {
  const totalMinutes = Math.floor(seconds / 60);
  const minutes = totalMinutes % 60;
  const totalHours = Math.floor(totalMinutes / 60);
  const hours = totalHours % 24;
  const days = Math.floor(totalHours / 24);
  if (days >= 1) return `${days}d ${hours}h`;
  if (totalHours >= 1) return `${totalHours}h ${minutes}m`;
  return `${minutes}m`;
}

function SystemInfoCard() {
  const { t } = useTranslation();
  const { hasWifi, hasBluetooth, probed } = useRadioCapability();
  const [stats, setStats] = useState<SystemStats | null>(null);
  const [error, setError] = useState(false);
  // Collapsed by default: CPU and memory stay visible, the rest is hidden until
  // the user expands the card.
  const [expanded, setExpanded] = useState(false);
  // Hardware identity is boot-stable, so it is fetched once on mount rather
  // than polled. A failure here leaves the (polled) telemetry rows unaffected.
  const [hardware, setHardware] = useState<HardwareInfo | null>(null);

  useEffect(() => {
    let active = true;
    const load = async () => {
      try {
        const response = await fetch(buildApiUrl('/api/system/stats'));
        if (!response.ok) throw new Error(`status ${response.status}`);
        const data = (await response.json()) as SystemStats;
        if (active) {
          setStats(data);
          setError(false);
        }
      } catch {
        if (active) setError(true);
      }
    };
    load();
    const intervalId = setInterval(load, SYSTEM_STATS_POLL_MS);
    return () => {
      active = false;
      clearInterval(intervalId);
    };
  }, []);

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const response = await fetch(buildApiUrl('/api/system/hardware'));
        if (!response.ok) throw new Error(`status ${response.status}`);
        const data = (await response.json()) as HardwareInfo;
        if (active) setHardware(data);
      } catch {
        // Non-fatal: telemetry rows still render without hardware identity.
      }
    })();
    return () => {
      active = false;
    };
  }, []);

  const telemetryRows: { id: string; label: string; value: ReactNode }[] = stats
    ? [
        { id: 'hostname', label: t('settingsPage.systemInfo.hostname'), value: stats.hostname },
        {
          id: 'cpu',
          label: t('settingsPage.systemInfo.cpu'),
          value: `${formatStatPercent(stats.cpu_percent)} / ${formatStatTemperature(stats.cpu_temperature_celsius)}`,
        },
        {
          id: 'memory',
          label: t('settingsPage.systemInfo.memory'),
          value: `${formatStatPercent(stats.memory_percent)} (${formatStatGiB(stats.memory_used_bytes)} / ${formatStatGiB(stats.memory_total_bytes)})`,
        },
        {
          id: 'storage',
          label: t('settingsPage.systemInfo.storage'),
          value: `${formatStatPercent(stats.disk_percent)} (${formatStatGiB(stats.disk_used_bytes)} / ${formatStatGiB(stats.disk_total_bytes)})`,
        },
        { id: 'uptime', label: t('settingsPage.systemInfo.uptime'), value: formatStatUptime(stats.uptime_seconds) },
        {
          id: 'load',
          label: t('settingsPage.systemInfo.load'),
          value: stats.load_average_1m == null ? EM_DASH : stats.load_average_1m.toFixed(2),
        },
      ]
    : [];

  const hardwareRows: { id: string; label: string; value: ReactNode }[] = hardware
    ? [
        { id: 'device', label: t('settingsPage.systemInfo.device'), value: orDash(hardware.pi_model) },
        { id: 'os', label: t('settingsPage.systemInfo.os'), value: formatOsEdition(hardware.os_pretty_name, hardware.os_variant) },
        { id: 'kernel', label: t('settingsPage.systemInfo.kernel'), value: orDash(hardware.kernel_release) },
        { id: 'wifiBtChip', label: t('settingsPage.systemInfo.wifiBtChip'), value: orDash(hardware.wireless_chip) },
        {
          id: 'wifiFirmware',
          label: t('settingsPage.systemInfo.wifiFirmware'),
          value: formatWifiFirmware(hardware.wifi_firmware_version, hardware.wifi_firmware_package),
        },
        { id: 'bluez', label: t('settingsPage.systemInfo.bluez'), value: orDash(hardware.bluez_version) },
        {
          id: 'bluezStack',
          label: t('settingsPage.systemInfo.bluezStack'),
          value: (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-1)' }}>
              <Badge variant={BLUEZ_STACK_BADGE[hardware.bluez_stack].variant}>
                {t(BLUEZ_STACK_BADGE[hardware.bluez_stack].labelKey)}
              </Badge>
              <span className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
                {hardware.bluez_stack_summary}
              </span>
            </div>
          ),
        },
        {
          id: 'btAdvertising',
          label: t('settingsPage.systemInfo.btAdvertising'),
          value: (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-1)' }}>
              <Badge variant={HOTSPOT_HEALTH_BADGE[hardware.hotspot_health].variant}>
                {t(HOTSPOT_HEALTH_BADGE[hardware.hotspot_health].labelKey)}
              </Badge>
              <span className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
                {hardware.hotspot_summary}
              </span>
            </div>
          ),
        },
        { id: 'display', label: t('settingsPage.systemInfo.display'), value: hardware.display_model },
        { id: 'displayDriver', label: t('settingsPage.systemInfo.displayDriver'), value: `${hardware.display_driver} (${hardware.display_controller})` },
        { id: 'resolution', label: t('settingsPage.systemInfo.resolution'), value: `${hardware.display_resolution} px` },
        {
          id: 'displayStatus',
          label: t('settingsPage.systemInfo.displayStatus'),
          value: (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-1)' }}>
              <Badge variant={DISPLAY_STATUS_BADGE[hardware.display_status].variant}>
                {t(DISPLAY_STATUS_BADGE[hardware.display_status].labelKey)}
              </Badge>
              <span className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
                {hardware.display_detail}
              </span>
            </div>
          ),
        },
      ]
    : [];

  // Every wireless row is withheld until the probe answers, so an unequipped
  // board never flashes them in and out. An unreadable probe keeps them (the
  // hook's fail-open value): they are what an operator reads while diagnosing
  // Bluetooth, and a board that cannot answer the probe is exactly the board
  // being diagnosed.
  const hiddenRadioRowIds = new Set(
    probed
      ? [
          ...(hasWifi || hasBluetooth ? [] : WIRELESS_ROW_IDS),
          ...(hasBluetooth ? [] : BLUETOOTH_ROW_IDS),
        ]
      : [...WIRELESS_ROW_IDS, ...BLUETOOTH_ROW_IDS],
  );
  const rows = [...telemetryRows, ...hardwareRows].filter(
    (row) => !hiddenRadioRowIds.has(row.id),
  );
  const visibleRows = expanded
    ? rows
    : rows.filter((row) => ALWAYS_VISIBLE_STAT_IDS.includes(row.id));

  return (
    <Card className="mb-6">
      <CardHeader
        title={t('settingsPage.systemInfo.title')}
        action={
          stats ? (
            <Button
              variant="secondary"
              size="sm"
              onClick={() => setExpanded((prev) => !prev)}
              aria-expanded={expanded}
            >
              {t(expanded ? 'settingsPage.hideDetails' : 'settingsPage.showDetails')}
            </Button>
          ) : undefined
        }
      />
      {error && !stats && (
        <p className="text-muted">{t('settingsPage.systemInfo.unavailable')}</p>
      )}
      {!error && !stats && <p className="text-muted">{t('settingsPage.systemInfo.loading')}</p>}
      {stats && (
        <dl className="system-info-grid">
          {visibleRows.map((row) => (
            <div key={row.id} style={{ display: 'contents' }}>
              <dt className="text-muted">{row.label}</dt>
              <dd>{row.value}</dd>
            </div>
          ))}
        </dl>
      )}
    </Card>
  );
}
