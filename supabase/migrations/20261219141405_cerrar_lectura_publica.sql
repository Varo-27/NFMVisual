drop policy "lectura publica de episodios" on public.episodios;
drop policy "lectura publica de referencias confirmadas" on public.referencias;
revoke all on public.episodios, public.referencias from anon, authenticated;
