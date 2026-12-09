import { useTranslation } from 'react-i18next';
import { Card, CardHeader, FormRow, Slider } from './ui';
import { useEngineDefaultsDraft } from './useEngineDefaultsDraft';

/**
 * App-wide Hash / Threads / Move Overhead on Chess Engines.
 *
 * Every engine that advertises these options inherits the values until it
 * unchecks Use shared defaults in its profile editor.
 */

/** Shared default Hash; above this on a constrained board shows a RAM warning. */
const HASH_SAFE_DEFAULT_MB = 16;

const CARD_DEFAULTS = ['hash', 'threads', 'move_overhead'] as const;

export function EngineDefaultsCard() {
  const { t } = useTranslation();
  const { shown: status, preview, commit, saveFailed } = useEngineDefaultsDraft(CARD_DEFAULTS);

  return (
    <Card className="mb-6 engine-defaults-card">
      <CardHeader title={t('settingsPage.engineDefaults.title')} />
      <p className="text-muted syzygy-card-copy">{t('settingsPage.engineDefaults.description')}</p>
      {saveFailed && (
        <p className="syzygy-card-error" role="alert">{t('settingsPage.engineDefaults.failAction')}</p>
      )}
      {status.constrained && status.hash > HASH_SAFE_DEFAULT_MB && (
        <p className="syzygy-card-constrained" role="status">
          {t('settingsPage.engineDefaults.hashConstrained', {
            ram: status.ram_mb ?? 0,
            safe: HASH_SAFE_DEFAULT_MB,
          })}
        </p>
      )}
      <FormRow label={t('settingsPage.engineDefaults.hash')} help={t('settingsPage.engineDefaults.hashHelp')}>
        <Slider
          value={status.hash}
          min={1}
          max={Math.max(1, status.hash_max_mb)}
          onChange={(value) => preview({ hash: value })}
          onCommit={(value) => commit({ hash: value })}
        />
      </FormRow>
      <FormRow label={t('settingsPage.engineDefaults.threads')} help={t('settingsPage.engineDefaults.threadsHelp')}>
        <Slider
          value={status.threads}
          min={1}
          max={Math.max(1, status.threads_max)}
          onChange={(value) => preview({ threads: value })}
          onCommit={(value) => commit({ threads: value })}
        />
      </FormRow>
      <FormRow
        label={t('settingsPage.engineDefaults.moveOverhead')}
        help={t('settingsPage.engineDefaults.moveOverheadHelp')}
      >
        <Slider
          value={status.move_overhead}
          min={0}
          max={Math.max(0, status.move_overhead_max)}
          step={10}
          onChange={(value) => preview({ move_overhead: value })}
          onCommit={(value) => commit({ move_overhead: value })}
        />
      </FormRow>
    </Card>
  );
}
