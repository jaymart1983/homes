// HTML mail safety, layer 1b and layer 2 (design subsystem-mail.md section 9.3, work package M6).
//
// The backend sanitizes the HTML first (scout/scout/mail/sanitize.py). purify() sanitizes it again in the
// browser with DOMPurify. frameDocument() puts the result into a fixed document for a sandboxed frame.
// No code changes the HTML after DOMPurify. The fixed parts around it hold no value from the message,
// except the style sheet text. That text has no "<", so it cannot close its style element.
//
// The frame has no script permission, no form permission and an opaque origin. Its policy
// (default-src 'none') blocks each remote resource. Images load only as data: addresses, or from the
// image proxy when the person allowed images.
import DOMPurify from 'dompurify';

export const PROXY_ORIGIN = 'https://img.scoutguide.net';
export const FRAME_SANDBOX = 'allow-popups allow-popups-to-escape-sandbox';

const TAGS =
	'a abbr acronym address article aside b bdi bdo big blockquote br caption center cite code col colgroup dd del details dfn div dl dt em figcaption figure font footer h1 h2 h3 h4 h5 h6 header hgroup hr i img ins kbd li main mark nav ol p pre q rp rt ruby s samp section small span strike strong sub summary sup table tbody td tfoot th thead time tr tt u ul var wbr'.split(
		' '
	);
const ATTRS =
	'align alt bgcolor border cellpadding cellspacing class color colspan datetime dir face height href hspace id lang noshade nowrap rel rowspan scope size span src start style summary target title type valign value vspace width'.split(
		' '
	);
const FORBIDDEN = ['script', 'style', 'iframe', 'frame', 'object', 'embed', 'form', 'input', 'button', 'select', 'textarea', 'link', 'meta', 'base', 'svg', 'math', 'template', 'video', 'audio', 'noscript'];
const DATA_IMAGE = /^data:image\/(?:jpeg|png|gif|webp);base64,[A-Za-z0-9+/]+={0,2}$/;
const LINK = /^(?:https?:\/\/[^\s/]|mailto:)/i;
const STYLE_RISK = /url|expression|image-set|@|\\|position|behavior|binding/i;
// Link text that looks like a web address or a host name.
const LOOKS_LIKE_ADDRESS = /^(?:https?:\/\/)?((?:[a-z0-9-]+\.)+[a-z]{2,})(?:[/:?#]\S*)?$/i;

const BASE_CSS =
	'html{background:#fff;color:#111;font:15px/1.45 system-ui,-apple-system,sans-serif}' +
	'body{margin:8px;overflow-wrap:anywhere}img{max-width:100%;height:auto}table{max-width:100%}a{color:#0b57d0}';

// The proxy origin of the current purify() call. Null when images are blocked.
let activeProxy: string | null = null;
let hooked = false;

function hostOf(href: string): string | null {
	try {
		return new URL(href).hostname.toLowerCase();
	} catch {
		return null;
	}
}

function fixNode(node: Element): void {
	const name = node.nodeName.toLowerCase();
	const style = node.getAttribute('style');
	if (style !== null && STYLE_RISK.test(style)) node.removeAttribute('style');
	if (name === 'a') {
		const href = node.getAttribute('href');
		if (href === null || !LINK.test(href.trim())) {
			node.removeAttribute('href');
		} else {
			// Show the real host when the link text looks like a different address.
			const shown = LOOKS_LIKE_ADDRESS.exec((node.textContent ?? '').trim());
			const real = hostOf(href);
			if (shown && real && shown[1].toLowerCase() !== real) {
				node.appendChild(node.ownerDocument.createTextNode(` [${real}]`));
			}
		}
		node.setAttribute('target', '_blank');
		node.setAttribute('rel', 'noopener noreferrer nofollow');
	} else if (node.hasAttribute('href') || node.hasAttribute('target') || node.hasAttribute('rel')) {
		node.removeAttribute('href');
		node.removeAttribute('target');
		node.removeAttribute('rel');
	}
	if (node.hasAttribute('src')) {
		const src = node.getAttribute('src') ?? '';
		const proxied = activeProxy !== null && src.startsWith(`${activeProxy}/m/`);
		if (name !== 'img' || !(DATA_IMAGE.test(src) || proxied)) node.removeAttribute('src');
	}
}

/** Return the proxy origin when it is the fixed origin of the app policy. Else return null. */
export function checkedProxy(origin: string | null | undefined): string | null {
	return origin === PROXY_ORIGIN ? PROXY_ORIGIN : null;
}

/** Sanitize one HTML fragment from the mail API. proxyOrigin is null when images are blocked. */
export function purify(html: string, proxyOrigin: string | null): string {
	if (!DOMPurify.isSupported) return '';
	if (!hooked) {
		DOMPurify.addHook('afterSanitizeAttributes', (node) => {
			if (node.nodeType === 1) fixNode(node as Element);
		});
		hooked = true;
	}
	activeProxy = checkedProxy(proxyOrigin);
	try {
		return DOMPurify.sanitize(html, {
			ALLOWED_TAGS: TAGS,
			ALLOWED_ATTR: ATTRS,
			FORBID_TAGS: FORBIDDEN,
			ALLOW_DATA_ATTR: false,
			ALLOW_ARIA_ATTR: false,
			ALLOW_UNKNOWN_PROTOCOLS: false,
			ALLOWED_URI_REGEXP: /^(?:https?:|mailto:|data:image\/(?:jpeg|png|gif|webp);base64,)/i,
			KEEP_CONTENT: true,
			WHOLE_DOCUMENT: false,
			RETURN_DOM: false,
			RETURN_DOM_FRAGMENT: false
		});
	} finally {
		activeProxy = null;
	}
}

/** Return the policy of the frame document. The proxy host is present only after consent. */
export function framePolicy(proxyOrigin: string | null): string {
	const proxy = checkedProxy(proxyOrigin);
	return `default-src 'none'; img-src data:${proxy ? ` ${proxy}` : ''}; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'`;
}

/** Return the complete document for the srcdoc attribute of the sandboxed frame. */
export function frameDocument(html: string, css: string, proxyOrigin: string | null): string {
	const body = purify(html, proxyOrigin);
	// A second guard for the style sheet text. The backend already removed these characters.
	const sheet = css.replace(/[<\\]/g, '');
	return (
		'<!doctype html><html><head><meta charset="utf-8">' +
		`<meta http-equiv="Content-Security-Policy" content="${framePolicy(proxyOrigin)}">` +
		'<meta name="referrer" content="no-referrer">' +
		`<style>${BASE_CSS}</style><style>${sheet}</style></head><body>${body}</body></html>`
	);
}
