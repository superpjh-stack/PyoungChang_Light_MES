"""Post-office parcel layout (4·5번 택배취합 양식) and tracking-number reply (MIG-30).

The merged-shipment rule is read from the company's 5번 example and is an assumption until the
floor confirms it (업무분석 8장 '합배송 판정 기준'):
- one label per recipient (업체·이름·핸드폰·주소) and ship date;
- a product marked `ship_alone` (e.g. 절임배추 20kg) gets one label per unit, quantity 1;
- two or more other products for the same recipient share one label: names joined with '+',
  quantity 1 ('×n' is added to a name ordered more than once);
- a single other product keeps its own label and its quantity.
"""

import re
from collections import OrderedDict
from decimal import Decimal

from kkotsuni.app.errors import BusinessError
from kkotsuni.integrations import source_files
from kkotsuni.services.common import day

HEADERS = ["운송장번호", "업체", "날짜", "이름", "핸드폰", "연락처2", "주 소2", "품명", "수량", "배송메세지", "규격", "박스코드", "우편번호", "비고"]
SHIPPED_STATUSES = ("SHIP_ORDERED", "SHIPPED", "INVOICED")


def digits(value):
    return re.sub(r"\D", "", str(value or ""))


def compact(value):
    return re.sub(r"\s+", "", str(value or "")).lower()


def delivery_message(note):
    """The order note without MES bookkeeping tags such as '[원본행 #12]' or past-tracking remarks."""
    text = re.sub(r"\[[^\]]*\]", "", str(note or ""))
    text = re.sub(r"송장:\s*\S+\s*\(과거 배송자료, 재출고 전 확인\)", "", text)
    return re.sub(r"\s+", " ", text).strip()


def product_label(name, spec, parcel_name=None):
    if str(parcel_name or "").strip():
        return str(parcel_name).strip()
    name, spec = str(name or "").strip(), str(spec or "").strip()
    return name if not spec or compact(spec) in compact(name) else f"{name} {spec}"


def recipient_key(line):
    return (
        compact(line["customer_name"]),
        compact(line["receiver_name"]),
        digits(line["receiver_phone"]),
        compact(line["delivery_address"]),
    )


def quantity_text(qty):
    qty = Decimal(qty)
    return int(qty) if qty == int(qty) else qty


def pack(lines):
    """Turn order lines (one recipient may span several orders) into post-office label rows."""
    groups = OrderedDict()
    for line in lines:
        groups.setdefault(recipient_key(line), []).append(line)
    rows = []
    for group in groups.values():
        first = group[0]
        messages = list(OrderedDict.fromkeys(m for m in (delivery_message(l["note"]) for l in group) if m))
        phone2 = next((l["receiver_phone2"] for l in group if l.get("receiver_phone2")), "")
        base = {
            "customer_name": first["customer_name"],
            "ship_date": first["ship_date"],
            "receiver_name": first["receiver_name"] or "",
            "receiver_phone": first["receiver_phone"] or "",
            "receiver_phone2": phone2 or "",
            "delivery_address": first["delivery_address"] or "",
            "message": " / ".join(messages),
        }
        alone = [l for l in group if l["ship_alone"]]
        others = [l for l in group if not l["ship_alone"]]
        for line in alone:
            qty = Decimal(line["quantity"])
            if qty != int(qty):
                raise BusinessError(f"{line['order_no']} {line['label']}: 단독 포장 제품의 수량은 정수여야 합니다", 422)
            for _ in range(int(qty)):
                rows.append({**base, "label": line["label"], "quantity": 1, "order_nos": [line["order_no"]]})
        if len(others) == 1:
            line = others[0]
            rows.append({**base, "label": line["label"], "quantity": quantity_text(line["quantity"]), "order_nos": [line["order_no"]]})
        elif others:
            names = [
                l["label"] if Decimal(l["quantity"]) == 1 else f"{l['label']}×{quantity_text(l['quantity'])}" for l in others
            ]
            rows.append(
                {
                    **base,
                    "label": "+".join(names),
                    "quantity": 1,
                    "order_nos": list(OrderedDict.fromkeys(l["order_no"] for l in others)),
                }
            )
    return rows


