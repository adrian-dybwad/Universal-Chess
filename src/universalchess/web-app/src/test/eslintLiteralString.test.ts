// @vitest-environment node
import { describe, it, expect, beforeAll } from 'vitest';
import { ESLint } from 'eslint';
import path from 'node:path';

/**
 * Guards the contract of the project's `i18next/no-literal-string` setup: text
 * a user reads must come from the translation bundles, while ids, class names
 * and prop values are left alone so the rule stays quiet enough to keep on.
 *
 * The rule's options are merged shallowly over the plugin's defaults, so a
 * config edit can silently drop a whole group (every callee exclusion, or every
 * checked attribute). How a regression manifests: a "flags" case reports no
 * error (English text would ship untranslated) or an "accepts" case reports one
 * (the rule turns noisy and invites blanket disables).
 */

const WEB_APP_ROOT = path.resolve(__dirname, '../..');
const PROBE_FILE = path.join(WEB_APP_ROOT, 'src', 'LiteralStringProbe.tsx');
const RULE_ID = 'i18next/no-literal-string';

let eslint: ESLint;

beforeAll(() => {
  eslint = new ESLint({ cwd: WEB_APP_ROOT });
});

async function literalStringFindings(jsx: string): Promise<number> {
  const source = [
    "import { useTranslation } from 'react-i18next';",
    'declare function childrenOf(catalog: unknown, id: string): unknown[];',
    'declare function catalogLabel(catalog: unknown, id: string): string;',
    'declare const catalog: unknown;',
    'declare const ok: boolean;',
    'export function Probe() {',
    '  const { t } = useTranslation();',
    `  return (<div>${jsx}</div>);`,
    '}',
    '',
  ].join('\n');
  const [result] = await eslint.lintText(source, { filePath: PROBE_FILE });
  return result.messages.filter((message) => message.ruleId === RULE_ID).length;
}

describe('i18next/no-literal-string configuration', () => {
  it.each([
    ['element text', '<p>Save game</p>'],
    ['a string chosen in JSX', "<p>{ok ? 'Saved' : t('a')}</p>"],
    ['an English fallback for a catalog label', "<p>{catalogLabel(catalog, 'x') ?? 'Accounts'}</p>"],
    ['an aria-label', '<button aria-label="Close dialog" />'],
    ['a title', '<span title="Board offline" />'],
    ['a placeholder', '<input placeholder="Your name" />'],
    ['an alt text', '<img alt="Board display" />'],
    ['a label prop', '<Row label="Seek" />'],
  ])('flags %s', async (_case, jsx) => {
    expect(await literalStringFindings(jsx)).toBe(1);
  });

  it.each([
    ['translated text', "<p>{t('games.title')}</p>"],
    ['prop values', '<Button variant="primary" size="sm" to="/games" name="cancel" />'],
    ['a class name', '<p className="text-muted" />'],
    ['an id passed to a catalog helper', "<p>{childrenOf(catalog, 'connectivity').length}</p>"],
    ['a comparison', "<p>{String(ok) === 'true' ? t('a') : t('b')}</p>"],
    ['punctuation only', '<p>({t("color.whiteSide")})</p>'],
  ])('accepts %s', async (_case, jsx) => {
    expect(await literalStringFindings(jsx)).toBe(0);
  });
});
