begin;

create table receipt_app.payment_requests (
    id uuid primary key,
    sender_id uuid not null references receipt_app.profiles on delete cascade,
    recipient_id uuid not null references receipt_app.profiles on delete cascade,
    amount_vnd bigint not null check (amount_vnd between 1 and 9999999999999),
    note text not null check (char_length(note) <= 25),
    bank_bin text not null check (bank_bin ~ '^[0-9]{6}$'),
    bank_account text not null check (bank_account collate "C" ~ '^[!-~]{1,19}$'),
    created_at timestamptz not null default now(),
    check (sender_id <> recipient_id)
);

create index payment_requests_inbox on receipt_app.payment_requests (recipient_id, created_at desc, id desc);
create index payment_requests_sender on receipt_app.payment_requests (sender_id);
alter table receipt_app.payment_requests enable row level security;

commit;
