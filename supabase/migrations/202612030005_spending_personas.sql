begin;

create table receipt_app.spending_personas (
    owner_key bytea not null,
    period text not null check (period = 'all' or period ~ '^[0-9]{4}-[0-9]{2}$'),
    profile jsonb not null check (jsonb_typeof(profile) = 'object'),
    generated_at timestamptz not null,
    primary key (owner_key, period)
);

alter table receipt_app.spending_personas enable row level security;

commit;
