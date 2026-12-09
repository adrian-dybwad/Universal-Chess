/**
 * The app-wide engine defaults the board reports at `/api/engine-defaults`:
 * Hash, Threads, Move Overhead and the Syzygy probe settings every engine
 * inherits, with the limits the board allows for them.
 */

export interface EngineDefaultsStatus {
  hash: number;
  threads: number;
  move_overhead: number;
  syzygy_probe_limit: number;
  syzygy_probe_depth: number;
  syzygy_50_move_rule: boolean;
  hash_max_mb: number;
  threads_max: number;
  move_overhead_max: number;
  ram_mb: number | null;
  constrained: boolean;
}

/** The defaults a user can change; the rest describe the board. */
export type EditableEngineDefault =
  | 'hash'
  | 'threads'
  | 'move_overhead'
  | 'syzygy_probe_limit'
  | 'syzygy_probe_depth'
  | 'syzygy_50_move_rule';

/** One save: the defaults it changes, with their new values. */
export type EngineDefaultsChange = Partial<Pick<EngineDefaultsStatus, EditableEngineDefault>>;

export function parseEngineDefaults(raw: unknown): EngineDefaultsStatus {
  const value = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {};
  const num = (key: string, fallback: number): number =>
    typeof value[key] === 'number' && Number.isFinite(value[key] as number)
      ? (value[key] as number)
      : fallback;
  const nullableNum = (key: string): number | null =>
    typeof value[key] === 'number' && Number.isFinite(value[key] as number)
      ? (value[key] as number)
      : null;
  return {
    hash: num('hash', 16),
    threads: num('threads', 1),
    move_overhead: num('move_overhead', 100),
    syzygy_probe_limit: num('syzygy_probe_limit', 5),
    syzygy_probe_depth: num('syzygy_probe_depth', 1),
    syzygy_50_move_rule: value.syzygy_50_move_rule !== false,
    hash_max_mb: num('hash_max_mb', 64),
    threads_max: num('threads_max', 8),
    move_overhead_max: num('move_overhead_max', 1000),
    ram_mb: nullableNum('ram_mb'),
    constrained: value.constrained === true,
  };
}

/**
 * The values the board stored for `change`, read from its save response.
 *
 * The board may store a value other than the one sent (it clamps to its
 * limits), so its answer wins. A field the answer lacks keeps the sent value
 * rather than a parse default, which would show a number nobody chose.
 */
export function storedEngineDefaults(raw: unknown, change: EngineDefaultsChange): EngineDefaultsChange {
  const answer = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {};
  const stored: Record<string, unknown> = {};
  for (const [key, sent] of Object.entries(change)) {
    stored[key] = typeof answer[key] === typeof sent ? answer[key] : sent;
  }
  return stored as EngineDefaultsChange;
}

/** `draft` without `keys`, or null once nothing is left. */
export function withoutEngineDefaults(
  draft: EngineDefaultsChange | null,
  keys: readonly EditableEngineDefault[],
): EngineDefaultsChange | null {
  if (!draft) return null;
  const rest = { ...draft };
  for (const key of keys) delete rest[key];
  return Object.keys(rest).length > 0 ? rest : null;
}
