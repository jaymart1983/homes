import js from '@eslint/js';
import svelte from 'eslint-plugin-svelte';
import globals from 'globals';
import ts from 'typescript-eslint';

// Rule for the whole web app (PLAN.md section 9.1): no {@html} and no innerHTML.
// A database value must never reach the page as HTML. Mail HTML goes through DOMPurify in one reviewed module.
/** @type {import('eslint').Linter.RulesRecord} */
const htmlSinkRules = {
	'svelte/no-at-html-tags': 'error',
	'no-restricted-properties': [
		'error',
		{ property: 'innerHTML', message: 'Do not use innerHTML. Use text nodes or Svelte markup.' },
		{ property: 'outerHTML', message: 'Do not use outerHTML. Use text nodes or Svelte markup.' },
		{ property: 'insertAdjacentHTML', message: 'Do not use insertAdjacentHTML.' },
		{ object: 'document', property: 'write', message: 'Do not use document.write.' },
		{ property: 'createContextualFragment', message: 'Do not parse HTML strings.' },
		{ property: 'setHTMLUnsafe', message: 'Do not use setHTMLUnsafe.' },
		{ property: 'parseHTMLUnsafe', message: 'Do not parse HTML strings.' },
		{ property: 'parseFromString', message: 'Do not parse HTML strings.' }
	],
	'no-restricted-syntax': [
		'error',
		{
			selector: "MemberExpression[computed=true] > Literal[value=/^(innerHTML|outerHTML)$/]",
			message: 'Do not use innerHTML or outerHTML.'
		},
		{
			selector: "JSXAttribute[name.name='dangerouslySetInnerHTML']",
			message: 'Do not set raw HTML.'
		},
		{
			// Svelte directive bind:innerHTML={value} or bind:outerHTML={value}.
			selector: "SvelteDirective[kind='Binding'][key.name.name=/^(innerHTML|outerHTML)$/]",
			message: 'Do not bind innerHTML or outerHTML.'
		},
		{
			// Object.assign(el, { innerHTML: s }) and other object keys with the name innerHTML.
			selector: "Property[key.name=/^(innerHTML|outerHTML)$/]",
			message: 'Do not use innerHTML or outerHTML as an object key.'
		},
		{
			selector: "Property > Literal.key[value=/^(innerHTML|outerHTML)$/]",
			message: 'Do not use innerHTML or outerHTML as an object key.'
		},
		{
			// Reflect.set(el, 'innerHTML', s) and Reflect.set(el, `innerHTML`, s).
			selector:
				"CallExpression[callee.object.name='Reflect'][callee.property.name=/^(set|defineProperty)$/] > :matches(Literal[value=/^(innerHTML|outerHTML)$/], TemplateLiteral[quasis.0.value.cooked=/^(innerHTML|outerHTML)$/])",
			message: 'Do not set innerHTML or outerHTML through Reflect.'
		},
		{
			selector: "MemberExpression[computed=true] > TemplateLiteral[quasis.0.value.cooked=/^(innerHTML|outerHTML)$/]",
			message: 'Do not use innerHTML or outerHTML.'
		}
	]
};

export default ts.config(
	js.configs.recommended,
	...ts.configs.recommended,
	...svelte.configs.recommended,
	{
		languageOptions: {
			globals: { ...globals.browser, ...globals.node }
		}
	},
	{
		files: ['**/*.svelte', '**/*.svelte.ts', '**/*.svelte.js'],
		languageOptions: {
			parserOptions: {
				extraFileExtensions: ['.svelte'],
				parser: ts.parser
			}
		}
	},
	{
		rules: htmlSinkRules
	},
	{
		// lint-fixtures/ holds files that must fail the HTML rule. scout/ops/ci/web-html-rule.sh lints them.
		ignores: ['build/', '.svelte-kit/', 'node_modules/', 'lint-fixtures/']
	}
);
