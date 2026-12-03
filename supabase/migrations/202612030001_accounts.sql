begin;

create table receipt_app.profiles (
    user_id uuid primary key references auth.users(id) on delete cascade,
    display_name text not null default 'Thành viên',
    phone text check (phone ~ '^\+[1-9][0-9]{7,14}$'),
    bank_bin text check (bank_bin ~ '^[0-9]{6}$'),
    bank_account text check (bank_account collate "C" ~ '^[!-~]{1,19}$'),
    check ((bank_bin is null) = (bank_account is null))
);
create index profiles_phone on receipt_app.profiles (phone) where phone is not null;

create table receipt_app.account_sessions (
    token_digest bytea primary key check (octet_length(token_digest) = 32),
    user_id uuid not null references receipt_app.profiles on delete cascade,
    expires_at timestamptz not null
);
create index account_sessions_expires on receipt_app.account_sessions (expires_at);

create table receipt_app.friendships (
    first_user uuid references receipt_app.profiles on delete cascade,
    second_user uuid references receipt_app.profiles on delete cascade,
    requested_by uuid not null,
    accepted boolean not null default false,
    primary key (first_user, second_user),
    check (first_user < second_user),
    check (requested_by in (first_user, second_user))
);
create index friendships_second_user on receipt_app.friendships (second_user);

create table receipt_app.social_limits (
    user_id uuid primary key references receipt_app.profiles on delete cascade,
    window_start timestamptz not null,
    attempts integer not null
);

alter table receipt_app.profiles enable row level security;
alter table receipt_app.account_sessions enable row level security;
alter table receipt_app.friendships enable row level security;
alter table receipt_app.social_limits enable row level security;

commit;
