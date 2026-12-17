import { render } from 'svelte/server';
import { expect, test } from 'vitest';
import ProgressBar from './ProgressBar.svelte';
import Transcript from './Transcript.svelte';

const references = [{ t: 30, type: 'libro' as const, title: 'x' }];
const segments = [{ start: 0, end: 4, speaker: 'SPEAKER_00', text: 'a' }];
const bar = (ready: boolean, duration: number) =>
	render(ProgressBar, { props: { time: 0, duration, ready, references, onSeek() {} } }).body;
const transcript = (ready: boolean) => render(Transcript, { props: { segments, time: 0, ready, onSeek() {} } }).body;

test('sin duración no hay pines amontonados', () => {
	expect(bar(false, 0)).not.toContain('aria-expanded');
	expect(bar(true, 100)).toContain('aria-expanded');
});

test('sin vídeo listo la barra y la transcripción se anuncian desactivadas', () => {
	expect(bar(false, 0)).toContain('aria-disabled="true"');
	expect(bar(true, 100)).toContain('aria-disabled="false"');
	expect(transcript(false)).toMatch(/<button[^>]*disabled/);
	expect(transcript(true)).not.toMatch(/<button[^>]*disabled/);
});
