<!-- Compose screen (design subsystem-mail.md section 9.1, work package M7b). Plain text only (release 1).

     Rules:
     - The backend sets the sender, the Message-ID and the reply headers. The screen sends recipients, subject,
       text and attachment IDs only.
     - The draft is saved a short time after each change. Each save gives a new draft ID, so the page address
       gets the new ID. A page reload reads the draft from the mail server.
     - One save runs at a time. A save always replaces the newest saved draft.
     - Each save answer gives the blob IDs of the stored attachments. The next save sends these IDs.
       The mail server can remove the blob of an upload and the blobs of a removed draft.
     - A failed save runs again after a wait time. A move to another screen waits for the save.
     - "Send" saves the draft and then sends it. A second click during this time does nothing.
       The backend also sends a draft one time only.
     - The screen stores no mail data in the browser storage.
     - Each mail value is text. No value is parsed as HTML. -->
<script lang="ts">
	import { onDestroy, onMount, tick } from 'svelte';
	import { beforeNavigate, goto, replaceState } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { ApiError, errorText } from '../api';
	import { deleteDraft, getComposeLimits, getDraft, getMailboxes, getThread, saveDraft, sendDraft, uploadFile } from './api';
	import { composeQuery, DEFAULT_LIMITS, formatRecipients, oneLine, parseRecipients, prefill, recipientError, uploadName, uploadType, type ComposeTarget } from './compose';
	import { sizeText, viewQuery, type MailView } from './text';
	import type { ComposeLimits, DraftAttachment, DraftBody, DraftSaved, ReplyRef } from './types';

	let { target, view }: { target: ComposeTarget; view: MailView } = $props();

	const SAVE_DELAY_MS = 1200;
	const SAVE_MAX_WAIT_MS = 8000;
	// Wait times before a failed save runs again. The last value repeats.
	const RETRY_WAITS_MS = [5000, 15000, 30000];

	interface Item {
		key: number;
		name: string;
		type: string;
		size: number;
		blobId: string | null;
		part: number;
		error: string;
	}

	let limits = $state<ComposeLimits>(DEFAULT_LIMITS);
	let ready = $state(false);
	let loadError = $state('');
	let draftsBox = $state<string | null>(null);
	let ownAddress = $state<string | null>(null);

	let to = $state('');
	let cc = $state('');
	let bcc = $state('');
	let subject = $state('');
	let body = $state('');
	let items = $state<Item[]>([]);
	let showCc = $state(false);
	let sourceNote = $state('');

	let draftId = $state<string | null>(null);
	let saveState = $state<'none' | 'dirty' | 'saving' | 'saved' | 'failed'>('none');
	let error = $state('');
	let fileError = $state('');
	// The mail server does not have the draft of the page address. A save cannot replace it.
	let lost = $state(false);
	// The saved draft was gone, and the screen saved the text as a new draft.
	let copied = $state(false);
	// The draft is in the send step. It cannot change.
	let locked = $state(false);
	let sending = $state(false);
	let sent = $state(false);

	// Values with no effect on the view.
	let reply: ReplyRef | null = null;
	let dirty = false;
	let inflight: Promise<boolean> | null = null;
	let timer: ReturnType<typeof setTimeout> | null = null;
	let retryTimer: ReturnType<typeof setTimeout> | null = null;
	let retries = 0;
	// A move to another screen that the screen permits with no save.
	let passMove = false;
	let firstDirtyAt = 0;
	let alive = true;
	let nextKey = 1;
	let sendBusy = false;
	const aborts: Record<number, () => void> = {};
	let fileInput = $state<HTMLInputElement | null>(null);
	let bodyInput = $state<HTMLTextAreaElement | null>(null);

	const back = $derived(`${resolve('/mail')}${viewQuery(view)}`);
	const uploading = $derived(items.some((i) => i.blobId === null && !i.error));
	const totalBytes = $derived(items.reduce((sum, i) => sum + (i.error ? 0 : i.size), 0));
	const frozen = $derived(locked || sending || sent);
	const statusText = $derived.by(() => {
		if (locked) return 'In the send step';
		if (sending) return 'Sending…';
		if (uploading) return 'Uploading…';
		if (saveState === 'saving') return 'Saving…';
		if (saveState === 'saved') return 'Saved';
		if (saveState === 'failed') return 'Not saved';
		return '';
	});

	function mib(bytes: number): string {
		return `${Math.floor(bytes / (1024 * 1024))} MiB`;
	}

	// ---------------------------------------------------------------- load

	async function load() {
		// The limits and the own address are not necessary for the first view.
		getComposeLimits()
			.then((l) => {
				if (alive && l && typeof l.max_attachments_bytes === 'number') limits = { ...DEFAULT_LIMITS, ...l };
			})
			.catch(() => {});
		const boxes = getMailboxes()
			.then((b) => {
				if (!alive) return null;
				ownAddress = b.own?.address ?? null;
				draftsBox = b.own?.mailboxes?.find((m) => m.role === 'drafts')?.id ?? null;
				return b;
			})
			.catch(() => null);
		try {
			if (target.draft) {
				const d = await getDraft(target.draft);
				if (!alive) return;
				draftId = d.draft_id;
				to = formatRecipients(d.to);
				cc = formatRecipients(d.cc);
				bcc = formatRecipients(d.bcc);
				showCc = cc !== '' || bcc !== '';
				subject = d.subject ?? '';
				body = d.body_text ?? '';
				items = (d.attachments ?? []).map((a) => ({ key: nextKey++, name: uploadName(a.name), type: uploadType(a.type), size: typeof a.size === 'number' ? a.size : 0, blobId: a.blob_id, part: 1, error: '' }));
				locked = d.send_state === 'sending' || d.send_state === 'sent';
				saveState = 'saved';
			} else if (target.mode !== 'new' && target.thread && target.msg) {
				const [thread] = await Promise.all([getThread(view.account, target.thread), boxes]);
				if (!alive) return;
				const source = thread.messages.find((m) => m.id === target.msg);
				if (!source) throw new ApiError(404, 'The message does not exist in this account.');
				const first = prefill(target.mode, source, ownAddress, limits);
				to = first.to;
				cc = first.cc;
				showCc = cc !== '';
				subject = first.subject;
				body = first.body;
				if (target.mode !== 'forward') reply = { account: view.account, email_id: source.id };
				else if (source.attachments.length) sourceNote = 'The attachments of the forwarded message are not included.';
			}
			ready = true;
			// A reply starts with the cursor above the quoted text.
			await tick();
			if (alive && bodyInput && target.mode !== 'new' && !target.draft) bodyInput.setSelectionRange(0, 0);
		} catch (err) {
			if (!alive) return;
			if (target.draft && err instanceof ApiError && err.status === 404) {
				await boxes;
				loadError = 'This draft does not exist. It was sent or deleted, or a newer copy is in Drafts.';
			} else loadError = errorText(err);
		}
	}

	// ---------------------------------------------------------------- save

	function isEmpty(): boolean {
		return !to.trim() && !cc.trim() && !bcc.trim() && !subject.trim() && !body.trim() && !items.some((i) => i.blobId);
	}

	function payload(files: Item[]): DraftBody {
		const p: DraftBody = {
			// A part that is not a full address yet is not saved. The send step refuses it with a clear text.
			to: parseRecipients(to).list,
			cc: parseRecipients(cc).list,
			bcc: parseRecipients(bcc).list,
			subject: oneLine(subject).slice(0, limits.max_subject_chars),
			body,
			attachments: files.map((i) => ({ blob_id: i.blobId as string, name: i.name, type: i.type }))
		};
		if (draftId) p.replace_id = draftId;
		// The backend reads the reply headers from the source message on the first save. Each later save keeps them.
		else if (reply) p.reply = reply;
		return p;
	}

	function showAddress(id: string) {
		if (!alive) return;
		try {
			// The path comes from resolve(). The query names the draft and the view to go back to.
			// eslint-disable-next-line svelte/no-navigation-without-resolve
			void Promise.resolve(replaceState(`${resolve('/mail/compose')}${composeQuery(view, { draft: id })}`, {})).catch(() => {});
		} catch {
			// The router is not ready. The next save sets the address.
		}
	}

	/** Give each sent item the blob ID of its stored part. An item that finished an upload during the save keeps its ID. */
	function takeStoredIds(sentKeys: number[], stored: DraftAttachment[] | undefined) {
		// The stored list has the order of the request. If the lists do not agree, change nothing.
		if (!Array.isArray(stored) || stored.length !== sentKeys.length) return;
		const pairs: [Item, string][] = [];
		for (let n = 0; n < sentKeys.length; n++) {
			const item = items.find((i) => i.key === sentKeys[n]);
			const part = stored[n];
			if (!part || typeof part.blob_id !== 'string' || !part.blob_id) return;
			if (item && typeof part.size === 'number' && item.size && part.size !== item.size) return;
			if (item) pairs.push([item, part.blob_id]);
		}
		for (const [item, id] of pairs) item.blobId = id;
	}

	function stopRetry() {
		if (retryTimer) clearTimeout(retryTimer);
		retryTimer = null;
	}

	/** Start one more save after a wait time. A save that the mail server refused does not run again. */
	function planRetry(err: unknown) {
		stopRetry();
		const status = err instanceof ApiError ? err.status : 0;
		if (status >= 400 && status < 500 && status !== 408 && status !== 429) return;
		const wait = RETRY_WAITS_MS[Math.min(retries, RETRY_WAITS_MS.length - 1)];
		retries += 1;
		retryTimer = setTimeout(() => {
			retryTimer = null;
			if (alive && dirty && !lost && !locked && !sent) void flush();
		}, wait);
	}

	async function saveOnce(): Promise<boolean> {
		if (lost || locked || sent) return false;
		const size = new TextEncoder().encode(body).length;
		if (size > limits.max_body_bytes) {
			saveState = 'failed';
			error = `The message text is larger than ${mib(limits.max_body_bytes)}.`;
			return false;
		}
		const files = items.filter((i) => i.blobId && !i.error);
		const sentKeys = files.map((i) => i.key);
		const p = payload(files);
		dirty = false;
		firstDirtyAt = 0;
		saveState = 'saving';
		const done = (res: DraftSaved) => {
			draftId = res.draft_id;
			takeStoredIds(sentKeys, res.attachments);
			if (!dirty) saveState = 'saved';
			error = '';
			retries = 0;
			showAddress(res.draft_id);
		};
		try {
			done(await saveDraft(p));
			return true;
		} catch (err) {
			if (err instanceof ApiError && err.status === 409) {
				dirty = true;
				saveState = 'failed';
				locked = true;
				error = '';
			} else if (err instanceof ApiError && err.status === 404 && p.replace_id) {
				// The saved draft is gone. The screen has the newest text, and a new draft sends no mail.
				// So save one time as a new draft. The person then sees the note.
				const fresh: DraftBody = { ...p };
				delete fresh.replace_id;
				if (reply) fresh.reply = reply;
				try {
					done(await saveDraft(fresh));
					copied = true;
					return true;
				} catch (again) {
					dirty = true;
					saveState = 'failed';
					lost = true;
					// A refused attachment or a refused value needs an action of the person.
					error = again instanceof ApiError && [400, 413, 422].includes(again.status) ? errorText(again) : '';
				}
			} else {
				dirty = true;
				saveState = 'failed';
				error = `The draft is not saved. ${errorText(err)}`;
				planRetry(err);
			}
			return false;
		}
	}

	/** Save until the stored draft equals the screen. Return false when a save failed. */
	async function flush(): Promise<boolean> {
		if (timer) clearTimeout(timer);
		timer = null;
		stopRetry();
		for (;;) {
			if (inflight) {
				await inflight;
				continue;
			}
			if (!dirty) return saveState !== 'failed';
			inflight = saveOnce().finally(() => {
				inflight = null;
			});
			if (!(await inflight)) return false;
		}
	}

	function changed() {
		if (!ready || frozen) return;
		error = '';
		if (!draftId && isEmpty()) return;
		dirty = true;
		if (saveState !== 'saving') saveState = 'dirty';
		if (lost) return;
		const now = Date.now();
		if (!firstDirtyAt) firstDirtyAt = now;
		if (timer) clearTimeout(timer);
		// A person who types without a stop still gets a save after SAVE_MAX_WAIT_MS.
		const wait = Math.max(0, Math.min(SAVE_DELAY_MS, firstDirtyAt + SAVE_MAX_WAIT_MS - now));
		timer = setTimeout(() => void flush(), wait);
	}

	function saveAsNew() {
		lost = false;
		error = '';
		draftId = null;
		dirty = true;
		void flush();
	}

	// ---------------------------------------------------------------- attachments

	function addFiles(list: FileList | null) {
		fileError = '';
		if (!list || frozen) return;
		for (const file of Array.from(list)) {
			const name = uploadName(file.name);
			if (items.filter((i) => !i.error).length >= limits.max_attachments) {
				fileError = `A message can have ${limits.max_attachments} attachments at most.`;
				break;
			}
			if (file.size === 0) {
				fileError = `"${name}" is empty.`;
				continue;
			}
			const total = items.reduce((sum, i) => sum + (i.error ? 0 : i.size), 0);
			if (total + file.size > limits.max_attachments_bytes) {
				fileError = `"${name}" is too large. The attachments of one message can have ${mib(limits.max_attachments_bytes)} in total.`;
				continue;
			}
			const key = nextKey++;
			const type = uploadType(file.type);
			items.push({ key, name, type, size: file.size, blobId: null, part: 0, error: '' });
			const find = () => items.find((i) => i.key === key);
			const up = uploadFile(file, type, (part) => {
				const item = find();
				if (item) item.part = part;
			});
			aborts[key] = up.abort;
			up.done
				.then((res) => {
					const item = find();
					if (!item || !alive) return;
					item.blobId = res.blob_id;
					item.size = res.size;
					item.part = 1;
					// Save now. The mail server removes a file that no message uses.
					dirty = true;
					void flush();
				})
				.catch((err) => {
					const item = find();
					if (item) item.error = errorText(err);
				})
				.finally(() => {
					delete aborts[key];
				});
		}
		if (fileInput) fileInput.value = '';
	}

	function removeItem(key: number) {
		if (frozen) return;
		aborts[key]?.();
		const item = items.find((i) => i.key === key);
		items = items.filter((i) => i.key !== key);
		fileError = '';
		if (item?.blobId) changed();
	}

	// ---------------------------------------------------------------- send and discard

	async function send() {
		// sendBusy changes in the same task as the click. A second click finds it set.
		if (sendBusy || frozen || !ready) return;
		const problem = uploading ? 'Wait for the upload.' : recipientError({ to, cc, bcc }, limits.max_recipients);
		if (problem) {
			error = problem;
			return;
		}
		sendBusy = true;
		sending = true;
		error = '';
		try {
			// The draft gets its date at the save. Save immediately before the send.
			dirty = true;
			const copiedBefore = copied;
			copied = false;
			const ok = await flush();
			const madeCopy = copied;
			copied = copied || copiedBefore;
			if (!ok || !draftId) {
				if (lost && !error) error = 'The draft is not saved. Select "Save as new draft", then send.';
				return;
			}
			if (madeCopy) {
				// The earlier draft was possibly sent in another window. Do not send a copy without a second click.
				error = 'The saved draft was gone. It was possibly sent in another window. Select "Send" again to send this copy.';
				return;
			}
			await request(draftId);
		} finally {
			sending = false;
			sendBusy = false;
		}
	}

	/** Call the send route for a saved draft. */
	async function request(id: string) {
		try {
			const res = await sendDraft(id);
			if (res.status === 'sent') sent = true;
			else {
				// Another request has the send. The result comes later.
				locked = true;
				error = '';
			}
		} catch (err) {
			const status = err instanceof ApiError ? err.status : 0;
			if (status === 409) locked = true;
			// These answers come before the send step. No message left.
			else if ([400, 401, 403, 404, 413, 422, 429].includes(status)) error = errorText(err);
			else if (status >= 500) {
				// The backend answered. Its send record says if this draft is in the send step.
				let state: string | null = 'sending';
				try {
					state = (await getDraft(id)).send_state;
				} catch {
					// The state is not known. Keep the draft as it is.
				}
				if (state === 'sent') sent = true;
				else if (state === 'sending') {
					locked = true;
					error = `The result of the send is not known. ${errorText(err)}`;
				} else error = `The message was not sent. ${errorText(err)}`;
			} else {
				// No answer came. The request possibly reached the mail server. A change of the draft now can
				// make a second message. So the draft stays as it is. The message leaves one time only.
				locked = true;
				error = `The result of the send is not known. ${errorText(err)}`;
			}
		}
	}

	async function checkAgain() {
		if (sendBusy || !draftId) return;
		sendBusy = true;
		sending = true;
		try {
			await request(draftId);
		} finally {
			sending = false;
			sendBusy = false;
		}
	}

	async function leave() {
		passMove = true;
		// The path comes from resolve(). The query names the view to go back to.
		// eslint-disable-next-line svelte/no-navigation-without-resolve
		await goto(back);
	}

	async function discard() {
		if (sendBusy || sent) return;
		if (draftId || dirty) {
			if (!window.confirm('Discard this draft? You cannot get it back.')) return;
		}
		sendBusy = true;
		if (timer) clearTimeout(timer);
		timer = null;
		stopRetry();
		dirty = false;
		Object.values(aborts).forEach((abort) => abort());
		try {
			if (inflight) await inflight;
			dirty = false;
			if (draftId && !lost) await deleteDraft(draftId);
			draftId = null;
			await leave();
		} catch (err) {
			if (err instanceof ApiError && err.status === 409) locked = true;
			else if (err instanceof ApiError && err.status === 404) await leave();
			else error = errorText(err);
		} finally {
			sendBusy = false;
			passMove = false;
		}
	}

	// ---------------------------------------------------------------- page life

	function onHide() {
		if (document.visibilityState === 'hidden' && dirty && !lost) void flush();
	}

	function onUnload(event: BeforeUnloadEvent) {
		// The browser asks before it closes a page with a change that is not saved.
		// This includes a draft that is gone on the mail server: only the screen has its text.
		if ((dirty && !locked && !sent) || inflight || uploading) event.preventDefault();
	}

	beforeNavigate((navigation) => {
		if (passMove || locked || sent) return;
		if (!dirty && !inflight && !uploading) return;
		if (navigation.type === 'leave' || !navigation.to) {
			// The page closes. The browser prompt of onUnload() covers this. Start the save.
			if (dirty && !lost) void flush();
			return;
		}
		// A move in the app removes this screen. Wait for the save first. Then make the move.
		const to = navigation.to.url;
		navigation.cancel();
		void (async () => {
			if (uploading && !window.confirm('An upload is not complete. Leave and stop the upload?')) return;
			const ok = await flush();
			if (!alive) return;
			if (!ok) {
				if (!error && !lost) error = 'The draft is not saved.';
				// The person can leave without the save. If not, the screen stays and shows the error.
				if (!window.confirm('The draft is not saved. Leave and lose the changes?')) return;
				stopRetry();
			}
			passMove = true;
			try {
				// The address comes from a move that the app started.
				// eslint-disable-next-line svelte/no-navigation-without-resolve
				await goto(to);
			} finally {
				passMove = false;
			}
		})();
	});

	onMount(() => {
		void load();
		document.addEventListener('visibilitychange', onHide);
		window.addEventListener('beforeunload', onUnload);
	});

	onDestroy(() => {
		alive = false;
		if (timer) clearTimeout(timer);
		stopRetry();
		Object.values(aborts).forEach((abort) => abort());
		if (typeof document !== 'undefined') {
			document.removeEventListener('visibilitychange', onHide);
			window.removeEventListener('beforeunload', onUnload);
		}
	});
