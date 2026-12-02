import csv
from datetime import date
from decimal import Decimal
from io import StringIO

from kkotsuni.app.errors import BusinessError
from kkotsuni.db import repositories as repo
from kkotsuni.services import invoices
from kkotsuni.services.common import day

# Values an export column can hold. The company's ERP import layout is not confirmed yet (MIG-28), so the
# column order, header text, encoding and date format are settings; the default below is the original file.
FIELDS = {
    "invoice_no": lambda i, c, l, p: i["invoice_no"],
    "invoice_date": lambda i, c, l, p: i["invoice_date"],
    "customer_code": lambda i, c, l, p: i["customer_code"],
    "erp_customer_code": lambda i, c, l, p: c["erp_customer_code"] or "",
    "customer_name": lambda i, c, l, p: c["name"],
    "customer_biz_reg_no": lambda i, c, l, p: c["biz_reg_no"] or "",
    "product_code": lambda i, c, l, p: l["product_code"],
    "erp_item_code": lambda i, c, l, p: p["erp_item_code"] or "",
    "product_name": lambda i, c, l, p: p["name"],
    "spec": lambda i, c, l, p: l["spec"] or "",
    "quantity": lambda i, c, l, p: l["quantity"],
    "unit": lambda i, c, l, p: l["unit"] or "",
    "unit_price": lambda i, c, l, p: l["unit_price"],
    "supply_amount": lambda i, c, l, p: l["supply_amount"],
    "tax_amount": lambda i, c, l, p: l["tax_amount"],
    "line_total": lambda i, c, l, p: l["supply_amount"] + l["tax_amount"],
    "tax_type": lambda i, c, l, p: l["tax_type"],
    "order_no": lambda i, c, l, p: l["order_no"] or "",
    "ship_order_no": lambda i, c, l, p: l["ship_order_no"] or "",
}
DEFAULT_COLUMNS = [
    ("명세서번호", "invoice_no"),
    ("거래일자", "invoice_date"),
    ("거래처코드", "customer_code"),
    ("ERP거래처코드", "erp_customer_code"),
    ("품목코드", "product_code"),
    ("ERP품목코드", "erp_item_code"),
    ("규격", "spec"),
    ("수량", "quantity"),
    ("단위", "unit"),
    ("단가", "unit_price"),
    ("공급가액", "supply_amount"),
    ("세액", "tax_amount"),
    ("과세구분", "tax_type"),
]
HEADERS = [header for header, _ in DEFAULT_COLUMNS]
ENCODINGS = ("utf-8", "utf-8-sig", "cp949")
DATE_FORMATS = {"YYYY-MM-DD": "%Y-%m-%d", "YYYYMMDD": "%Y%m%d", "YYYY/MM/DD": "%Y/%m/%d"}
SETTINGS = {"erp_columns": "ERP_EXPORT_COLUMNS", "erp_encoding": "ERP_EXPORT_ENCODING", "erp_date_format": "ERP_EXPORT_DATE_FORMAT"}


def parse_columns(text):
    """'header=field' pairs separated by commas or new lines, in file order."""
    columns = []
    for item in str(text or "").replace("\n", ",").split(","):
        if not item.strip():
            continue
        header, sep, field = item.partition("=")
        header, field = header.strip(), field.strip()
        if not sep or not header or field not in FIELDS:
            raise BusinessError(
                f"ERP 파일 열은 '헤더=항목' 형식이어야 합니다: {item.strip()} (쓸 수 있는 항목: {', '.join(FIELDS)})"
            )
        columns.append((header, field))
    return columns


def export_format(db):
    rows = db.q("SELECT key,value FROM system_setting WHERE key = ANY(%s)", (list(SETTINGS.values()),))
    stored = {r["key"]: r["value"] or "" for r in rows}
    columns = parse_columns(stored.get("ERP_EXPORT_COLUMNS")) or DEFAULT_COLUMNS
    return {
        "erp_columns": ", ".join(f"{header}={field}" for header, field in columns),
        "erp_encoding": stored.get("ERP_EXPORT_ENCODING") or "utf-8",
        "erp_date_format": stored.get("ERP_EXPORT_DATE_FORMAT") or "YYYY-MM-DD",
    }


