<!--
	A proposal card (subsystem-shared-chat.md 7.2 and 9.2). The AI proposes an action. A person taps a button.
	The card shows the tool name and each argument in plain words before the tap. Each value shows as text.
	The server reads the arguments from the stored card. This view sends the button id only.
-->
<script lang="ts">
	import { argLines, resultText, stateLabel, toolLabel } from './cards';
	import type { Message } from './types';

	interface Props {
		message: Message;
		busy?: boolean;
		ontap: (button: string) => void;
	}
	let { message, busy = false, ontap }: Props = $props();

	let tool = $derived(message.proposal?.tool ?? '');
	let lines = $derived(argLines(tool, message.proposal?.args, message.refs));
	let open = $derived(message.proposal_state === 'open');
	let state = $derived(stateLabel(message.proposal_state));
	let failed = $derived(message.proposal_state === 'failed' ? resultText(message.proposal?.result) : '');
	let buttons = $derived(open ? (message.proposal?.buttons ?? []) : []);
</script>

<div class="proposal" data-testid="proposal" data-state={message.proposal_state}>
	<p class="tool"><span data-testid="proposal-tool">{toolLabel(tool)}</span>{#if state}<span class="state" data-testid="proposal-state">{state}</span>{/if}</p>
	<p class="text">{message.body}</p>
	{#if lines.length}
		<dl data-testid="proposal-args">
			{#each lines as line (line.label)}
				<div><dt>{line.label}</dt><dd>{line.value}</dd></div>
			{/each}
		</dl>
	{/if}
	{#if failed}<p class="error" role="alert">{failed}</p>{/if}
	{#if buttons.length}
		<div class="buttons">
			{#each buttons as b, i (b.id)}
				<button class:primary={i === 0} disabled={busy} onclick={() => ontap(b.id)} data-testid={`card-${b.id}`}>{b.label}</button>
			{/each}
		</div>
	{/if}
</div>

<style>
	.proposal {
		border: 1px solid var(--accent);
		border-radius: var(--radius);
		padding: 12px;
		background: var(--surface);
		min-width: 0;
	}
	.proposal[data-state]:not([data-state='open']) {
		border-color: var(--border);
	}
	.tool {
		display: flex;
		justify-content: space-between;
		gap: 8px;
		margin: 0 0 6px;
		font-weight: 600;
		font-size: 0.9rem;
	}
	.state {
		font-weight: 400;
		color: var(--text-2);
	}
	.text {
		margin: 0 0 8px;
		white-space: pre-wrap;
		overflow-wrap: anywhere;
	}
	dl {
		margin: 0 0 8px;
		font-size: 0.9rem;
	}
	dl div {
		display: flex;
		gap: 8px;
		padding: 2px 0;
	}
	dt {
		flex: 0 0 72px;
		color: var(--text-2);
	}
	dd {
		margin: 0;
		min-width: 0;
		overflow-wrap: anywhere;
		white-space: pre-wrap;
	}
	.buttons {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
	}
	.error {
		color: var(--danger);
		margin: 0 0 8px;
		font-size: 0.9rem;
	}
</style>
