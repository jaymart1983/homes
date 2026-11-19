// Frozen copy of lib/chat/richtext.ts (AIR-PLAN 3.2). Any stream can import it.
// Text of a chat message as safe tokens (subsystem-shared-chat.md 7.2 and 9.1).
// The view draws each token as a text node or as a fixed element. No token becomes HTML.
// Rules:
// - A Markdown image shows as its plain text. The app never loads an image from message text.
// - A URL becomes a link only when links.ts accepts it. Each other URL shows as plain text.
// - A Markdown link shows as its plain text, unless links.ts accepts its URL.
// - [[listing:12]] is a chip token. The view shows a chip only when the server put the record in the refs.
// - [[temp:4.5% year 1|explanation]] is a temporary or teaser rate (mortgage, owner 2026-11-18). The view shows
//   the text with a marker and the explanation on hover, focus or tap. Both parts stay plain text.
import { linkTarget, type EntityKind } from './links';

export type Inline =
	| { t: 'text'; text: string }
	| { t: 'code'; text: string }
	| { t: 'bold'; children: Inline[] }
	| { t: 'chip'; type: EntityKind; id: number; raw: string }
	| { t: 'link'; href: string; text: string; internal: boolean }
	| { t: 'temp'; text: string; tip: string };

export type Block =
	| { t: 'p'; inline: Inline[] }
	| { t: 'h'; inline: Inline[] }
	| { t: 'list'; ordered: boolean; items: Inline[][] }
	| { t: 'pre'; text: string };

// One pass over the text. Order of the alternatives: image, Markdown link, chip, code, bold, URL, temp rate.
const TOKEN_RE =
	/(!\[[^\]\n]*\]\([^)\n]*\))|(\[([^\]\n]+)\]\(([^)\s]+)\))|(\[\[(listing|place|event|area):(\d{1,15})\]\])|(`[^`\n]+`)|(\*\*([^*\n]+)\*\*)|(https?:\/\/[^\s<>"'`]+)|(\[\[temp:([^|\]\n]{1,40})\|([^\]\n]{1,400})\]\])/g;
const TRAILING = /[.,;:!?)\]}*]+$/;

function pushText(out: Inline[], text: string): void {
	if (!text) return;
	const last = out[out.length - 1];
	if (last && last.t === 'text') last.text += text;
	else out.push({ t: 'text', text });
}

/** Cut one line of text into inline tokens. */
export function parseInline(text: string, origin: string, inBold = false): Inline[] {
	const out: Inline[] = [];
	let at = 0;
	for (const m of text.matchAll(TOKEN_RE)) {
		const start = m.index ?? 0;
		pushText(out, text.slice(at, start));
		at = start + m[0].length;
		if (m[1]) {
			// A Markdown image. Show the source text.
			pushText(out, m[0]);
		} else if (m[2]) {
			const target = linkTarget(m[4], origin);
			if (target) out.push({ t: 'link', href: target.href, text: m[3], internal: target.internal });
			else pushText(out, m[0]);
		} else if (m[5]) {
			out.push({ t: 'chip', type: m[6] as EntityKind, id: Number(m[7]), raw: m[0] });
		} else if (m[8]) {
			out.push({ t: 'code', text: m[8].slice(1, -1) });
		} else if (m[9]) {
			if (inBold) pushText(out, m[0]);
			else out.push({ t: 'bold', children: parseInline(m[10], origin, true) });
		} else if (m[12]) {
			out.push({ t: 'temp', text: m[13], tip: m[14] });
		} else if (m[11]) {
			const tail = TRAILING.exec(m[11])?.[0] ?? '';
			const raw = tail ? m[11].slice(0, -tail.length) : m[11];
			const target = linkTarget(raw, origin);
			if (target) {
				out.push({ t: 'link', href: target.href, text: raw, internal: target.internal });
				pushText(out, tail);
			} else pushText(out, m[11]);
		}
	}
	pushText(out, text.slice(at));
	return out;
}

const HEADING_RE = /^#{1,6}\s+(.*)$/;
const BULLET_RE = /^\s{0,6}[-*+]\s+(.*)$/;
const NUMBER_RE = /^\s{0,6}\d{1,3}[.)]\s+(.*)$/;

/** Cut a message text into blocks: paragraphs, headings, lists and code blocks. */
export function parseBlocks(text: string, origin: string): Block[] {
	const blocks: Block[] = [];
	let para: string[] = [];
	let pre: string[] | null = null;
	const endPara = () => {
		if (para.length) blocks.push({ t: 'p', inline: parseInline(para.join('\n'), origin) });
		para = [];
	};
	for (const line of text.replace(/\r\n?/g, '\n').split('\n')) {
		if (pre !== null) {
			if (line.trimStart().startsWith('```')) {
				blocks.push({ t: 'pre', text: pre.join('\n') });
				pre = null;
			} else pre.push(line);
			continue;
		}
		if (line.trimStart().startsWith('```')) {
			endPara();
			pre = [];
			continue;
		}
		if (!line.trim()) {
			endPara();
			continue;
		}
		const heading = HEADING_RE.exec(line);
		const bullet = BULLET_RE.exec(line);
		const number = bullet ? null : NUMBER_RE.exec(line);
		if (heading) {
			endPara();
			blocks.push({ t: 'h', inline: parseInline(heading[1], origin) });
		} else if (bullet || number) {
			endPara();
			const ordered = !bullet;
			const item = parseInline((bullet ?? number)![1], origin);
			const last = blocks[blocks.length - 1];
			if (last && last.t === 'list' && last.ordered === ordered) last.items.push(item);
			else blocks.push({ t: 'list', ordered, items: [item] });
		} else para.push(line);
	}
	// A reply in progress can have an open code block. Show its text.
	if (pre !== null) blocks.push({ t: 'pre', text: pre.join('\n') });
	endPara();
	return blocks;
}
