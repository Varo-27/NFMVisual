<script lang="ts">
	import BookOpen from '@lucide/svelte/icons/book-open';
	import ExternalLink from '@lucide/svelte/icons/external-link';
	import FileText from '@lucide/svelte/icons/file-text';
	import Headphones from '@lucide/svelte/icons/headphones';
	import Play from '@lucide/svelte/icons/play';
	import type { Snippet } from 'svelte';
	import { bubbleLayout, formatTime, isLit, percent, pinRows } from '../lib/time';
	import type { Reference } from '../lib/types';

	interface Props {
		time: number;
		duration: number;
		ready: boolean;
		references: Reference[];
		onSeek: (seconds: number) => void;
		children?: Snippet;
	}
	let { time, duration, ready, references, onSeek, children }: Props = $props();

	const BUBBLE_WIDTH = 600;
	const ROW_HEIGHT = 38;
	const DECK_PADDING = 24;
	const LABELS = { episodio: 'Episodio', libro: 'Libro', articulo: 'Artículo' } as const;
	const ICONS = { episodio: Headphones, libro: BookOpen, articulo: FileText } as const;

	let barWidth = $state(0);
	let selected = $state<number | null>(null);

	const pinRowIndexes = $derived(pinRows(references, duration, barWidth));
	const rowCount = $derived(Math.max(0, ...pinRowIndexes) + 1);
	const selectedReference = $derived(selected === null ? undefined : references[selected]);
	const bubbleWidth = $derived(Math.min(BUBBLE_WIDTH, barWidth));
	// El globo va fuera del panel de controles: su ancho incluye el margen interior de este.
	const outerWidth = $derived(barWidth + 2 * DECK_PADDING);
	const pinPercent = $derived(((DECK_PADDING + (percent(selectedReference?.t ?? 0, duration) / 100) * barWidth) / outerWidth) * 100);
	const layout = $derived(bubbleLayout(pinPercent || 0, outerWidth, bubbleWidth));

	function seekFromClick(event: MouseEvent & { currentTarget: HTMLElement }) {
		const barBounds = event.currentTarget.getBoundingClientRect();
		onSeek(((event.clientX - barBounds.left) / barBounds.width) * duration);
	}

	function seekFromKeyboard(event: KeyboardEvent) {
		const delta = { ArrowLeft: -10, ArrowRight: 10 }[event.key];
		if (delta === undefined) return;
		event.preventDefault();
		onSeek(time + delta);
	}
</script>

