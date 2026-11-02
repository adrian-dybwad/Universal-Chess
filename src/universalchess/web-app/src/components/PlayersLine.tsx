import { useTranslation } from 'react-i18next';

interface PlayersLineProps {
  white: string;
  black: string;
  /** Container class: `players-line` above a board, `game-players` on a history card. */
  className: string;
}

/**
 * "White (W) vs Black (B)": both names with their side markers, the markers
 * and "vs" in the app language. The spaces between parts are text nodes, so
 * an inline container shows them and a flex container (which drops
 * whitespace-only children) spaces the parts with its gap instead.
 */
export function PlayersLine({ white, black, className }: PlayersLineProps) {
  const { t } = useTranslation();
  return (
    <div className={className}>
      <strong>{white}</strong>{' '}
      <span className="text-muted">{t('color.whiteMarker')}</span>{' '}
      <span className="players-vs">{t('common.versus')}</span>{' '}
      <strong>{black}</strong>{' '}
      <span className="text-muted">{t('color.blackMarker')}</span>
    </div>
  );
}
