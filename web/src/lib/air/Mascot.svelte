<!--
	The AiR and AiF mascots (owner, 2026-11-18): a simple line-art face on a soft, slightly clear disc.
	kind "air": a calm, professional face with a neat collar and a tie. Teal.
	kind "aif": a nerdy face with round glasses, a pencil and a pocket protector. Violet.
	The face blinks when idle. It looks around, nods and makes thought dots while it works (state "thinking").
	A dot at the top right marks an unread reply. prefers-reduced-motion stops each animation.
-->
<script lang="ts">
	interface Props {
		kind?: 'air' | 'aif';
		thinking?: boolean;
		unread?: boolean;
		/** The width and height in pixels. */
		size?: number;
	}
	let { kind = 'air', thinking = false, unread = false, size = 56 }: Props = $props();

	const uid = $props.id();
	const fill = `m-fill-${uid}`;
</script>

<svg
	class="mascot"
	class:thinking
	data-kind={kind}
	data-state={thinking ? 'thinking' : 'idle'}
	width={size}
	height={size}
	viewBox="0 0 64 64"
	aria-hidden="true"
	focusable="false"
>
	<defs>
		<radialGradient id={fill} cx="40%" cy="32%" r="70%">
			<stop offset="0%" class="s0" />
			<stop offset="100%" class="s1" />
		</radialGradient>
	</defs>
	<ellipse class="shadow" cx="32" cy="61.5" rx="13" ry="1.8" />
	<g class="float">
		<g class="squish">
			<!-- Shoulders. -->
			<path class="line" d="M13 61 C14 53 21 49.5 32 49.5 C43 49.5 50 53 51 61" />
			{#if kind === 'air'}
				<!-- A neat collar and a tie. -->
				<path class="line" d="M26.5 49.8 L32 55 L37.5 49.8" />
				<path class="ink" d="M32 55 l-2.1 2.4 L32 62 l2.1 -4.6 Z" />
			{:else}
				<!-- A pocket protector with a pen. -->
				<path class="line thin" d="M38 55.5 h6 v5.5 h-6 Z" />
				<path class="line thin" d="M40 55.5 v-3 M42.4 55.5 v-2.2" />
			{/if}
			<circle class="head" cx="32" cy="27" r="17" fill={`url(#${fill})`} />
			{#if kind === 'aif'}
				<!-- A pencil behind the ear. -->
				<path class="line thin" d="M45.5 15.5 L53 8 M53 8 l1.6 -0.4 l-0.4 1.6 Z" />
			{/if}
			<g class="eyes">
				{#if kind === 'air'}
					<path class="line thin brow" d="M22.8 21.6 q3.2 -1.4 6.2 0 M35 21.6 q3.2 -1.4 6.2 0" />
				{:else}
					<!-- Round glasses. -->
					<circle class="line thin" cx="25.8" cy="26.5" r="4.8" />
					<circle class="line thin" cx="38.2" cy="26.5" r="4.8" />
					<path class="line thin" d="M30.6 26 q1.4 -1 2.8 0 M21 25.6 l-3 -1 M43 25.6 l3 -1" />
				{/if}
				<g class="lids">
					<circle class="ink" cx="25.8" cy="26.8" r="1.6" />
					<circle class="ink" cx="38.2" cy="26.8" r="1.6" />
				</g>
			</g>
			{#if thinking}
				<path class="line" d="M28.5 35.6 h7" />
			{:else}
				<path class="line" d="M27.4 34.4 Q32 37.6 36.6 34.4" />
			{/if}
		</g>
		{#if thinking}
			<g class="think" data-testid="mascot-thinking">
				<circle cx="50" cy="13" r="1.5" />
				<circle cx="55" cy="8.5" r="2" />
				<circle cx="60" cy="3.5" r="2.6" />
			</g>
		{/if}
	</g>
	{#if unread}
		<circle class="unread" data-testid="mascot-unread" cx="51" cy="15" r="5" />
	{/if}
</svg>

<style>
	.mascot {
		--m-h: 188;
		display: block;
		overflow: visible;
		opacity: 0.94;
	}
	.mascot[data-kind='aif'] {
		--m-h: 268;
	}
	.s0 {
		stop-color: hsl(var(--m-h) 70% 94%);
		stop-opacity: 0.78;
	}
	.s1 {
		stop-color: hsl(var(--m-h) 45% 72%);
		stop-opacity: 0.62;
	}
	.head {
		stroke: hsl(var(--m-h) 45% 32% / 0.85);
		stroke-width: 1.6;
	}
	.line {
		fill: none;
		stroke: hsl(var(--m-h) 40% 24% / 0.9);
		stroke-width: 1.8;
		stroke-linecap: round;
		stroke-linejoin: round;
	}
	.line.thin {
		stroke-width: 1.3;
	}
	.ink {
		fill: hsl(var(--m-h) 40% 20% / 0.9);
	}
	.shadow {
		fill: rgba(0, 0, 0, 0.15);
	}
	.think circle {
		fill: hsl(var(--m-h) 70% 94% / 0.9);
		stroke: hsl(var(--m-h) 45% 32% / 0.8);
		stroke-width: 0.9;
	}
	.unread {
		fill: var(--danger, #d32f2f);
		stroke: var(--surface, #fff);
		stroke-width: 2;
	}

	/* Motion. Each moving part uses its own box as the origin. */
	.float,
	.squish,
	.eyes,
	.lids,
	.think circle,
	.unread {
		transform-box: fill-box;
		transform-origin: center;
	}
	.float {
		animation: m-float 4.6s ease-in-out infinite;
	}
	.lids {
		animation: m-blink 5.4s ease-in-out infinite;
	}
	.unread {
		animation: m-pop 0.35s cubic-bezier(0.34, 1.56, 0.64, 1);
	}
	.thinking .float {
		animation-duration: 2.2s;
	}
	.thinking .squish {
		transform-origin: 50% 100%;
		animation: m-nod 1.4s ease-in-out infinite;
	}
	.thinking .eyes {
		animation: m-look 1.8s ease-in-out infinite;
	}
	.thinking .lids {
		animation: none;
	}
	.think circle {
		opacity: 0;
		animation: m-rise 1.5s ease-in-out infinite;
	}
	.think circle:nth-child(2) {
		animation-delay: 0.2s;
	}
	.think circle:nth-child(3) {
		animation-delay: 0.4s;
	}
	@keyframes m-float {
		50% {
			transform: translateY(-2px);
		}
	}
	@keyframes m-blink {
		0%,
		92%,
		97%,
		100% {
			transform: scaleY(1);
		}
		94.5% {
			transform: scaleY(0.1);
		}
	}
	@keyframes m-nod {
		50% {
			transform: rotate(-3deg);
		}
	}
	@keyframes m-look {
		0%,
		100% {
			transform: translate(-1.4px, -1.2px);
		}
		50% {
			transform: translate(1.4px, -1.2px);
		}
	}
	@keyframes m-rise {
		0% {
			opacity: 0;
			transform: translateY(3px) scale(0.6);
		}
		35%,
		70% {
			opacity: 1;
			transform: translateY(0) scale(1);
		}
		100% {
			opacity: 0;
			transform: translateY(-2px) scale(0.9);
		}
	}
	@keyframes m-pop {
		from {
			transform: scale(0);
		}
	}
	@media (prefers-reduced-motion: reduce) {
		.float,
		.squish,
		.eyes,
		.lids,
		.unread,
		.thinking .float,
		.thinking .squish,
		.thinking .eyes,
		.think circle {
			animation: none;
		}
		.think circle {
			opacity: 1;
		}
	}
</style>
