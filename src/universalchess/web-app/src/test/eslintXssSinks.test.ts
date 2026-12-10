// @vitest-environment node
import { describe, it, expect, beforeAll } from 'vitest';
import { ESLint } from 'eslint';
import path from 'node:path';

/**
 * Guards the lint gate on XSS sinks: code that hands a string to the browser as
 * HTML fails lint, so it is caught before CodeQL. The gate is spread over
 * plugins whose ESLint support moves at different speeds (an ESLint upgrade
 * can force one out), so it is checked by behaviour, not by rule name. How a
 * regression manifests: a "flags" case reports no error (an HTML sink passes
 * lint) or an "accepts" case reports one (the probe itself trips a rule, which
 * would hide a missing sink check).
 */

const WEB_APP_ROOT = path.resolve(__dirname, '../..');
const ERROR_SEVERITY = 2;

let eslint: ESLint;

beforeAll(() => {
  eslint = new ESLint({ cwd: WEB_APP_ROOT });
});

async function errorCount(source: string, fileName: string): Promise<number> {
  const filePath = path.join(WEB_APP_ROOT, 'src', fileName);
  const [result] = await eslint.lintText(source, { filePath });
  return result.messages.filter((message) => message.severity === ERROR_SEVERITY).length;
}

// A component file may export only components, or react-refresh reports it.
function errorsInComponent(jsx: string): Promise<number> {
  const source = [
    'declare const Panel: (props: object) => null;',
    'export function Probe({ html }: { html: string }) {',
    `  return (<div><Panel />${jsx}{html.length}</div>);`,
    '}',
    '',
  ].join('\n');
  return errorCount(source, 'XssSinkProbe.tsx');
}

// A plain function: inside a component the React hooks rules reject any write
// to an outside value, which would mask the sink.
function errorsInDomCode(statement: string): Promise<number> {
  const source = [
    'export function write(node: HTMLElement, html: string) {',
    '  node.title = html;',
    `  ${statement}`,
    '}',
    '',
  ].join('\n');
  return errorCount(source, 'xssSinkProbe.ts');
}

describe('XSS sink lint gate', () => {
  it.each([
    ['on a DOM element', '<div dangerouslySetInnerHTML={{ __html: html }} />'],
    ['passed to a component', '<Panel dangerouslySetInnerHTML={{ __html: html }} />'],
  ])('flags dangerouslySetInnerHTML %s', async (_case, jsx) => {
    expect(await errorsInComponent(jsx)).toBe(1);
  });

  it.each([
    ['an innerHTML assignment', 'node.innerHTML = html;'],
    ['insertAdjacentHTML', "node.insertAdjacentHTML('beforeend', html);"],
  ])('flags %s', async (_case, statement) => {
    expect(await errorsInDomCode(statement)).toBe(1);
  });

  it('accepts text rendered by React', async () => {
    expect(await errorsInComponent('{html}')).toBe(0);
  });

  it('accepts a textContent assignment', async () => {
    expect(await errorsInDomCode('node.textContent = html;')).toBe(0);
  });
});