def lines(db, ship_date):
    return db.q(
        """SELECT o.order_no, o.receiver_name, o.receiver_phone, o.receiver_phone2, o.delivery_address, o.note,
                  c.name AS customer_name, s.ship_date, p.name AS product_name, p.spec AS product_spec, p.parcel_name,
                  p.ship_alone, SUM(src.allocated_qty) AS quantity, MIN(src.order_line_no) AS line_no
           FROM ship_order s
           JOIN ship_order_dtl d ON d.ship_order_no=s.ship_order_no
           JOIN ship_order_src src ON src.ship_order_dtl_id=d.ship_order_dtl_id
           JOIN order_hdr o ON o.order_no=src.order_no
           JOIN customer c ON c.customer_code=o.customer_code
           JOIN product p ON p.product_code=d.product_code
           WHERE s.ship_date=%s AND o.ship_method='택배' AND o.status = ANY(%s)
           GROUP BY o.order_no, c.customer_code, s.ship_date, p.product_code
           ORDER BY c.name, o.order_no, MIN(src.order_line_no)""",
        (day(ship_date, "출고일"), list(SHIPPED_STATUSES)),
    )


def build(db, ship_date):
    return pack([{**l, "label": product_label(l["product_name"], l["product_spec"], l["parcel_name"])} for l in lines(db, ship_date)])


def postal(db, ship_date):
    """Screen summary of the label rows; phone numbers and addresses stay in the downloaded file."""
    rows = build(db, ship_date)
    return [
        {
            "업체": r["customer_name"],
            "이름": r["receiver_name"],
            "품명": r["label"],
            "수량": r["quantity"],
            "orderNos": ", ".join(r["order_nos"]),
        }
        for r in rows
    ]


def postal_workbook(db, ship_date):
    from kkotsuni.integrations.excel import workbook

    rows = build(db, ship_date)
    if not rows:
        raise BusinessError("이 출고일에 출고지시된 택배 수주가 없습니다", 404)
    values = [
        [
            "",
            r["customer_name"],
            r["ship_date"],
            r["receiver_name"],
            r["receiver_phone"],
            r["receiver_phone2"],
            r["delivery_address"],
            r["label"],
            r["quantity"],
            r["message"],
            "",
            "",
            "",
            "",
        ]
        for r in rows
    ]
    return workbook(HEADERS, values, "우체국")


# ---- tracking-number reply ------------------------------------------------------------------

REPLY = {
    "tracking_no": source_files.ALIASES["tracking_no"],
    "customer_name": ["업체", "업체명", "거래처명"],
    "ship_date": ["날짜", "출고일", "출고예정일"],
    "receiver_name": source_files.ALIASES["receiver_name"],
    "receiver_phone": source_files.ALIASES["receiver_phone"],
    "delivery_address": source_files.ALIASES["delivery_address"],
    "label": ["품명", "상품명", "품목"],
}


def reply_rows(content, filename):
    for sheet, rows in source_files.sheets(content, filename):
        for i, row in enumerate(rows[:10]):
            names = [source_files.key(v) for v in row]
            columns = {
                field: next((names.index(source_files.key(a)) for a in aliases if source_files.key(a) in names), None)
                for field, aliases in REPLY.items()
            }
            if columns["tracking_no"] is not None and columns["receiver_name"] is not None:
                for number, cells in enumerate(rows[i + 1 :], i + 2):
                    values = {
                        k: source_files.text(cells[j]) if j is not None and j < len(cells) else "" for k, j in columns.items()
                    }
                    if any(values.values()):
                        values["ship_date"] = source_files.date_value(values["ship_date"])
                        yield sheet, number, values
                break


def register_tracking(db, content, filename, actor=None):
    """Attach returned tracking numbers to the orders of the same recipient and ship date."""
    if not content:
        raise BusinessError("송장번호가 입력된 우체국 양식 파일을 선택해 주세요")
    result = {"registered": 0, "alreadyRegistered": 0, "skipped": [], "linkedOrders": []}
    parsed = list(reply_rows(content, filename))
    if not parsed:
        raise BusinessError("운송장번호·이름 열을 찾지 못했습니다. 우체국 양식(운송장번호, 업체, 날짜, 이름, …)을 올려 주세요")
    candidates = {}
    for sheet, number, v in parsed:
        where = f"{sheet} {number}행"
        tracking = v["tracking_no"].strip()
        if not tracking:
            result["skipped"].append({"row": where, "reason": "운송장번호가 비어 있습니다"})
            continue
        if not v["ship_date"]:
            result["skipped"].append({"row": where, "reason": "날짜가 없거나 형식이 다릅니다"})
            continue
        if v["ship_date"] not in candidates:
            candidates[v["ship_date"]] = lines(db, v["ship_date"])
        key = (compact(v["customer_name"]), compact(v["receiver_name"]), digits(v["receiver_phone"]), compact(v["delivery_address"]))
        matched = [l for l in candidates[v["ship_date"]] if recipient_key(l) == key]
        if not v["customer_name"]:
            matched = [l for l in candidates[v["ship_date"]] if recipient_key(l)[1:] == key[1:]]
        orders = list(OrderedDict.fromkeys(l["order_no"] for l in matched))
        if not orders:
            result["skipped"].append({"row": where, "reason": "같은 날짜·업체·수취인(이름·핸드폰·주소)의 출고지시 택배 수주가 없습니다"})
            continue
        if len({l["customer_name"] for l in matched}) > 1:
            result["skipped"].append({"row": where, "reason": "업체가 비어 있고 같은 수취인이 여러 업체에 있습니다"})
            continue
        for order in orders:
            inserted = db.one(
                """INSERT INTO order_parcel(order_no,ship_date,tracking_no,label_text,registered_by)
                   VALUES (%s,%s,%s,%s,%s) ON CONFLICT (order_no,tracking_no) DO NOTHING RETURNING id""",
                (order, v["ship_date"], tracking, v["label"] or None, actor),
            )
            if inserted:
                result["registered"] += 1
            else:
                result["alreadyRegistered"] += 1
            if order not in result["linkedOrders"]:
                result["linkedOrders"].append(order)
    return result


