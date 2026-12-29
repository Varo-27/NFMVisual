<script lang="ts">
	import { activeSegment, formatTime, shouldFollow, speakerLabel } from '../lib/time';
	import type { Segment } from '../lib/types';

	interface Props {
		segments: Segment[];
		time: number;
		ready: boolean;
		onSeek: (s: number) => void;
	}
	let { segments, time, ready, onSeek }: Props = $props();

	let list: HTMLOListElement;
	let lastUserScroll: number | null = null;

	const active = $derived(activeSegment(segments, time));

	// Depende de `time` para volver a seguir al audio pasados los 5 s.
	$effect(() => {
		void time;
		const line = list.children[active] as HTMLElement | undefined;
		if (!line || !shouldFollow(lastUserScroll, Date.now())) return;
		const top = line.offsetTop - (list.clientHeight - line.offsetHeight) / 2;
		list.scrollTo({ top, behavior: 'smooth' });
	});

	const userScrolled = () => (lastUserScroll = Date.now());

	function jump(start: number) {
		lastUserScroll = null;
		onSeek(start);
	}
</script>

<section>
	<header><h3>Transcripción</h3><span>datos de ejemplo</span></header>
	<ol bind:this={list} onwheel={userScrolled} onpointerdown={userScrolled} ontouchmove={userScrolled} onkeydown={userScrolled}>
		{#each segments as segment, i}
			<li>
				<button disabled={!ready} class:active={i === active} aria-current={i === active} onclick={() => jump(segment.start)}>
					<span class="meta"><b>{speakerLabel(segment.speaker)}</b> {formatTime(segment.start)}</span>
					{segment.text}
				</button>
			</li>
		{/each}
	</ol>
</section>

<style>
	section {
		display: flex;
		flex-direction: column;
		flex: 1;
		min-height: 0;
	}
	header {
		display: flex;
		justify-content: space-between;
		align-items: baseline;
		font-size: 0.8rem;
		color: var(--soft);
	}
	h3 {
		margin: 0;
		font-size: 0.95rem;
		color: var(--ink);
	}
	ol {
		position: relative;
		flex: 1;
		overflow-y: auto;
		margin: 0.4rem 0 0;
		padding: 0;
		list-style: none;
		scrollbar-width: thin;
		scrollbar-color: var(--track) transparent;
	}
	button {
		display: block;
		width: 100%;
		padding: 0.6rem 0.75rem;
		border: 0;
		border-radius: 10px;
		background: none;
		color: var(--soft);
		font-size: 0.95rem;
		line-height: 1.5;
		text-align: left;
		cursor: pointer;
	}
	button:disabled {
		cursor: default;
	}
	button.active {
		background: var(--now);
		color: var(--ink);
	}
	.meta {
		display: block;
		margin-bottom: 2px;
		font-size: 0.75rem;
	}
	b {
		margin-right: 0.3rem;
		color: var(--accent);
	}
</style>
