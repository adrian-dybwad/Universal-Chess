import { describe, it, expect } from 'vitest';
import { catalogLabel, type MenuCatalog } from './menuCatalog';
import menuSchemaFixture from '../test/fixtures/menuSchema';

/**
 * Guards the label a page shows for a catalog node.
 *
 * The catalog is served already translated, so its label is the one to show.
 * Pages used to fall back to English text written beside the lookup
 * ('Lichess Lobby', 'Accounts', 'Seek'), which shows English on a translated
 * board if a node is ever missing and hides that the catalog is incomplete.
 * How a regression manifests: a missing node yields English prose instead of
 * its id, or a present node yields its id instead of its label.
 */

const catalog = menuSchemaFixture as unknown as MenuCatalog;

describe('catalogLabel', () => {
  it.each([
    ['players.lichess', 'Lichess Lobby'],
    ['players.accounts', 'Accounts'],
    ['lichess.seek', 'Seek'],
  ])('returns the catalog label of %s', (id, label) => {
    expect(catalogLabel(catalog, id)).toBe(label);
  });

  it('returns the id of a node the catalog does not have', () => {
    const empty: MenuCatalog = { ...catalog, nodes: [] };
    expect(catalogLabel(empty, 'players.lichess')).toBe('players.lichess');
  });
});
