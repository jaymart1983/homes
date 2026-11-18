<!--
	Marks of the listing panel: favorite, not for us, visited and a rating from 1 to 5 (scout/scout/core/marks.py).
	The bar changes only the marks of the person who is logged in. It shows the marks of the other person as text.
-->
<script lang="ts">
	import { errorText } from '../api';
	import { session } from '../session.svelte';
	import { actorOf, favoriteNames, listingMarks, type Mark, type MarkChange } from './marks.svelte';

	interface Props {
		listingId: number;
	}
	let { listingId }: Props = $props();

	let busy = $state(false);
	let error = $state('');

	let all = $derived(listingMarks.of(listingId));
	let mine = $derived(all.find((m) => actorOf(m) === 'user' && m.user_id === session.user?.id) ?? null);
	let others = $derived(all.filter((m) => actorOf(m) === 'user' && m.user_id !== session.user?.id));
	/** Round 4: who favorited the listing, people and AiR or AiF. */
	let favBy = $derived(favoriteNames(listingMarks.rows, listingId));

	async function change(c: MarkChange) {
		busy = true;
		error = '';
		try {
			await listingMarks.set(listingId, c);
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	function words(m: Mark): string {
		const parts = [
			m.is_favorite ? 'favorite' : '',
			m.dismissed ? 'not for us' : '',
			m.visited ? 'visited' : '',
			m.rating ? `${m.rating} of 5` : ''
		].filter(Boolean);
		return parts.length ? parts.join(', ') : 'no marks';
	}
</script>

<div class="marks" data-testid="mark-bar">
	<div class="row">
		<button class:on={mine?.is_favorite} aria-pressed={!!mine?.is_favorite} disabled={busy} onclick={() => change({ is_favorite: !mine?.is_favorite })}>
			{mine?.is_favorite ? '★ Favorite' : '☆ Favorite'}
		</button>
		<button class:on={mine?.dismissed} aria-pressed={!!mine?.dismissed} disabled={busy} onclick={() => change({ dismissed: !mine?.dismissed })}>
			Not for us
		</button>
		<button class:on={mine?.visited} aria-pressed={!!mine?.visited} disabled={busy} onclick={() => change({ visited: !mine?.visited })}>
			Visited
		</button>
	</div>
	<div class="row rating" role="group" aria-label="Your rating">
		<span class="muted">Your rating:</span>
		{#each [1, 2, 3, 4, 5] as n (n)}
			<button
				class="star"
				class:on={(mine?.rating ?? 0) >= n}
				aria-label={`${n} of 5`}
				aria-pressed={mine?.rating === n}
				disabled={busy}
				onclick={() => change(mine?.rating === n ? { clear_rating: true } : { rating: n })}>{(mine?.rating ?? 0) >= n ? '★' : '☆'}</button
			>
		{/each}
	</div>
	{#if favBy.length}
		<p class="small fav-by" data-testid="favorited-by">♥ Favorited by {favBy.join(', ')}</p>
	{/if}
	{#each others as m (m.user_id)}
		<p class="muted small" data-testid="other-marks">{m.user_name}: {words(m)}</p>
	{/each}
	{#if error}<p class="error" role="alert">{error}</p>{/if}
</div>

<style>
	.marks {
		margin: 12px 0;
	}
	.row {
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
		align-items: center;
		margin-bottom: 6px;
	}
	.row button {
		padding: 0 12px;
	}
	button.on {
		border-color: var(--accent);
		color: var(--accent);
		font-weight: 600;
	}
	.star {
		width: var(--touch);
		padding: 0;
		font-size: 1.2rem;
		border: none;
		background: none;
	}
	.star.on {
		color: var(--favorite);
	}
	.small {
		font-size: 0.85rem;
		margin: 2px 0;
	}
	.fav-by {
		color: var(--favorite);
		font-weight: 600;
	}
</style>
