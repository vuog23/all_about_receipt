begin;

create schema if not exists receipt_app;
revoke all on schema receipt_app from public;

create table receipt_app.receipts (
    id uuid primary key default gen_random_uuid(),
    owner_key bytea not null check (octet_length(owner_key) = 32),
    image_digest bytea not null check (octet_length(image_digest) = 32),
    created_at timestamptz not null default now(),
    transaction_data jsonb not null check (jsonb_typeof(transaction_data) = 'object'),
    validation jsonb not null check (jsonb_typeof(validation) = 'object'),
    tag text,
    unique (owner_key, image_digest)
);

create index receipts_browser_history
    on receipt_app.receipts (owner_key, created_at desc, id desc);

alter table receipt_app.receipts enable row level security;

commit;
