<!--
	Plan > Threads > one thread (subsystem-shared-chat.md 7.2, work package CH-8).
	- Messages with the author name. AI messages have the label "Scout" and the model.
	- Composer: text, the @scout mention with autocomplete, Ask Scout next to Send, a Think harder switch.
	- While the AI writes: the text arrives through chat.delta events, in order, and a Stop button shows.
	- Record chips open the map. Show on map shows each chip of the thread as one map layer.
	- Proposal cards, live job cards and result messages. Pin on each message. "Seen by" under the last read message.
	Live updates: GET /api/events?thread=<id> (CH-3). After each "ready" event the page loads what it missed.
	Message text is data. RichText draws it as text tokens. A model image and an unknown URL show as text.
-->
<script lang="ts">
	import { onDestroy, tick, untrack } from 'svelte';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { ApiError, errorText } from '../../../../lib/api';
	import { chatApi } from '../../../../lib/chat/api';
	import { openEvents, type EventLink, type EventName, type LinkState } from '../../../../lib/chat/events';
	import MessageItem from '../../../../lib/chat/MessageItem.svelte';
	import PinSheet from '../../../../lib/chat/PinSheet.svelte';
	import RefChip from '../../../../lib/chat/RefChip.svelte';
	import { addDelta, align, completeMention, hasGap, mentionPrefix, newStream, seenBy, upsert, upsertMark, type StreamBuf } from '../../../../lib/chat/stream';
	import type { AiMode, Chip, DeltaEvent, JobCard, Message, ReadMark, Thread } from '../../../../lib/chat/types';
	import { parseId } from '../../../../lib/links/deeplink';
	import Info from '../../../../lib/plan/Info.svelte';
	import { session } from '../../../../lib/session.svelte';

	const READ_MIN_MS = 2000;
	const GAP_WAIT_MS = 1500;
	const AWAIT_AI_MS = 120_000;
	const BODY_MAX = 8000;

	let threadId = $derived(parseId(page.params.id));
	let viewerId = $derived(session.user?.id ?? 0);

	let thread = $state<Thread | null>(null);
	let messages = $state<Message[]>([]);
	let hasMore = $state(false);
	let marks = $state<ReadMark[]>([]);
	let streams = $state<Record<number, StreamBuf>>({});
	let jobCards = $state<Record<number, JobCard>>({});
	let chips = $state<Chip[]>([]);
	let loading = $state(true);
	let notFound = $state(false);
	let error = $state('');
	let linkState = $state<LinkState>('connecting');
	let awaitingAi = $state(false);
	let busyCard = $state<number | null>(null);
	let pinning = $state<Message | null>(null);
	let notice = $state('');
	let showMap = $state(false);
	let stopping = $state(false);

	let text = $state('');
	let thinkHarder = $state(false);
	let sending = $state(false);
	let caret = $state(0);
	let input = $state<HTMLTextAreaElement | null>(null);
	let endMark = $state<HTMLDivElement | null>(null);
	let bottomMark = $state<HTMLDivElement | null>(null);

	let link: EventLink | null = null;
	let active = 0;
	let syncing = false;
	let syncAgain = false;
	let gapTimer: ReturnType<typeof setTimeout> | null = null;
	let readTimer: ReturnType<typeof setTimeout> | null = null;
	let awaitTimer: ReturnType<typeof setTimeout> | null = null;
	let noticeTimer: ReturnType<typeof setTimeout> | null = null;
	let readSentAt = 0;
	let readSentId = 0;
	let atBottom = true;
	let readyCount = 0;
	let observer: IntersectionObserver | null = null;

	let streamingMsg = $derived(messages.findLast((m) => m.author_kind === 'ai' && m.kind === 'text' && m.state === 'streaming') ?? null);
	let seen = $derived(seenBy(messages.map((m) => m.message_id), marks, viewerId));
	let slugs = $derived(Object.fromEntries(chips.filter((c) => c.slug).map((c) => [`${c.entity_type}:${c.entity_id}`, c.slug as string])));
	let readOnly = $derived(!thread || thread.kind !== 'chat' || thread.archived);
	let mention = $derived(mentionPrefix(text, caret));
	let canSend = $derived(!!text.trim() && !sending && !readOnly && text.length <= BODY_MAX);
	let ThreadMap = $state<typeof import('../../../../lib/chat/ThreadMap.svelte').default | null>(null);

	function liveBody(m: Message): string | null {
		const buf = streams[m.message_id];
		return m.state === 'streaming' && buf && buf.nextSeq !== null ? buf.body : null;
	}

	function say(textValue: string) {
		notice = textValue;
		if (noticeTimer) clearTimeout(noticeTimer);
		noticeTimer = setTimeout(() => (notice = ''), 4000);
	}

	// Load and live updates -----------------------------------------------------------------------

	function reset() {
		thread = null;
		messages = [];
		hasMore = false;
		marks = [];
		streams = {};
		jobCards = {};
		chips = [];
		loading = true;
		notFound = false;
		error = '';
		awaitingAi = false;
		pinning = null;
		showMap = false;
		readSentId = 0;
		readyCount = 0;
		atBottom = true;
	}

	async function loadAll(id: number, run: number) {
		try {
			const [t, page1] = await Promise.all([chatApi.thread(id), chatApi.messages(id)]);
			if (run !== active) return;
			thread = t.thread;
			marks = t.thread.read_marks;
			messages = page1.messages;
			hasMore = page1.has_more;
			notFound = false;
			error = '';
			for (const m of page1.messages) if (m.kind === 'job_status') loadJobCard(m);
			loadChips();
			await syncStreams();
			scrollDown(true);
			scheduleRead();
		} catch (err) {
			if (run !== active) return;
			if (err instanceof ApiError && err.status === 404) notFound = true;
			else error = errorText(err);
		} finally {
			if (run === active) loading = false;
		}
	}

	/** Load the messages after the last known message. The page calls this after the stream connects again. */
	async function catchUp(id: number, run: number) {
		try {
			let more = true;
			while (more && run === active) {
				const last = messages.length ? messages[messages.length - 1].message_id : 0;
				const res = await chatApi.messages(id, { after_id: last });
				if (run !== active) return;
				for (const m of res.messages) applyMessage(m);
				more = res.has_more && res.messages.length > 0;
			}
			const t = await chatApi.thread(id);
			if (run !== active) return;
			thread = t.thread;
			for (const mark of t.thread.read_marks) marks = upsertMark(marks, mark);
		} catch {
			// The next "ready" event tries again.
		}
	}

	function loadChips() {
		const id = threadId;
		const run = active;
		if (id === null) return;
		chatApi
			.chips(id)
			.then((r) => {
				if (run === active) chips = r.chips;
			})
			.catch(() => {});
	}

	function loadJobCard(m: Message) {
		const run = active;
		chatApi
			.jobCard(m.thread_id, m.message_id)
			.then((r) => {
				if (run === active) jobCards[m.message_id] = r.card;
			})
			.catch(() => {});
	}

	/** Get the text and the next delta number of each reply in progress. One request runs at a time. */
	async function syncStreams() {
		const id = threadId;
		const run = active;
		if (id === null) return;
		if (syncing) {
			syncAgain = true;
			return;
		}
		syncing = true;
		try {
			const res = await chatApi.streaming(id);
			if (run !== active) return;
			for (const r of res.replies) streams[r.message_id] = align(streams[r.message_id] ?? newStream(), r.body, r.next_seq);
			if (res.replies.some((r) => !messages.some((m) => m.message_id === r.message_id))) catchUp(id, run);
			scrollDown();
		} catch {
			// A later delta asks again.
		} finally {
			syncing = false;
			if (syncAgain && run === active) {
				syncAgain = false;
				syncStreams();
			}
		}
	}

	function applyMessage(m: Message) {
		const known = messages.find((x) => x.message_id === m.message_id);
		// A stopped or finished reply never goes back to streaming through an old event.
		if (known && known.state !== 'streaming' && known.state !== 'pending' && m.state === 'streaming') return;
		messages = upsert(messages, m);
		if (m.state === 'streaming' && m.author_kind === 'ai') {
			if (!streams[m.message_id] || streams[m.message_id].nextSeq === null) syncStreams();
		} else if (streams[m.message_id]) {
			delete streams[m.message_id];
		}
		if (m.author_kind !== 'person') setAwaiting(false);
		if (m.kind === 'job_status') loadJobCard(m);
		if (!known && m.refs.length) loadChips();
		scrollDown();
		scheduleRead();
	}

	function onDelta(d: DeltaEvent) {
		const known = messages.find((x) => x.message_id === d.message_id);
		if (known && known.state !== 'streaming') return;
		const buf = addDelta(streams[d.message_id] ?? newStream(), d.seq, d.text);
		streams[d.message_id] = buf;
		setAwaiting(false);
		if (buf.nextSeq === null) syncStreams();
		else if (hasGap(buf) && !gapTimer) {
			gapTimer = setTimeout(() => {
				gapTimer = null;
				if (Object.values(streams).some(hasGap)) syncStreams();
			}, GAP_WAIT_MS);
		}
		scrollDown();
	}

	function onEvent(id: number, run: number, name: EventName, data: Record<string, unknown>) {
		if (run !== active) return;
		if (name === 'ready') {
			if (readyCount++ > 0) catchUp(id, run);
			syncStreams();
			return;
		}
		if (name === 'chat.resync') {
			loadAll(id, run);
			return;
		}
		if (data.thread_id !== id) return;
		if (name === 'chat.delta') onDelta(data as unknown as DeltaEvent);
		else if (name === 'chat.read') marks = upsertMark(marks, data as unknown as ReadMark);
		else if (name === 'chat.message' || name === 'chat.done' || name === 'chat.job') {
			const m = data.message as Message | undefined;
			if (m && typeof m.message_id === 'number') applyMessage(m);
			if (name === 'chat.done' && m?.refs.length) loadChips();
		}
	}

	function start(id: number) {
		const run = ++active;
		reset();
		loadAll(id, run);
		link = openEvents(id, {
			onevent: (name, data) => onEvent(id, run, name, data),
			onstate: (s) => {
				if (run === active) linkState = s;
			}
		});
	}

	function stop() {
		active++;
		link?.close();
		link = null;
		for (const t of [gapTimer, readTimer, awaitTimer]) if (t) clearTimeout(t);
		gapTimer = readTimer = awaitTimer = null;
	}

	$effect(() => {
		const id = threadId;
		if (id === null || !viewerId) return;
		untrack(() => start(id));
		return () => stop();
	});

	$effect(() => {
		const el = bottomMark;
		if (!el) return;
		observer = new IntersectionObserver((entries) => (atBottom = entries[entries.length - 1].isIntersecting), { rootMargin: '0px 0px 160px 0px' });
		observer.observe(el);
		return () => observer?.disconnect();
	});

	onDestroy(() => {
		if (noticeTimer) clearTimeout(noticeTimer);
	});

	function scrollDown(force = false) {
		if (!force && !atBottom) return;
		tick().then(() => endMark?.scrollIntoView({ block: 'end' }));
	}

	// Read marks ("Seen by") ----------------------------------------------------------------------

	function scheduleRead() {
		if (readTimer || document.visibilityState !== 'visible' || !thread) return;
		const wait = Math.max(0, READ_MIN_MS - (Date.now() - readSentAt));
		readTimer = setTimeout(sendRead, wait);
	}

	async function sendRead() {
		readTimer = null;
		const id = threadId;
		const run = active;
		const last = messages.length ? messages[messages.length - 1].message_id : 0;
		const mine = marks.find((m) => m.user_id === viewerId)?.last_read_id ?? 0;
		if (id === null || document.visibilityState !== 'visible' || last <= Math.max(mine, readSentId)) return;
		readSentAt = Date.now();
		readSentId = last;
		try {
			const res = await chatApi.read(id, last);
			if (run === active) marks = upsertMark(marks, res.read);
		} catch {
			readSentId = 0;
		}
	}

	// Composer -------------------------------------------------------------------------------------

	function setAwaiting(value: boolean) {
		awaitingAi = value;
		if (awaitTimer) clearTimeout(awaitTimer);
		awaitTimer = value ? setTimeout(() => (awaitingAi = false), AWAIT_AI_MS) : null;
	}

	function trackCaret() {
		caret = input?.selectionStart ?? text.length;
	}

	async function pickMention() {
		const done = completeMention(text, caret);
		text = done.text;
		caret = done.caret;
		await tick();
		input?.focus();
		input?.setSelectionRange(done.caret, done.caret);
	}

	function onKey(e: KeyboardEvent) {
		if (mention !== null && (e.key === 'Tab' || e.key === 'Enter')) {
			e.preventDefault();
			pickMention();
			return;
		}
		if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && window.matchMedia('(hover: hover)').matches) {
			e.preventDefault();
			send(false);
		}
	}

	async function send(askScout: boolean) {
		const id = threadId;
		const body = text.trim();
		if (id === null || !body || sending || readOnly) return;
		sending = true;
		error = '';
		try {
			const res = await chatApi.post(id, { body, ask_scout: askScout, think_harder: thinkHarder, client_msg_id: crypto.randomUUID() });
			text = '';
			caret = 0;
			thinkHarder = false;
			applyMessage(res.message);
			if (res.ai_turn.queued) setAwaiting(true);
			scrollDown(true);
		} catch (err) {
			error = errorText(err);
		} finally {
			sending = false;
		}
	}

	async function stopReply() {
		const m = streamingMsg;
		if (!m || stopping) return;
		stopping = true;
		try {
			const res = await chatApi.stop(m.thread_id, m.message_id);
			// Keep the text that the page shows until the worker writes the final text (chat.done).
			const shown = liveBody(m);
			delete streams[m.message_id];
			messages = upsert(messages, shown !== null && shown.length > res.message.body.length ? { ...res.message, body: shown } : res.message);
		} catch (err) {
			error = errorText(err);
		} finally {
			stopping = false;
		}
	}

	// Message actions ------------------------------------------------------------------------------

	async function editMessage(m: Message, body: string): Promise<boolean> {
		try {
			const res = await chatApi.edit(m.thread_id, m.message_id, body);
			messages = upsert(messages, res.message);
			return true;
		} catch (err) {
			error = errorText(err);
			return false;
		}
	}

	async function hideMessage(m: Message) {
		if (!confirm('Hide this message?')) return;
		try {
			const res = await chatApi.hide(m.thread_id, m.message_id);
			messages = upsert(messages, res.message);
			loadChips();
		} catch (err) {
			error = errorText(err);
		}
	}

	async function reloadMessage(m: Message) {
		const res = await chatApi.messages(m.thread_id, { after_id: m.message_id - 1 });
		for (const x of res.messages) applyMessage(x);
	}

	async function tapCard(m: Message, button: string) {
		if (!m.proposal || busyCard !== null) return;
		busyCard = m.message_id;
		error = '';
		try {
			await chatApi.tapCard(m.thread_id, m.message_id, m.proposal.tool, button);
		} catch (err) {
			error = errorText(err);
		}
		try {
			// The event stream sends the new card state too. This read covers a stream that connects again now.
			await reloadMessage(m);
		} catch {
			// The event stream gives the state.
		} finally {
			busyCard = null;
		}
	}

	async function tapJob(m: Message, button: 'cancel' | 'retry') {
		if (busyCard !== null) return;
		busyCard = m.message_id;
		error = '';
		try {
			await chatApi.tapJob(m.thread_id, m.message_id, button);
		} catch (err) {
			error = errorText(err);
		}
		try {
			await reloadMessage(m);
		} catch {
			// The event stream gives the state.
		} finally {
			busyCard = null;
		}
	}

	async function loadEarlier() {
		const id = threadId;
		if (id === null || !messages.length) return;
		try {
			const res = await chatApi.messages(id, { before_id: messages[0].message_id });
			for (const m of res.messages) messages = upsert(messages, m);
			hasMore = res.has_more;
			for (const m of res.messages) if (m.kind === 'job_status') loadJobCard(m);
		} catch (err) {
			error = errorText(err);
		}
	}

	// Thread settings ------------------------------------------------------------------------------

	async function setMode(e: Event) {
		const id = threadId;
		const mode = (e.currentTarget as HTMLSelectElement).value as AiMode;
		if (id === null) return;
		try {
			thread = (await chatApi.update(id, { ai_mode: mode })).thread;
		} catch (err) {
			error = errorText(err);
		}
	}

	async function setArchived(value: boolean) {
		const id = threadId;
		if (id === null) return;
		try {
			thread = (await chatApi.update(id, { archived: value })).thread;
		} catch (err) {
			error = errorText(err);
		}
	}

	async function toggleMap() {
		showMap = !showMap;
		if (showMap) {
			loadChips();
			if (!ThreadMap) ThreadMap = (await import('../../../../lib/chat/ThreadMap.svelte')).default;
		}
	}