</script>

{#if sent}
	<h1>Sent</h1>
	<p role="status">The message is sent.</p>
	<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
	<a class="btn" href={back}>Back to mail</a>
{:else if loadError}
	<p class="error" role="alert">{loadError}</p>
	<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
	<a class="btn" href={target.draft && draftsBox ? `${resolve('/mail')}${viewQuery({ account: 'own', box: draftsBox })}` : back}>{target.draft && draftsBox ? 'Open Drafts' : 'Back to mail'}</a>
{:else if !ready}
	<p class="muted">Loading…</p>
{:else}
	<div class="bar">
		<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
		<a class="btn" href={back} aria-label="Back">‹ Back</a>
		<span class="status muted" role="status" aria-live="polite">{statusText}</span>
		<div class="actions">
			<button onclick={discard} disabled={sending || locked} title="Remove this draft">Discard</button>
			{#if locked}
				<button class="primary" onclick={checkAgain} disabled={sending} title="If the message did not leave, this sends it now.">Check or send again</button>
			{:else}
				<button class="primary" onclick={send} disabled={sending || uploading}>Send</button>
			{/if}
		</div>
	</div>
	<h1>{target.mode === 'forward' ? 'Forward' : target.mode === 'new' ? (target.draft ? 'Draft' : 'New message') : 'Reply'}</h1>
	{#if locked}
		<p class="note" role="status">This message is in the send step. If the message did not leave, "Check or send again" sends it now.</p>
	{/if}
	{#if lost}
		<p class="note" role="alert">
			The saved draft is gone. It was sent or deleted in another window.
			<button onclick={saveAsNew}>Save as new draft</button>
		</p>
	{:else if copied}
		<p class="note" role="note" title="The earlier saved draft was gone. It was sent or deleted in another window.">Saved as a new draft</p>
	{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}
	<div class="fields">
		{#if ownAddress}<p class="from muted">From <span class="mono">{ownAddress}</span></p>{/if}
		<div class="row">
			<label for="c-to">To</label>
			<div class="with">
				<input id="c-to" type="text" inputmode="email" autocapitalize="off" autocorrect="off" spellcheck="false" autocomplete="off" placeholder="name@example.org, …" bind:value={to} oninput={changed} disabled={frozen} />
				{#if !showCc}<button class="small" onclick={() => (showCc = true)} title="Add Cc and Bcc recipients" disabled={frozen}>Cc Bcc</button>{/if}
			</div>
		</div>
		{#if showCc}
			<div class="row">
				<label for="c-cc">Cc</label>
				<input id="c-cc" type="text" inputmode="email" autocapitalize="off" autocorrect="off" spellcheck="false" autocomplete="off" bind:value={cc} oninput={changed} disabled={frozen} />
			</div>
			<div class="row">
				<label for="c-bcc" title="The other recipients do not see these addresses.">Bcc</label>
				<input id="c-bcc" type="text" inputmode="email" autocapitalize="off" autocorrect="off" spellcheck="false" autocomplete="off" bind:value={bcc} oninput={changed} disabled={frozen} />
			</div>
		{/if}
		<div class="row">
			<label for="c-subject">Subject</label>
			<input id="c-subject" type="text" maxlength={limits.max_subject_chars} bind:value={subject} oninput={changed} disabled={frozen} />
		</div>
		<label for="c-body" class="sr">Message</label>
		<textarea id="c-body" rows="14" bind:this={bodyInput} bind:value={body} oninput={changed} disabled={frozen}></textarea>
	</div>
	<section class="files" aria-label="Attachments">
		<div class="filebar">
			<input type="file" multiple hidden bind:this={fileInput} onchange={() => addFiles(fileInput?.files ?? null)} data-testid="files" />
			<button onclick={() => fileInput?.click()} disabled={frozen} title={`Up to ${mib(limits.max_attachments_bytes)} in total`}>Attach</button>
			{#if items.length}<span class="muted">{sizeText(totalBytes)} of {mib(limits.max_attachments_bytes)}</span>{/if}
		</div>
		{#if sourceNote}<p class="muted hint">{sourceNote}</p>{/if}
		{#if fileError}<p class="error" role="alert">{fileError}</p>{/if}
		{#if items.length}
			<ul>
				{#each items as item (item.key)}
					<li>
						<span class="name">
							<span class="mono">{item.name}</span>
							<span class="muted">{sizeText(item.size)}</span>
							{#if item.error}<span class="error">{item.error}</span>
							{:else if item.blobId === null}<progress max="1" value={item.part} aria-label={`Upload of ${item.name}`}></progress>{/if}
						</span>
						<button class="x" aria-label={`Remove ${item.name}`} title="Remove" onclick={() => removeItem(item.key)} disabled={frozen}>✕</button>
					</li>
				{/each}
			</ul>
		{/if}
	</section>
{/if}

<style>
	.bar {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
		align-items: center;
		margin-bottom: 12px;
	}
	.status {
		flex: 1;
		min-width: 0;
		font-size: 0.9rem;
	}
	.actions {
		display: flex;
		gap: 8px;
	}
	.btn {
		display: inline-flex;
		align-items: center;
		min-height: var(--touch);
		min-width: var(--touch);
		padding: 0 12px;
		border-radius: var(--radius);
		border: 1px solid var(--border);
		background: var(--surface);
		color: var(--text);
		text-decoration: none;
	}
	h1 {
		font-size: 1.3rem;
	}
	.from {
		margin: 0 0 4px;
		font-size: 0.9rem;
	}
	.row {
		display: grid;
		grid-template-columns: 64px minmax(0, 1fr);
		align-items: center;
		gap: 8px;
		margin-bottom: 8px;
	}
	.row label {
		margin: 0;
	}
	.with {
		display: flex;
		gap: 8px;
		min-width: 0;
	}
	.with input {
		flex: 1;
		min-width: 0;
	}
	.small {
		flex: none;
		padding: 0 10px;
		font-size: 0.85rem;
	}
	textarea {
		display: block;
		width: 100%;
		min-height: 240px;
		padding: 12px;
		border-radius: var(--radius);
		border: 1px solid var(--border);
		background: var(--surface);
		line-height: 1.4;
		resize: vertical;
	}
	.files {
		margin-top: 12px;
	}
	.filebar {
		display: flex;
		align-items: center;
		gap: 12px;
		font-size: 0.9rem;
	}
	ul {
		list-style: none;
		margin: 8px 0 0;
		padding: 0;
		background: var(--surface);
		border: 1px solid var(--border);
		border-radius: var(--radius);
	}
	li {
		display: flex;
		align-items: center;
		gap: 8px;
		padding: 4px 4px 4px 12px;
	}
	li + li {
		border-top: 1px solid var(--border);
	}
	.name {
		flex: 1;
		min-width: 0;
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 4px 8px;
		font-size: 0.9rem;
	}
	progress {
		width: 120px;
		max-width: 100%;
	}
	.x {
		flex: none;
		min-width: var(--touch);
		padding: 0;
	}
	.note {
		margin: 0 0 12px;
	}
	.note button {
		margin-left: 8px;
	}
	.hint {
		font-size: 0.85rem;
	}
	.sr {
		position: absolute;
		width: 1px;
		height: 1px;
		overflow: hidden;
		clip-path: inset(50%);
		white-space: nowrap;
	}
</style>
