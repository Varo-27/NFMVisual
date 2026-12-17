import { afterEach, expect, test, vi } from 'vitest';
import { createPlayer, loadIframeApi } from './youtube';

test('loadIframeApi rechaza si YouTube no llega', async () => {
	vi.useFakeTimers();
	const win = { document: { createElement: () => ({}), head: { append() {} } } } as unknown as Window;
	const result = expect(loadIframeApi(win, 100)).rejects.toThrow();
	await vi.advanceTimersByTimeAsync(100);
	await result;
	vi.useRealTimers();
});

afterEach(() => {
	vi.useRealTimers();
	vi.unstubAllGlobals();
});

async function fakePlayer(getDuration: () => number) {
	vi.useFakeTimers();
	let events: any;
	const Player = function (_: unknown, options: any) {
		events = options.events;
		return { getDuration, destroy() {} };
	};
	vi.stubGlobal('window', { YT: { Player, PlayerState: { PLAYING: 1 } } });
	vi.stubGlobal('document', { createElement: () => ({}) });
	const on = { ready: vi.fn(), playing: vi.fn(), error: vi.fn() };
	await createPlayer({ appendChild: (x: unknown) => x } as unknown as HTMLElement, 'id', on);
	return { on, events };
}

test('avisa de error si el iframe nunca queda listo', async () => {
	const { on } = await fakePlayer(() => 0);
	await vi.advanceTimersByTimeAsync(10000);
	expect(on.error).toHaveBeenCalledOnce();
});

test('no avisa de error si queda listo a tiempo', async () => {
	const { on, events } = await fakePlayer(() => 100);
	events.onReady();
	await vi.advanceTimersByTimeAsync(10000);
	expect(on.error).not.toHaveBeenCalled();
});

test('vuelve a avisar cuando la duración llega tarde', async () => {
	let duration = 0;
	const { on, events } = await fakePlayer(() => duration);
	events.onReady();
	expect(on.ready).toHaveBeenLastCalledWith(0);
	duration = 100;
	await vi.advanceTimersByTimeAsync(250);
	expect(on.ready).toHaveBeenLastCalledWith(100);
});
