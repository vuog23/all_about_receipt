begin;

create table receipt_app.bill_records (
    owner_id uuid not null references receipt_app.profiles on delete cascade,
    id uuid not null,
    created_at timestamptz not null default now(),
    snapshot jsonb not null check (jsonb_typeof(snapshot) = 'object'),
    primary key (owner_id, id)
);

create index bill_records_history on receipt_app.bill_records (owner_id, created_at desc, id desc);
alter table receipt_app.bill_records enable row level security;

commit;
