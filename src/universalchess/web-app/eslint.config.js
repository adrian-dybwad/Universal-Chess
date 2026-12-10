import js from '@eslint/js'
import globals from 'globals'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'
import nounsanitized from 'eslint-plugin-no-unsanitized'
import i18next from 'eslint-plugin-i18next'
import i18nextDefaults from 'eslint-plugin-i18next/lib/options/defaults.js'
import tseslint from 'typescript-eslint'
import { defineConfig, globalIgnores } from 'eslint/config'

// Attributes a user reads or hears. Every other attribute holds a prop value
// (variant, size, to, name, ...), which the rule must leave alone to stay on.
const TEXT_ATTRIBUTES = ['aria-label', 'aria-description', 'title', 'placeholder', 'alt', 'label', 'confirmLabel']

// Calls whose string arguments are catalog ids or section keys, never text.
// The rule skips everything inside an excluded call, so only add functions
// that take no JSX or text.
const ID_CALLEES = ['childrenOf', 'catalogLabel', 'buildSections', 'renderOutcome', 'renderPlayerCard']

export default defineConfig([
  globalIgnores(['dist']),
  {
    files: ['**/*.{ts,tsx}'],
    extends: [
      js.configs.recommended,
      tseslint.configs.recommended,
      reactHooks.configs.flat.recommended,
      reactRefresh.configs.vite,
      // Security: flag XSS sinks so they fail lint before they reach CodeQL.
      // no-unsanitized covers "DOM text reinterpreted as HTML" (innerHTML,
      // insertAdjacentHTML, document.write, Range.createContextualFragment).
      nounsanitized.configs.recommended,
    ],
    languageOptions: {
      ecmaVersion: 2020,
      globals: globals.browser,
    },
    rules: {
      'no-restricted-syntax': [
        'error',
        {
          // React-specific XSS vector (CodeQL js/xss), on any element: a
          // component can forward the prop to a DOM node.
          selector: "JSXAttribute[name.name='dangerouslySetInnerHTML']",
          message: 'dangerouslySetInnerHTML renders a string as HTML; render React elements instead.',
        },
        {
          // react-i18next 17 resolves <0> against the whole object, so the
          // element is dropped and only its text renders.
          selector:
            "JSXAttribute[name.name='components'] > JSXExpressionContainer > ObjectExpression > Property[key.type='Literal']",
          message: 'Pass Trans components as an array when the translation uses numbered tags like <0>.',
        },
      ],
    },
  },
  {
    // Text a user reads comes from the translation bundles. Tests assert on
    // rendered English, so they are exempt. Options replace the plugin's
    // defaults group by group, hence the explicit merge of callees.
    files: ['src/**/*.tsx'],
    ignores: ['**/*.test.tsx', 'src/test/**'],
    plugins: { i18next },
    rules: {
      'i18next/no-literal-string': [
        'error',
        {
          mode: 'jsx-only',
          'jsx-attributes': { include: TEXT_ATTRIBUTES, exclude: [] },
          callees: { exclude: [...i18nextDefaults.callees.exclude, ...ID_CALLEES] },
          message: 'Text shown to a user must come from t() or <Trans>; move it into the locale bundles.',
        },
      ],
    },
  },
])