def for_order(db, order_no):
    return db.q(
        "SELECT tracking_no, ship_date, label_text, registered_by, created_at FROM order_parcel WHERE order_no=%s ORDER BY id",
        (order_no,),
    )


# ---- per-customer reply (송장회신) ----------------------------------------------------------
# The common order form (1번 업체발주서) leaves column A '송장번호(공란)' for the company to fill. The reply
# goes back to each customer in that same layout: one row per order line, as the customer wrote it, with
# the tracking numbers of its order. Several boxes for one order are joined with ', '.

REPLY_HEADERS = ["송장번호", "업체명", "출고일", "수취인명", "수취인 전화번호", "수취인 전화번호2", "주소", "품명", "수량",
                 "배송메세지", "규격", "포장재"]


def reply_lines(db, ship_date, customer_code=None):
    ship_date = day(ship_date, "출고일")
    return db.q(
        """SELECT c.customer_code, c.name AS customer_name, o.order_no, o.receiver_name, o.receiver_phone,
                  o.receiver_phone2, o.delivery_address, o.note, l.line_no, l.raw_product_name, l.spec, l.quantity,
                  (SELECT string_agg(DISTINCT p.tracking_no, ', ') FROM order_parcel p
                    WHERE p.order_no=o.order_no AND p.ship_date=%(day)s) AS tracking
           FROM order_hdr o
           JOIN customer c ON c.customer_code=o.customer_code
           JOIN order_dtl l ON l.order_no=o.order_no
           WHERE o.ship_method='택배' AND o.status = ANY(%(statuses)s)
             AND (%(customer)s::text IS NULL OR o.customer_code=%(customer)s)
             AND EXISTS (SELECT 1 FROM ship_order s
                         JOIN ship_order_dtl d ON d.ship_order_no=s.ship_order_no
                         JOIN ship_order_src src ON src.ship_order_dtl_id=d.ship_order_dtl_id
                         WHERE s.ship_date=%(day)s AND src.order_no=o.order_no AND src.order_line_no=l.line_no)
           ORDER BY c.name, o.order_no, l.line_no""",
        {"day": ship_date, "statuses": list(SHIPPED_STATUSES), "customer": customer_code or None},
    )


def replies(db, ship_date):
    """Per customer: how many lines of the day's parcel orders already carry a tracking number."""
    summary = OrderedDict()
    for line in reply_lines(db, ship_date):
        row = summary.setdefault(line["customer_code"], {
            "customer_code": line["customer_code"], "업체": line["customer_name"], "orders": set(),
            "줄": 0, "송장번호 있음": 0, "송장번호 없음": 0})
        row["orders"].add(line["order_no"])
        row["줄"] += 1
        row["송장번호 있음" if line["tracking"] else "송장번호 없음"] += 1
    return [{**{k: v for k, v in r.items() if k != "orders"}, "수주": len(r["orders"])} for r in summary.values()]


def reply_workbook(db, ship_date, customer_code):
    from kkotsuni.integrations.excel import workbook

    rows = reply_lines(db, ship_date, customer_code)
    if not rows:
        raise BusinessError("이 출고일에 이 거래처의 출고지시된 택배 수주가 없습니다", 404)
    values = [
        [
            r["tracking"] or "",
            r["customer_name"],
            day(ship_date, "출고일"),
            r["receiver_name"] or "",
            r["receiver_phone"] or "",
            r["receiver_phone2"] or "",
            r["delivery_address"] or "",
            r["raw_product_name"] or "",
            quantity_text(r["quantity"]),
            delivery_message(r["note"]),
            r["spec"] or "",
            "",
        ]
        for r in rows
    ]
    return rows[0]["customer_name"], workbook(REPLY_HEADERS, values, "발주서")
