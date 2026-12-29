import type { Reference, Segment } from './types';

const LIT_SECONDS = 15;
const FOLLOW_PAUSE_MS = 5000;
const PIN_GAP_PX = 38;

const clamp = (value: number, min: number, max: number) => Math.min(Math.max(value, min), max);

export function formatTime(seconds: number): string {
	const total = Math.floor(seconds);
	const hours = Math.floor(total / 3600);
	const minutes = Math.floor((total % 3600) / 60);
	const paddedSeconds = String(total % 60).padStart(2, '0');
	return hours > 0
		? `${hours}:${String(minutes).padStart(2, '0')}:${paddedSeconds}`
		: `${minutes}:${paddedSeconds}`;
}

export function percent(time: number, duration: number): number {
	return duration > 0 ? clamp((time / duration) * 100, 0, 100) : 0;
}

export function activeSegment(transcript: Segment[], time: number): number {
	return transcript.findLastIndex((segment) => segment.start <= time);
}

export function isLit(referenceTime: number, time: number): boolean {
	return time >= referenceTime && time < referenceTime + LIT_SECONDS;
}

export function bubbleLayout(pinPercent: number, barWidth: number, bubbleWidth: number) {
	const pinX = (pinPercent / 100) * barWidth;
	const left = clamp(pinX - bubbleWidth / 2, 0, Math.max(0, barWidth - bubbleWidth));
	return { left, tail: clamp(pinX - left, 0, bubbleWidth) };
}

export function shouldFollow(lastUserScroll: number | null, now: number): boolean {
	return lastUserScroll === null || now - lastUserScroll >= FOLLOW_PAUSE_MS;
}

export function speakerLabel(speaker: string): string {
	const match = /^SPEAKER_(\d+)$/.exec(speaker);
	return match ? `Hablante ${Number(match[1]) + 1}` : speaker;
}

/** Fila de cada pin (referencias ordenadas por `t`) para que ninguno tape a otro. */
export function pinRows(references: Reference[], duration: number, barWidth: number): number[] {
	const lastPinX: number[] = [];
	return references.map(({ t }) => {
		const x = (percent(t, duration) / 100) * barWidth;
		let row = lastPinX.findIndex((previous) => x - previous >= PIN_GAP_PX);
		if (row === -1) row = lastPinX.length;
		lastPinX[row] = x;
		return row;
	});
}
