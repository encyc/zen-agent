import js from '@eslint/js'
import tseslint from 'typescript-eslint'
import reactHooks from 'eslint-plugin-react-hooks'
import jsxA11y from 'eslint-plugin-jsx-a11y'

/**
 * The renderer's lint gate.
 *
 * TypeScript already proves the shape of a value, so this config spends its
 * budget on the three classes of bug the compiler cannot see:
 *
 *   - hook rules (`react-hooks`): a stale closure or a conditional hook is
 *     legal TS and a broken renderer. 128 effects live in this tree;
 *     `exhaustive-deps` is the only mechanical check on their dependencies.
 *   - accessibility (`jsx-a11y`): the chrome already carries 137 aria-labels
 *     and 96 roles by hand, and a lint rule is what keeps that from rotting.
 *   - unhandled async (`no-floating-promises`, `no-misused-promises`): an
 *     un-awaited call loses its rejection silently, and most of this app's
 *     work arrives over an RPC promise.
 *
 * Type-aware rules need the compiler's types, so they are declared only for
 * `src/**`, which is what `tsconfig.json` includes; the tests and the
 * Playwright specs are linted with the syntax rules alone. Formatting is not
 * this file's business — there is no formatter in the tree, and adding
 * stylistic rules here would bury the three signals above.
 */
export default tseslint.config(
  { ignores: ['dist/**', 'node_modules/**', 'src-tauri/**', 'test-results/**'] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  reactHooks.configs['recommended-latest'],
  jsxA11y.flatConfigs.recommended,
  {
    files: ['**/*.ts', '**/*.tsx'],
    languageOptions: { parserOptions: { ecmaFeatures: { jsx: true } } },
    rules: {
      // The compiler resolves identifiers; `no-undef` only produces false
      // positives on the DOM/Node globals a ts file legitimately reads.
      'no-undef': 'off',
      // Match what `noUnusedParameters` already accepts: a leading underscore
      // is the author saying the slot is part of the signature, not the body.
      '@typescript-eslint/no-unused-vars': [
        'error',
        { argsIgnorePattern: '^_', varsIgnorePattern: '^_', caughtErrorsIgnorePattern: '^_' },
      ],
      // `autofocus` is how a desktop shell works: the palette, the rename
      // field and the search inputs are opened by a command and exist to be
      // typed into. The rule's guidance targets pages that steal focus on load.
      'jsx-a11y/no-autofocus': 'off',
    },
  },
  {
    // The screenshot script drives a real browser from Node: `process` and
    // `console` belong to the runner, `document`/`window`/`localStorage` to the
    // page code it hands to `addInitScript`.
    files: ['scripts/**/*.mjs'],
    languageOptions: {
      globals: {
        process: 'readonly',
        console: 'readonly',
        document: 'readonly',
        window: 'readonly',
        localStorage: 'readonly',
      },
    },
  },
  {
    files: ['src/**/*.ts', 'src/**/*.tsx'],
    languageOptions: {
      parserOptions: { projectService: true, tsconfigRootDir: import.meta.dirname },
    },
    rules: {
      '@typescript-eslint/no-floating-promises': 'error',
      '@typescript-eslint/no-misused-promises': 'error',
    },
  },
)