def set_export_format(db, data):
    values = {}
    if "erp_columns" in data:
        columns = parse_columns(data["erp_columns"])
        values["erp_columns"] = ", ".join(f"{header}={field}" for header, field in columns)  # empty = default
    if data.get("erp_encoding") not in (None, ""):
        if data["erp_encoding"] not in ENCODINGS:
            raise BusinessError(f"문자 인코딩은 {', '.join(ENCODINGS)} 중 하나여야 합니다")
        values["erp_encoding"] = data["erp_encoding"]
    if data.get("erp_date_format") not in (None, ""):
        if data["erp_date_format"] not in DATE_FORMATS:
            raise BusinessError(f"날짜 형식은 {', '.join(DATE_FORMATS)} 중 하나여야 합니다")
        values["erp_date_format"] = data["erp_date_format"]
    for field, value in values.items():
        db.x(
            """INSERT INTO system_setting(key,value) VALUES (%s,%s)
               ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value""",
            (SETTINGS[field], value),
        )
    return export_format(db)


def csv_file(db, no):
    invoice = invoices.get(db, no)
    customer = repo.require(db, "customer", "customer_code", invoice["customer_code"])
    layout = export_format(db)
    columns = parse_columns(layout["erp_columns"])
    buf = StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([header for header, _ in columns])

    def cell(value):
        if isinstance(value, Decimal):
            return format(value, "f").rstrip("0").rstrip(".") if "." in format(value, "f") else str(value)
        if isinstance(value, date):
            return value.strftime(DATE_FORMATS[layout["erp_date_format"]])
        return value

    for line in invoice["lines"]:
        product = repo.require(db, "product", "product_code", line["product_code"])
        writer.writerow([cell(FIELDS[field](invoice, customer, line, product)) for _, field in columns])
    try:
        return buf.getvalue().encode(layout["erp_encoding"])
    except UnicodeEncodeError:
        raise BusinessError(f"{layout['erp_encoding']}로 쓸 수 없는 글자가 있어 ERP 파일을 만들 수 없습니다", 422)


def send(db, no, retry=False):
    row = repo.require(db, "invoice_hdr", "invoice_no", no, "거래명세서", lock=True)
    if retry and row["erp_send_status"] != "FAILED":
        raise BusinessError("전송 실패 상태의 명세서만 재전송할 수 있습니다", 409)
    if row["status"] != "ISSUED":
        raise BusinessError("발행(ISSUED)된 명세서만 ERP로 전송할 수 있습니다", 409)
    if row["erp_send_status"] == "SUCCESS":
        raise BusinessError("이미 ERP 전송이 성공한 명세서입니다", 409)
    state = invoices.approval(db, no)
    if state["required"] and not state["approved"]:
        raise BusinessError("승인이 필요한 명세서입니다. 먼저 승인 후 ERP로 전송하세요", 409)
    csv_file(db, no)
    repo.update(
        db,
        "invoice_hdr",
        "invoice_no",
        no,
        {"erp_send_status": "SENDING", "erp_error_message": None},
        ("erp_send_status", "erp_error_message"),
        timestamp=True,
    )
    return {**invoices.get(db, no), "transmission": {"filename": f"{no}_erp_import.csv"}}


def confirm(db, no, data):
    row = repo.require(db, "invoice_hdr", "invoice_no", no, "거래명세서", lock=True)
    if row["erp_send_status"] != "SENDING":
        raise BusinessError("전송중 상태의 명세서만 결과를 확정할 수 있습니다", 409)
    success = data.get("success")
    if success not in (True, False, "true", "false", "1", "0", 1, 0):
        raise BusinessError("success는 참/거짓이어야 합니다")
    success = success in (True, "true", "1", 1)
    if not success and not data.get("error_message"):
        raise BusinessError("실패 처리 시 error_message가 필요합니다")
    values = {
        "erp_send_status": "SUCCESS" if success else "FAILED",
        "erp_error_message": None if success else data["error_message"],
    }
    if success:
        values["erp_invoice_no"] = data.get("erp_invoice_no")
    repo.update(db, "invoice_hdr", "invoice_no", no, values, tuple(values), timestamp=True)
    return invoices.get(db, no)


