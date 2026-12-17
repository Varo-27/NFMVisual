import { expect, test } from 'vitest';
import { activeSegment, bubbleLayout, formatTime, isLit, percent, pinRows, shouldFollow, speakerLabel } from './time';

test('formatTime', () => {
	expect(formatTime(5)).toBe('0:05');
	expect(formatTime(7108)).toBe('1:58:28');
});

test('percent no da NaN sin duración y no pasa de 100', () => {
	expect(percent(30, 0)).toBe(0);
	expect(percent(50, 200)).toBe(25);
	expect(percent(300, 200)).toBe(100);
});

test('activeSegment es la última frase empezada', () => {
	const tr = [
		{ start: 0, end: 4, speaker: 'SPEAKER_00', text: 'a' },
		{ start: 6, end: 9, speaker: 'SPEAKER_01', text: 'b' },
	];
	expect(activeSegment(tr, 5)).toBe(0);
	expect(activeSegment(tr, 6)).toBe(1);
	expect(activeSegment([], 6)).toBe(-1);
});

test('isLit dura 15 s', () => {
	expect([isLit(30, 29.9), isLit(30, 30), isLit(30, 44.9), isLit(30, 45)]).toEqual([false, true, true, false]);
});

test('bubbleLayout no se sale del panel', () => {
	expect(bubbleLayout(0, 800, 600)).toEqual({ left: 0, tail: 0 });
	expect(bubbleLayout(100, 800, 600)).toEqual({ left: 200, tail: 600 });
	expect(bubbleLayout(50, 800, 600)).toEqual({ left: 100, tail: 300 });
});

test('shouldFollow espera 5 s tras desplazar a mano', () => {
	expect(shouldFollow(null, 1000)).toBe(true);
	expect(shouldFollow(1000, 5999)).toBe(false);
	expect(shouldFollow(1000, 6000)).toBe(true);
});

test('pinRows separa los pines que se pisarían', () => {
	const refs = [100, 101, 500].map((t) => ({ t, type: 'libro' as const, title: 'x' }));
	expect(pinRows(refs, 1000, 800)).toEqual([0, 1, 0]);
	expect(pinRows(refs, 0, 800)).toEqual([0, 1, 2]);
});

test('pinRows separa pines de 34 px', () => {
	const refs = [100, 140].map((t) => ({ t, type: 'libro' as const, title: 'x' }));
	expect(pinRows(refs, 1000, 800)).toEqual([0, 1]); // a 32 px
});

test('speakerLabel numera desde 1 y respeta lo que no conoce', () => {
	expect(speakerLabel('SPEAKER_00')).toBe('Hablante 1');
	expect(speakerLabel('SPEAKER_11')).toBe('Hablante 12');
	expect(speakerLabel('DESCONOCIDO')).toBe('DESCONOCIDO');
});
