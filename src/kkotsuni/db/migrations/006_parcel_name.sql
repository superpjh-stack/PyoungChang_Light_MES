-- MIG-31: the short product name printed on parcel labels (케이렙업로드_종합 「4.참조」 N열 '자사 상품명').
-- Additive only. Empty means the product name (and spec) is used as before.
ALTER TABLE product ADD COLUMN IF NOT EXISTS parcel_name TEXT;