def batch(db, date):
    rows = db.q(
        "SELECT invoice_no FROM invoice_hdr WHERE invoice_date=%s AND status='ISSUED' AND erp_send_status IN ('PENDING','FAILED') ORDER BY invoice_no",
        (day(date, "invoice_date"),),
    )
    result = []
    for row in rows:
        no = row["invoice_no"]
        try:
            with db.tx():
                sent = send(db, no)
                result.append(
                    {"invoice_no": no, "filename": sent["transmission"]["filename"], "status": sent["erp_send_status"]}
                )
        except BusinessError as exc:
            result.append({"invoice_no": no, "error": str(exc)})
    return result


# ---- ERP 판매입력 upload sheet (케이렙 「1.파일입력」, MIG-30) -----------------------------------


def sales_entries(db, invoice_nos):
    """One ERP sales line per statement line; '번호' groups the lines of one statement."""
    entries, missing = [], []
    for number, no in enumerate(invoice_nos, 1):
        invoice = invoices.get(db, no)
        customer = repo.require(db, "customer", "customer_code", invoice["customer_code"])
        if not customer["erp_customer_code"]:
            missing.append(f"{customer['name']}({customer['customer_code']})의 ERP 거래처코드")
        for line in invoice["lines"]:
            product = repo.require(db, "product", "product_code", line["product_code"])
            if not product["erp_item_code"]:
                missing.append(f"{product['name']}({product['product_code']})의 ERP 품목코드")
            source = line["order_no"] and db.one(
                """SELECT d.raw_product_name, o.receiver_name FROM order_dtl d JOIN order_hdr o USING(order_no)
                   WHERE d.order_no=%s AND d.product_code=%s ORDER BY d.line_no LIMIT 1""",
                (line["order_no"], line["product_code"]),
            )
            entries.append(
                {
                    "date": invoice["invoice_date"],
                    "number": number,
                    "erp_customer_code": customer["erp_customer_code"] or "",
                    "customer_name": customer["name"],
                    "erp_item_code": product["erp_item_code"] or "",
                    # As in the company sheet: the item name the customer sent, the recipient as line note.
                    "item_name": (source or {}).get("raw_product_name") or product["name"],
                    "spec": line["spec"] or product["spec"],
                    "quantity": line["quantity"],
                    "unit_price": line["unit_price"],
                    "supply_amount": line["supply_amount"],
                    "tax_amount": line["tax_amount"],
                    "line_note": (source or {}).get("receiver_name") or "",
                }
            )
    if missing:
        unique = list(dict.fromkeys(missing))
        raise BusinessError(
            "ERP 판매입력 파일을 만들 수 없습니다. 기준정보에 다음 값을 먼저 등록하세요: " + ", ".join(unique[:10])
            + (f" 외 {len(unique) - 10}건" if len(unique) > 10 else ""),
            422,
        )
    return entries


def sales_input(db, invoice_date=None, invoice_no=None):
    from kkotsuni.integrations import erp_sales

    if invoice_no:
        repo.require(db, "invoice_hdr", "invoice_no", invoice_no, "거래명세서")
        numbers = [invoice_no]
    else:
        # The day's statements already passed the send checks (issued, approved) in the batch step.
        rows = db.q(
            "SELECT invoice_no FROM invoice_hdr WHERE invoice_date=%s AND status='ISSUED' AND erp_send_status='SENDING' ORDER BY invoice_no",
            (day(invoice_date, "거래일"),),
        )
        numbers = [r["invoice_no"] for r in rows]
        if not numbers:
            raise BusinessError("이 거래일에 ERP 전송중(파일 생성 완료)인 명세서가 없습니다. 먼저 일 마감 ERP 파일 일괄 생성을 실행하세요", 404)
    return erp_sales.workbook(sales_entries(db, numbers), invoices.supplier(db))
