import js from '@eslint/js';
import svelte from 'eslint-plugin-svelte';
import globals from 'globals';
import ts from 'typescript-eslint';

// Rule for the whole web app (PLAN.md section 9.1): no {@html} and no innerHTML.
// A database value must never reach the page as HTML. Mail HTML goes through DOMPurify in one reviewed module.
// The no-restricted-syntax entries of the HTML rule. The portal link rule adds its entries for the app code.
const htmlSinkSyntax = [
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
];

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
	'no-restricted-syntax': ['error', ...htmlSinkSyntax]
};

// Portal link rule (OWNER-DECISIONS.md, "Open in Zillow or Redfin", and AGENTS.md section 8).
// The app code must not hold a URL of a listing portal or of a portal image host.
// Exception: src/lib/listing/links.ts holds the link forms of the listing panel:
// - PORTAL_LINK_FORMS[0] + the stored Redfin path.
// - PORTAL_LINK_FORMS[1] + <zpid>_zpid/.
// - PORTAL_LINK_FORMS[2] + <address slug>_rb/ (2026-11-20, a listing with no zpid).
// A host name with no "//" before it stays permitted. The link filters use such names to refuse a portal link.
// The text "\x2f" is a slash. An esquery regular expression cannot hold a plain slash.
const PORTAL_LINK_MODULE = 'src/lib/listing/links.ts';
const PORTAL_LINK_FORMS = [
	'https://www.redfin.com',
	'https://www.zillow.com/homedetails/',
	'https://www.zillow.com/homes/'
];
const PORTAL_NAMES = '(redfin|zillow|realtor|homes|trulia|cdn-redfin|rdcpix|zillowstatic)';
const PORTAL_URL = `\\x2f\\x2f([^\\x2f@]*@)?([a-z0-9-]+\\.)*${PORTAL_NAMES}\\.com`;
// The same URL in the source of a regular expression: "\/\/www\.redfin\.com".
const PORTAL_URL_IN_REGEX = `(\\\\?\\x2f){2}([^\\x2f@]*@)?([a-z0-9-]+\\\\?\\.)*${PORTAL_NAMES}\\\\?\\.com`;
const PORTAL_MESSAGE =
	'Do not write a portal URL in the app code. Only src/lib/listing/links.ts holds the link forms of "Open in Redfin" and "Open in Zillow".';

/** @param {string[]} forms The exact texts that are permitted. */
function portalUrlSyntax(forms) {
	const permitted = forms.map((f) => `:not([value='${f}'])`).join('');
	return [
		{ selector: `Literal[value=/${PORTAL_URL}/i]${permitted}`, message: PORTAL_MESSAGE },
		{ selector: `Literal[regex.pattern=/${PORTAL_URL_IN_REGEX}/i]`, message: PORTAL_MESSAGE },
		{ selector: `TemplateElement[value.raw=/${PORTAL_URL}/i]`, message: PORTAL_MESSAGE },
		{ selector: `SvelteLiteral[value=/${PORTAL_URL}/i]`, message: PORTAL_MESSAGE },
		// The text of an element in the markup, for example <p>https://www.redfin.com/x</p>.
		{ selector: `SvelteText[value=/${PORTAL_URL}/i]`, message: PORTAL_MESSAGE }
	];
}

// A link with a target must have the words noopener and noreferrer in a fixed rel text.
// The new page gets no window handle and no referrer.
const REL_LITERAL = "SvelteAttribute[key.name='rel'] > SvelteLiteral";
const blankLinkSyntax = [
	{
		selector: `SvelteElement[name.name='a'] > SvelteStartTag:has(SvelteAttribute[key.name='target']):not(:has(${REL_LITERAL}[value=/(^|\\s)noopener(\\s|$)/][value=/(^|\\s)noreferrer(\\s|$)/]))`,
		message: 'A link with a target must have rel="noopener noreferrer".'
	},
	{
		// No prefetch, no preview: the page must not tell the browser to load or to connect to another page early.
		selector:
			`SvelteElement[name.name='link'] > SvelteStartTag > ${REL_LITERAL}[value=/prefetch|prerender|preconnect|preload/i]`,
		message: 'Do not use a prefetch, prerender, preconnect or preload link in a component.'
	}
];

/**
 * @param {string[]} forms
 * @returns {import('eslint').Linter.RulesRecord}
 */
function syntaxRules(forms) {
	return {
		'no-restricted-syntax': ['error', ...htmlSinkSyntax, ...portalUrlSyntax(forms), ...blankLinkSyntax]
	};
}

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
		// The app code. lint-fixtures/ is in the list for the self-test scout/ops/ci/web-link-rule.sh.
		files: ['src/**', 'lint-fixtures/**'],
		rules: syntaxRules([])
	},
	{
		files: [PORTAL_LINK_MODULE],
		rules: syntaxRules(PORTAL_LINK_FORMS)
	},
	{
		// lint-fixtures/ holds files that must fail the HTML rule. scout/ops/ci/web-html-rule.sh lints them.
		ignores: ['build/', '.svelte-kit/', 'node_modules/', 'lint-fixtures/']
	}
);
