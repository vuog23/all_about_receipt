begin;

alter table receipt_app.receipts
    add column ocr_rows jsonb not null default '[]'::jsonb,
    add constraint receipts_ocr_rows_array_check check (jsonb_typeof(ocr_rows) = 'array');

commit;
