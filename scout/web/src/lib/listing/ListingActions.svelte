<!--
	Action buttons across the top of the listing panel (owner, 2026-11-18): round icon buttons.
	Each button has its full name as a tooltip and as its aria-label.
	- Thumb up and thumb down open a scale of 5 emojis, mild to strong. A tap on an emoji sets the rating.
	  A tap on the emoji of the current rating clears it. The rating belongs to the person who is logged in.
	- Get area report, Research, Add to Files (or Open File) and the outside links Redfin, Zillow and Google Maps.
	- The outside links are normal links that open on a tap only, in a new tab, with no referrer (./links.ts).
	  The brand icons are vendored files in ./brand/. No icon comes from a portal.
	- Under the buttons, one short line shows the ratings of the other person, AiR and AiF.
-->
<script lang="ts">
	import { errorText } from '../api';
	import { dismiss } from '../components/dismiss';
	import { createFile, fileFor, MAX_TITLE } from '../files/api';
	import { filesStore } from '../files/files.svelte';
	import { session } from '../session.svelte';
	import ShareButton from '../sharing/ShareButton.svelte';
	import IconGlyph from './IconGlyph.svelte';
	import type { IconName } from './icons';
	import { outsideLinks } from './links';
	import { actorOf, listingMarks } from './marks.svelte';
	import { emojiOf, LEVEL_TEXT, otherRatings, RATING_EMOJI, ratingLabel, ratingValue, thumbOf, type Thumb } from './ratings';
	import type { Listing } from './types';

	interface Props {
		listing: Listing;
		/** A short title for a new File: the address or the price. */
		title: string;
		onreport: () => void;
		onresearch: () => void;
		/**
		 * Optional. The photo overlay passes it: an action that opens another panel or window calls it with the action.
		 * The overlay closes first and then runs the action.
		 */
		leave?: (action: () => void) => void;
	}
	let { listing, title, onreport, onresearch, leave }: Props = $props();

	const LINK_ICON: Record<string, IconName> = { redfin: 'redfin', zillow: 'zillow', google_maps: 'google_maps' };

	let busy = $state(false);
	let error = $state('');
	let open = $state<Thumb | null>(null);

	let me = $derived(session.user?.id ?? null);
	let mine = $derived(listingMarks.of(listing.id).find((m) => actorOf(m) === 'user' && m.user_id === me)?.rating ?? null);
	let myThumb = $derived(mine === null ? null : thumbOf(mine));
	let others = $derived(otherRatings(listingMarks.rows, listing.id, me));
	let links = $derived(outsideLinks(listing));

	async function rate(thumb: Thumb, level: number) {
		const value = ratingValue(thumb, level);
		busy = true;
		error = '';
		try {
			await listingMarks.set(listing.id, mine === value ? { clear_rating: true } : { rating: value });
			open = null;
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	function thumbLabel(thumb: Thumb): string {
		const base = thumb === 'up' ? 'Thumb up' : 'Thumb down';
		return myThumb === thumb ? `${base}: ${ratingLabel(mine)}` : base;
	}

	// Add to Files: the same rules as ../files/AddToFiles.svelte, as a round button.
	let fileId = $state<number | null>(null);
	let fileChecked = $state(false);
	let fileBusy = $state(false);

	$effect(() => {
		const link = { listing_id: listing.id };
		void filesStore.version;
		let live = true;
		fileChecked = false;
		fileFor(link)
			.then((f) => {
				if (!live) return;
				fileId = f?.id ?? null;
				fileChecked = true;
			})
			.catch(() => {
				if (live) fileChecked = true;
			});
		return () => {
			live = false;
		};
	});

	async function fileAction(): Promise<void> {
		if (fileId !== null) {
			filesStore.open(fileId);
			return;
		}
		fileBusy = true;
		error = '';
		try {
			const { file } = await createFile(title.trim().slice(0, MAX_TITLE) || 'New File', 'house', { listing_id: listing.id });
			fileId = file.id;
			filesStore.open(file.id);
			filesStore.refresh();
		} catch (err) {
			error = errorText(err);
		} finally {
			fileBusy = false;
		}
	}
</script>

<div class="actions" data-testid="listing-actions">
	<div class="row" role="toolbar" aria-label="Listing actions">
		{#each ['up', 'down'] as const as thumb (thumb)}
			<span class="thumb" use:dismiss={{ onclose: () => open === thumb && (open = null), enabled: open === thumb }}>
				<button
					type="button"
					class="round"
					class:on={myThumb === thumb}
					data-testid={`rate-${thumb}`}
					aria-label={thumbLabel(thumb)}
					title={thumbLabel(thumb)}
					aria-pressed={myThumb === thumb}
					aria-expanded={open === thumb}
					disabled={busy}
					onclick={() => (open = open === thumb ? null : thumb)}
				>
					{#if myThumb === thumb}<span class="emoji">{emojiOf(mine)}</span>{:else}<IconGlyph name={thumb} size={16} />{/if}
				</button>
				{#if open === thumb}
					<div class="scale" role="group" aria-label={thumb === 'up' ? 'How much do you like it?' : 'How much do you dislike it?'} data-testid="rating-scale">
						{#each RATING_EMOJI[thumb] as emoji, i (emoji)}
							{@const value = ratingValue(thumb, i + 1)}
							<button
								type="button"
								class="pick"
								class:on={mine === value}
								aria-pressed={mine === value}
								aria-label={mine === value ? `${LEVEL_TEXT[thumb][i]} (tap to clear)` : LEVEL_TEXT[thumb][i]}
								title={mine === value ? `${LEVEL_TEXT[thumb][i]} (tap to clear)` : LEVEL_TEXT[thumb][i]}
								disabled={busy}
								onclick={() => rate(thumb, i + 1)}>{emoji}</button
							>
						{/each}
					</div>
				{/if}
			</span>
		{/each}

		<button type="button" class="round" aria-label="Get area report" title="Get area report" data-testid="action-report" onclick={onreport}>
			<IconGlyph name="report" size={16} />
		</button>
		<button type="button" class="round" aria-label="Research" title="Research" data-testid="action-research" onclick={onresearch}>
			<IconGlyph name="research" size={16} />
		</button>
		<button
			type="button"
			class="round"
			class:on={fileId !== null}
			data-testid="add-to-files"
			data-state={fileId !== null ? 'open' : 'add'}
			aria-label={fileId !== null ? 'Open File' : 'Add to Files'}
			title={fileId !== null ? 'Open File' : 'Add to Files'}
			disabled={fileBusy || !fileChecked}
			onclick={() => (leave ? leave(() => void fileAction()) : void fileAction())}
		>
			<IconGlyph name={fileId !== null ? 'fileOpen' : 'file'} size={16} />
		</button>

		{#each links as link (link.key)}
			<!-- An outside link on a tap only. resolve() is for app routes, not for an outside host. -->
			<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
			<a href={link.url}
				class="round"
				data-testid="outside-link"
				data-key={link.key}
				aria-label={link.label}
				title={link.label}
				target="_blank"
				rel="noopener noreferrer"
				referrerpolicy="no-referrer"
				data-sveltekit-preload-data="off"
				data-sveltekit-preload-code="off"
				data-sveltekit-reload><IconGlyph name={LINK_ICON[link.key]} size={16} /></a
			>
		{/each}
		<ShareButton itemType="listing_mark" itemId={listing.id} title="Share my rating on this listing" compact allowEdit={false} />
	</div>
	{#if others.length}
		<p class="others" data-testid="rated-by">
			{#each others as o, i (i)}<span title={`${o.name}: ${ratingLabel(o.rating)}`}>{o.name} {emojiOf(o.rating)}</span>{/each}
		</p>
	{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}
</div>

<style>
	.actions {
		margin: 0 36px 8px 0;
	}
	.row {
		display: flex;
		flex-wrap: wrap;
		gap: 4px;
		align-items: center;
	}
	.round {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		width: 32px;
		height: 32px;
		min-height: 0;
		padding: 0;
		border: 1px solid var(--border);
		border-radius: 50%;
		background: var(--surface);
		color: var(--text-2, inherit);
		text-decoration: none;
	}
	.round:hover:not(:disabled) {
		border-color: var(--accent);
		color: var(--accent);
	}
	.round.on {
		border-color: var(--accent);
		color: var(--accent);
		background: var(--surface-2, var(--surface));
	}
	.emoji {
		font-size: 1.05rem;
		line-height: 1;
	}
	.thumb {
		position: relative;
		display: inline-flex;
	}
	.scale {
		position: absolute;
		z-index: 2;
		top: calc(100% + 4px);
		left: 0;
		display: flex;
		gap: 2px;
		padding: 4px;
		background: var(--surface);
		border: 1px solid var(--border);
		border-radius: 999px;
		box-shadow: var(--shadow);
	}
	.pick {
		width: 34px;
		height: 34px;
		min-height: 0;
		padding: 0;
		border: 1px solid transparent;
		border-radius: 50%;
		background: none;
		font-size: 1.25rem;
		line-height: 1;
	}
	.pick.on {
		border-color: var(--accent);
		background: var(--surface-2, var(--surface));
	}
	.others {
		display: flex;
		flex-wrap: wrap;
		gap: 4px 10px;
		margin: 6px 0 0;
		font-size: 0.85rem;
		color: var(--text-2);
	}
</style>
