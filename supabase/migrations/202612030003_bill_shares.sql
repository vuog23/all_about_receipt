begin;

create table receipt_app.bill_shares (
    sender_id uuid not null references receipt_app.profiles on delete cascade,
    id uuid not null,
    request_digest bytea not null check (octet_length(request_digest) = 32),
    primary key (sender_id, id)
);
alter table receipt_app.bill_shares enable row level security;

commit;
