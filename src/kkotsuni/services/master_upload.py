"""Bulk registration of master data from the request-data workbook (M1, M3~M6 sheets) — MIG-28.

A blank cell means "leave as it is". Rows whose values already match are counted as unchanged and not written.
Every write goes through the same functions as the screens. Unless ``apply`` is set, the work is rolled back
and only the counts are returned. Results carry sheet and row numbers, never the row contents.
"""

from decimal import Decimal, InvalidOperation

import psycopg

from kkotsuni.app.errors import BusinessError
from kkotsuni.db import repositories as repo
from kkotsuni.services import invoices, masters
from kkotsuni.services.common import day

CUSTOMER = {
    "거래처코드": "customer_code",
    "거래처명": "name",
    "사업자등록번호": "biz_reg_no",
    "담당자": "contact_name",
    "담당자 연락처": "contact_phone",
    "ERP 거래처코드": "erp_customer_code",
    "명세서 승인 필요": "approval_required",
}
PRODUCT = {
    "제품코드": "product_code",
    "제품명": "name",
    "규격": "spec",
    "단위": "unit",
    "과세구분": "tax_type",
    "ERP 품목코드": "erp_item_code",
    "포장단위": "pack_unit",
    "포장 입수(중량)": "pack_size",
    "기본 단가": "default_price",
}
SITE = {
    "거래처코드": "customer_code",
    "납품처명": "site_name",
    "주소": "address",
    "수령인": "receiver_name",
    "수령인 연락처": "receiver_phone",
    "기본 납품처": "is_default",
}
PRICE = {"거래처코드": "customer_code", "제품코드": "product_code", "단가": "unit_price", "적용 시작일": "effective_from"}
TAX = {"과세": "TAXABLE", "면세": "EXEMPT", "TAXABLE": "TAXABLE", "EXEMPT": "EXEMPT"}
SETTING_KEYS = {k.upper(): k for k in invoices.SUPPLIER_FIELDS}


class Rollback(Exception):
    pass


def same(old, new):
    if isinstance(old, bool) or old in (0, 1) and str(new) in ("0", "1", "true", "false"):
        return bool(old) == (str(new) in ("1", "true"))
    if isinstance(old, Decimal):
        try:
            return old == Decimal(str(new))
        except InvalidOperation:
            return False
    return str(old if old is not None else "") == str(new)


def mapped(values, columns):
    return {field: values[header] for header, field in columns.items() if header in values}


def master_row(db, table, columns, values):
    row = mapped(values, columns)
    key = masters.KEYS[table]
    if not row.get(key):
        raise BusinessError(f"{next(h for h, f in columns.items() if f == key)}은(는) 필수입니다")
    if "tax_type" in row:
        if row["tax_type"].upper() not in TAX and row["tax_type"] not in TAX:
            raise BusinessError("과세구분은 TAXABLE(과세) 또는 EXEMPT(면세)여야 합니다")
        row["tax_type"] = TAX.get(row["tax_type"].upper(), TAX.get(row["tax_type"]))
    if "approval_required" in row and row["approval_required"] not in ("0", "1"):
        raise BusinessError("명세서 승인 필요는 0 또는 1이어야 합니다")
    old = repo.get(db, table, key, row[key])
    if not old:
        masters.save(db, table, row)
        return "createdCount"
    changes = {
        k: v
        for k, v in row.items()
        if k != key and (not same(old.get(k), v) or (k == "tax_type" and old.get("tax_review_required")))
    }
    if not changes:
        return "unchangedCount"
    masters.save(db, table, changes, row[key])
    return "updatedCount"


def site_row(db, values):
    row = mapped(values, SITE)
    if not row.get("customer_code"):
        raise BusinessError("거래처코드는 필수입니다")
    if row.get("is_default", "0") not in ("0", "1"):
        raise BusinessError("기본 납품처는 0 또는 1이어야 합니다")
    if db.one(
        "SELECT 1 FROM delivery_site WHERE customer_code=%s AND site_name IS NOT DISTINCT FROM %s",
        (row["customer_code"], row.get("site_name")),
    ):
        return "unchangedCount"  # the same site name is never added twice; edit it on the customer screen
    masters.site(db, row["customer_code"], row)
    return "createdCount"


def price_row(db, values):
    row = mapped(values, PRICE)
    for header, field in PRICE.items():
        if not row.get(field):
            raise BusinessError(f"{header}은(는) 필수입니다")
    old = db.one(
        "SELECT unit_price FROM customer_price WHERE customer_code=%s AND product_code=%s AND effective_from=%s",
        (row["customer_code"], row["product_code"], day(row["effective_from"], "적용 시작일")),
    )
    if old and same(old["unit_price"], row["unit_price"]):
        return "unchangedCount"
    masters.price(db, row["customer_code"], row, upsert=True)
    return "updatedCount" if old else "createdCount"


def setting_row(db, values):
    key, value = values.get("설정 키", "").upper(), values.get("실제 값(기입)")
    if value is None:
        return "unchangedCount"  # the sample column is never read
    if key == "APPROVAL_AMOUNT_THRESHOLD":
        if invoices.threshold(db) is not None and same(invoices.threshold(db), value):
            return "unchangedCount"
        invoices.set_threshold(db, value)
        return "updatedCount"
    if key not in SETTING_KEYS:
        raise BusinessError(f"알 수 없는 설정 키입니다: {key or '(빈칸)'}")
    field = SETTING_KEYS[key]
    stored = db.one("SELECT value FROM system_setting WHERE key=%s", (key,))
    if stored and stored["value"] == value:
        return "unchangedCount"
    invoices.set_supplier(db, {field: value})
    return "updatedCount" if stored and stored["value"] else "createdCount"


# Order matters: prices and delivery sites refer to customers and products registered from the same file.
HANDLERS = [
    ("M1", setting_row),
    ("M3", lambda db, v: master_row(db, "customer", CUSTOMER, v)),
    ("M5", lambda db, v: master_row(db, "product", PRODUCT, v)),
    ("M4", site_row),
    ("M6", price_row),
]


def run(db, sheets, apply=False):
    result = {"applied": bool(apply), "sheets": [], "errors": []}
    try:
        with db.tx():
            for prefix, handler in HANDLERS:
                if prefix not in sheets:
                    continue
                counts = {"sheet": sheets[prefix]["title"], "createdCount": 0, "updatedCount": 0, "unchangedCount": 0, "errorCount": 0}
                for row in sheets[prefix]["rows"]:
                    try:
                        with db.tx():  # savepoint: one rejected row does not undo the others
                            counts[handler(db, row["values"])] += 1
                    except (BusinessError, psycopg.IntegrityError, psycopg.DataError) as exc:
                        counts["errorCount"] += 1
                        result["errors"].append(
                            {
                                "sheet": sheets[prefix]["title"],
                                "rowNumber": row["rowNumber"],
                                "reason": str(exc) if isinstance(exc, BusinessError) else "입력값이 데이터 제약을 만족하지 않습니다",
                            }
                        )
                result["sheets"].append(counts)
            if not apply:
                raise Rollback
    except Rollback:
        pass
    result["message"] = (
        "반영했습니다."
        if apply
        else "미리보기입니다. 아무것도 바뀌지 않았습니다. 결과를 확인한 뒤 '반영'을 선택해 다시 올리세요."
    )
    if "M2" in sheets:
        result["message"] += " M2_사용자는 비밀번호가 필요해 사용자 화면에서 등록합니다."
    return result