</script>

<svelte:head><title>{thread?.title ?? 'Thread'} · Scout Guide</title></svelte:head>
<svelte:document onvisibilitychange={scheduleRead} />

<main class="thread" data-testid="thread-page">
	<header>
		<a class="back" href={resolve('/plan/threads')} aria-label="Threads">‹ Threads</a>
		{#if thread}
			<div class="title-row">
				<h1 data-testid="thread-title">{thread.title}</h1>
				<Info text="Scout AI reads this thread when you ask it. Write @scout or tap Ask Scout." />
			</div>
			<div class="tools">
				{#if thread.subject}<RefChip type={thread.subject.entity_type} id={thread.subject.entity_id} name={thread.subject.name} slug={slugs[`${thread.subject.entity_type}:${thread.subject.entity_id}`] ?? null} />{/if}
				{#if thread.kind === 'chat'}
					<label class="mode">
						<span>Scout answers</span>
						<select value={thread.ai_mode} onchange={setMode} disabled={thread.archived} data-testid="ai-mode">
							<option value="mention">When asked</option>
							<option value="every">Each message</option>
							<option value="off">Never</option>
						</select>
					</label>
				{/if}
				<button onclick={toggleMap} disabled={!chips.length} aria-expanded={showMap} data-testid="show-on-map">{showMap ? 'Hide map' : 'Show on map'}</button>
				{#if thread.kind === 'chat'}
					<button onclick={() => setArchived(!thread?.archived)} data-testid="archive">{thread.archived ? 'Restore' : 'Archive'}</button>
				{/if}
			</div>
		{/if}
	</header>

	{#if showMap}
		<section class="map-panel" aria-label="Records on the map" data-testid="map-panel">
			{#if ThreadMap}<ThreadMap {chips} />{:else}<p class="muted">Loading…</p>{/if}
		</section>
	{/if}

	{#if loading}
		<p class="muted pad">Loading…</p>
	{:else if notFound || threadId === null}
		<p class="pad" data-testid="thread-missing">This thread does not exist.</p>
	{:else}
		{#if hasMore}<button class="earlier" onclick={loadEarlier} data-testid="load-earlier">Earlier messages</button>{/if}
		<ol class="messages" data-testid="messages" aria-live="polite">
			{#each messages as m (m.message_id)}
				<MessageItem
					message={m}
					{viewerId}
					liveBody={liveBody(m)}
					seen={seen.get(m.message_id) ?? []}
					{slugs}
					jobCard={jobCards[m.message_id] ?? null}
					busy={busyCard === m.message_id}
					{readOnly}
					onpin={(x) => (pinning = x)}
					onedit={editMessage}
					onhide={hideMessage}
					oncard={tapCard}
					onjob={tapJob}
				/>
			{/each}
		</ol>
		{#if awaitingAi && !streamingMsg}<p class="thinking" data-testid="thinking">Scout is thinking…</p>{/if}
		<div bind:this={bottomMark} class="mark"></div>
	{/if}

	{#if thread && !notFound}
		<div class="composer" data-testid="composer">
			{#if error}<p class="error" role="alert" data-testid="thread-error">{error}</p>{/if}
			{#if notice}<p class="notice" role="status">{notice}</p>{/if}
			{#if linkState === 'waiting'}<p class="notice" role="status" data-testid="offline">No live updates. The app tries again.</p>{/if}
			{#if readOnly}
				<p class="muted" data-testid="read-only">{thread.archived ? 'Archived' : 'Read only'}</p>
			{:else}
				{#if streamingMsg}
					<button class="stop" onclick={stopReply} disabled={stopping} data-testid="stop">Stop</button>
				{/if}
				{#if mention !== null}
					<button class="suggest" onclick={pickMention} data-testid="mention-suggest">@scout</button>
				{/if}
				<textarea
					bind:this={input}
					bind:value={text}
					rows="2"
					maxlength={BODY_MAX}
					placeholder="Message"
					aria-label="Message"
					oninput={trackCaret}
					onkeyup={trackCaret}
					onclick={trackCaret}
					onkeydown={onKey}
					data-testid="composer-text"
				></textarea>
				<div class="send-row">
					<label class="switch" title="Scout thinks longer about the next question.">
						<input type="checkbox" bind:checked={thinkHarder} disabled={thread.ai_mode === 'off'} data-testid="think-harder" />
						<span>Think harder</span>
					</label>
					<span class="grow"></span>
					<button onclick={() => send(true)} disabled={!canSend || thread.ai_mode === 'off'} data-testid="ask-scout">Ask Scout</button>
					<button class="primary" onclick={() => send(false)} disabled={!canSend} data-testid="send">Send</button>
				</div>
			{/if}
		</div>
	{/if}
	<div bind:this={endMark} class="mark"></div>
</main>

{#if pinning}
	<PinSheet
		message={pinning}
		onclose={() => (pinning = null)}
		onsaved={() => {
			pinning = null;
			say('Pinned to the Scouting plan.');
		}}
	/>
{/if}

<style>
	.thread {
		max-width: 760px;
		margin: 0 auto;
		padding: 8px 16px 0;
		min-height: calc(100% - 60px);
		display: flex;
		flex-direction: column;
	}
	header {
		margin-bottom: 8px;
	}
	.back {
		display: inline-flex;
		align-items: center;
		min-height: var(--touch);
		color: var(--accent);
		text-decoration: none;
	}
	.title-row {
		display: flex;
		align-items: center;
		gap: 8px;
		min-width: 0;
	}
	h1 {
		font-size: 1.25rem;
		margin: 0;
		min-width: 0;
		overflow-wrap: anywhere;
	}
	.tools {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 8px;
		margin-top: 8px;
	}
	.tools button {
		font-size: 0.9rem;
		padding: 0 12px;
	}
	.mode {
		display: inline-flex;
		align-items: center;
		gap: 6px;
		margin: 0;
		font-size: 0.85rem;
	}
	.mode select {
		width: auto;
	}
	.map-panel {
		margin-bottom: 12px;
	}
	.messages {
		list-style: none;
		padding: 0;
		margin: 8px 0 0;
		flex: 1;
		min-width: 0;
	}
	.earlier {
		align-self: center;
		font-size: 0.9rem;
	}
	.pad {
		padding: 16px 0;
	}
	.thinking {
		color: var(--text-2);
		font-style: italic;
		margin: 0 0 12px;
	}
	.mark {
		height: 1px;
	}
	.composer {
		position: sticky;
		bottom: 0;
		margin-top: auto;
		background: var(--bg);
		border-top: 1px solid var(--border);
		padding: 8px 0 calc(8px + var(--safe-bottom));
		display: flex;
		flex-direction: column;
		gap: 6px;
	}
	@media (max-width: 799px) {
		.composer {
			padding-bottom: 8px;
		}
	}
	.composer textarea {
		width: 100%;
		min-height: var(--touch);
		resize: vertical;
		border: 1px solid var(--border);
		border-radius: var(--radius);
		padding: 10px 12px;
		background: var(--surface);
	}
	.send-row {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 8px;
	}
	.grow {
		flex: 1;
	}
	.switch {
		display: inline-flex;
		align-items: center;
		gap: 6px;
		margin: 0;
		min-height: var(--touch);
		color: var(--text);
	}
	.switch input {
		width: 20px;
		min-height: 20px;
	}
	.stop {
		align-self: center;
		border-color: var(--danger);
		color: var(--danger);
	}
	.suggest {
		align-self: flex-start;
		border-radius: 999px;
		border-color: var(--accent);
		color: var(--accent);
		min-height: 36px;
	}
	.error {
		color: var(--danger);
		margin: 0;
	}
	.notice {
		margin: 0;
		font-size: 0.9rem;
		color: var(--text-2);
	}
</style>
