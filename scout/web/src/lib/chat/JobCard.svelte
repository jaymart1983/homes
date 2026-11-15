<!--
	A live cloud job card (subsystem-shared-chat.md 5b.3). The worker updates the text on each job state.
	Buttons: Cancel on a queued job, Try again on a failed job. Only the admin gets the cloud session link.
-->
<script lang="ts">
	import type { JobCard, Message } from './types';

	interface Props {
		message: Message;
		card: JobCard | null;
		busy?: boolean;
		ontap: (button: 'cancel' | 'retry') => void;
	}
	let { message, card, busy = false, ontap }: Props = $props();

	let live = $derived(message.state === 'pending');
	let buttons = $derived((card?.buttons ?? []).filter((b) => b.id === 'cancel' || b.id === 'retry'));
	// The session link must go to claude.ai. Each other value shows no link.
	let sessionUrl = $derived(card?.session_url && card.session_url.startsWith('https://claude.ai/') ? card.session_url : null);
</script>

<div class="job" data-testid="job-card" data-state={message.state}>
	<p class="text">
		{#if live}<span class="dot" aria-hidden="true"></span>{/if}
		<span data-testid="job-text">{message.body}</span>
	</p>
	{#if buttons.length || sessionUrl}
		<div class="buttons">
			{#each buttons as b (b.id)}
				<button disabled={busy} onclick={() => ontap(b.id as 'cancel' | 'retry')} data-testid={`job-${b.id}`}>{b.label}</button>
			{/each}
			{#if sessionUrl}
				<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
				<a href={sessionUrl} target="_blank" rel="noopener noreferrer">Cloud session</a>
			{/if}
		</div>
	{/if}
</div>

<style>
	.job {
		border: 1px dashed var(--border);
		border-radius: var(--radius);
		padding: 10px 12px;
		background: var(--surface);
	}
	.text {
		margin: 0;
		display: flex;
		align-items: center;
		gap: 8px;
		overflow-wrap: anywhere;
	}
	.dot {
		flex: 0 0 8px;
		height: 8px;
		border-radius: 50%;
		background: var(--accent);
		animation: pulse 1.2s ease-in-out infinite;
	}
	.buttons {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 12px;
		margin-top: 8px;
	}
	a {
		color: var(--accent);
	}
	@keyframes pulse {
		50% {
			opacity: 0.3;
		}
	}
	@media (prefers-reduced-motion: reduce) {
		.dot {
			animation: none;
		}
	}
</style>
