-- Voces normalizadas en dos tablas: `personas` (quién es) y `huellas` (cómo suena en
-- cada episodio). Una persona tiene tantas huellas como episodios en los que sale.
-- `huellas` sustituye a `hablantes` y a `clips`: una fila por voz y episodio, con la
-- huella de un solo fragmento largo en que habla sola.
--
-- Nombres en toda la base de datos: tablas en plural, clave `id`, claves ajenas
-- `<singular>_id`, fechas `<participio>_en` y `estado` para lo que se revisa a mano.

create table public.huellas (
  id bigint generated always as identity primary key,
  -- Nula mientras no se sepa de quién es la voz.
  persona_id bigint references public.personas (id) on delete set null,
  episodio_id bigint not null references public.episodios (id) on delete cascade,
  -- SPEAKER_XX en la transcripción de ese episodio.
  etiqueta text not null,
  -- El fragmento, en segundos: para escucharlo en YouTube al revisar.
  inicio real check (inicio >= 0),
  fin real,
  -- Nula si no habla sola el tiempo suficiente (sintonía, público...).
  huella extensions.vector(256),
  -- Cuánto habla en todo el episodio.
  segundos real check (segundos >= 0),
  origen text check (origen in ('voz', 'contexto', 'manual')),
  confianza real check (confianza between 0 and 1),
  -- descartada: no es de nadie (sintonía, ruido, dos voces mezcladas).
  estado text not null default 'dudosa' check (estado in ('dudosa', 'confirmada', 'descartada')),
  creado_en timestamptz not null default now(),
  unique (episodio_id, etiqueta),
  check (fin > inicio)
);

create index huellas_persona_id_idx on public.huellas (persona_id);

insert into public.huellas (persona_id, episodio_id, etiqueta, huella, segundos, origen, confianza, estado)
select persona_id, episodio_id, etiqueta, huella, segundos, origen, confianza, estado
from public.hablantes order by id;

drop table public.clips;
drop table public.hablantes;

alter table public.huellas enable row level security;
revoke all on table public.huellas from anon, authenticated;
grant select, insert, update, delete on table public.huellas to service_role, pipeline;
create policy "pipeline gestiona huellas" on public.huellas for all to pipeline using (true) with check (true);

-- Era la única columna con el `id` delante.
alter table public.trabajos rename column id_externo to externo_id;