<div class="progress">
	<div class="deck">
		{@render children?.()}
		<div
			class="bar"
			bind:clientWidth={barWidth}
			role="slider"
			tabindex="0"
			aria-label="Progreso"
			aria-disabled={!ready}
			aria-valuemin="0"
			aria-valuemax={Math.floor(duration)}
			aria-valuenow={Math.floor(time)}
			aria-valuetext={formatTime(time)}
			onclick={seekFromClick}
			onkeydown={seekFromKeyboard}
		>
			<div class="played" style:width="{percent(time, duration)}%"></div>
			<div class="thumb" style:left="{percent(time, duration)}%"></div>
		</div>

		<div class="pins" style:height="{rowCount * ROW_HEIGHT + 10}px">
			{#each duration > 0 ? references : [] as reference, i}
				{@const Icon = ICONS[reference.type]}
				<button
					class="pin {reference.type}"
					class:lit={isLit(reference.t, time)}
					class:selected={selected === i}
					style:left="{percent(reference.t, duration)}%"
					style:top="{pinRowIndexes[i] * ROW_HEIGHT + 14}px"
					style:--stem="{pinRowIndexes[i] * ROW_HEIGHT + 12}px"
					aria-label="{LABELS[reference.type]}: {reference.title}"
					aria-expanded={selected === i}
					onclick={() => (selected = selected === i ? null : i)}
				>
					<Icon size={17} />
				</button>
			{/each}
		</div>
	</div>

	{#if selectedReference}
		{@const Icon = ICONS[selectedReference.type]}
		<article class="bubble {selectedReference.type}" style:width="{bubbleWidth}px" style:margin-left="{layout.left}px">
			<div class="tail" style:left="{layout.tail}px"></div>
			<p class="kind"><Icon size={18} />{LABELS[selectedReference.type]}</p>
			<h2>{selectedReference.title}</h2>
			<div class="actions">
				<button class="jump" disabled={!ready} onclick={() => onSeek(selectedReference.t)}>
					<Play size={16} />Escuchar desde {formatTime(selectedReference.t)}
				</button>
				{#if selectedReference.url}
					<a href={selectedReference.url} target="_blank" rel="noreferrer">
						<ExternalLink size={16} />{selectedReference.type === 'episodio' ? 'Abrir episodio' : 'Abrir enlace'}
					</a>
				{/if}
			</div>
		</article>
	{/if}
</div>

<style>
	.deck {
		padding: 20px 24px 6px;
		background: var(--deck);
		border-radius: 22px;
	}
	.bar {
		position: relative;
		height: 8px;
		margin-top: 20px;
		border-radius: 8px;
		background: var(--track);
		cursor: pointer;
	}
	/* Zona de clic más alta que la línea. */
	.bar::after {
		content: '';
		position: absolute;
		inset: -8px 0;
	}
	.bar[aria-disabled='true'] {
		cursor: default;
		opacity: 0.4;
	}
	.played {
		height: 100%;
		border-radius: inherit;
		background: var(--accent);
		pointer-events: none;
	}
	.thumb {
		position: absolute;
		top: 50%;
		width: 16px;
		height: 16px;
		border-radius: 50%;
		background: var(--accent);
		transform: translate(-50%, -50%);
		pointer-events: none;
	}
	.pins {
		position: relative;
		isolation: isolate;
	}
	.pin {
		position: absolute;
		display: grid;
		place-items: center;
		width: 34px;
		height: 34px;
		margin-left: -17px;
		padding: 0;
		border: 1.5px solid #6a588e;
		border-radius: 50%;
		background: var(--bg);
		color: var(--kind);
		cursor: pointer;
	}
	.pin::before {
		content: '';
		position: absolute;
		z-index: -1;
		bottom: 100%;
		left: calc(50% - 0.75px);
		width: 1.5px;
		height: var(--stem);
		background: #6a588e;
	}
	.episodio {
		--kind: var(--accent);
		--kind-dark: #0b7a4b;
	}
	.libro {
		--kind: #ffa3b5;
		--kind-dark: #b0305c;
	}
	.articulo {
		--kind: #8fc7ff;
		--kind-dark: #2b62a8;
	}
	.pin.lit {
		background: var(--kind);
		border-color: var(--kind);
		color: var(--bg);
		box-shadow: 0 0 0 4px color-mix(in srgb, var(--kind) 30%, transparent);
	}
	.pin.selected {
		border: 2.5px solid var(--ink);
	}
	.bubble {
		position: relative;
		margin-top: 14px;
		padding: 24px 28px;
		border-radius: 22px;
		background: var(--ink);
		color: var(--bg);
		box-shadow: 0 24px 50px -20px #000a;
	}
	.tail {
		position: absolute;
		top: -7px;
		width: 16px;
		height: 16px;
		background: var(--ink);
		transform: translateX(-50%) rotate(45deg);
	}
	.kind {
		display: flex;
		align-items: center;
		gap: 8px;
		margin: 0;
		color: var(--kind-dark);
		font-weight: 600;
	}
	h2 {
		margin: 10px 0 8px;
		font-family: var(--display);
		font-size: 1.55rem;
		line-height: 1.2;
	}
	.actions {
		display: flex;
		flex-wrap: wrap;
		gap: 10px;
		margin-top: 18px;
	}
	.actions button,
	.actions a {
		display: flex;
		align-items: center;
		gap: 8px;
		padding: 9px 14px;
		border: 1px solid #cfc3e6;
		border-radius: 10px;
		background: none;
		color: var(--bg);
		font-size: 0.9rem;
		font-weight: 600;
		text-decoration: none;
		cursor: pointer;
	}
	.actions .jump {
		background: var(--bg);
		border-color: var(--bg);
		color: var(--ink);
	}
	.actions button:disabled {
		opacity: 0.4;
		cursor: default;
	}
</style>
