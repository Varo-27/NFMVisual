-- Clips de voz de cada hablante: unos segundos de voz limpia con su propia huella.
-- Sirven para revisar escuchando (el vídeo de YouTube en ese segundo) y para que la
-- biblioteca de voces de cada persona cubra micros y momentos distintos.

-- Parecido medio entre los clips de un hablante: si es bajo, pyannote seguramente
-- juntó dos voces en la misma etiqueta.
alter table public.hablantes add column coherencia real check (coherencia between -1 and 1);

create table public.clips (
  id bigint generated always as identity primary key,
  hablante_id bigint not null references public.hablantes (id) on delete cascade,
  inicio real not null check (inicio >= 0),
  fin real not null,
  huella extensions.vector(256) not null,
  -- Solo si al escucharlo resulta ser otra persona que la del hablante: manda
  -- sobre hablantes.persona_id.
  persona_id bigint references public.personas (id) on delete set null,
  estado text not null default 'dudosa' check (estado in ('dudosa', 'confirmada', 'descartada')),
  creado_en timestamptz not null default now(),
  check (fin > inicio)
);

create index clips_hablante_id_idx on public.clips (hablante_id);
create index clips_persona_id_idx on public.clips (persona_id);

alter table public.clips enable row level security;
revoke all on table public.clips from anon, authenticated;
grant select, insert, update, delete on table public.clips to service_role, pipeline;
create policy "pipeline gestiona clips" on public.clips for all to pipeline using (true) with check (true);
