"""Apply the company's current order/shipping workbooks as MES data (MIG-31).

Files (현행자료/종합) and what is taken from each:
- 2. 케이렙업로드_종합.xlsx
  「4.참조」 C·D·E  거래처 상품명 → ERP 품목코드·단가 (what the ERP sale uses)
            G·H·I  업체명 → ERP 거래처코드;  M·N  거래처 상품명 → 자사 상품명 (what the parcel label uses)
  「1.파일입력」 N1:O7  extra 업체명 → ERP 거래처코드;  rows 9~  the ERP lines the company produced (check only)
  「2.발주서(수동-업로드)」  the orders, already copied from 1번 발주서 D~J (B 업체명, C 출고일)
- 4. 택배취합 양식 / 5. 합배송 처리 양식 「우체국」  before/after merged shipment: which products are packed alone,
  and the expected labels (check only)
- 3. 종합 가공방식.xlsx  the order of work this follows; 1번 is the empty order form (no rows).

The order of work (3번 B3) maps to MES as: 발주서 → 수주 등록(가져오기) → 확정 → 출고지시 → 우체국 양식(합배송).
ERP 판매입력 in the MES is made from issued statements (MIG-30), so here the ERP lines are only compared with
the order lines; no shipment result or statement is invented.
"""

import re
from collections import Counter, OrderedDict
from datetime import datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO

from openpyxl import Workbook, load_workbook

from kkotsuni.app.errors import BusinessError
from kkotsuni.integrations.source_files import key, text
from kkotsuni.services import parcels, source_data
from kkotsuni.services.operations import invoke

ORDER_SHEET = "2.발주서(수동-업로드)"
SOURCE_NAME = "2. 케이렙업로드_종합 「2.발주서(수동-업로드)」.xlsx"


def cell(value):
    return text(value) if value is not None else ""


def number(value):
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def read_reference(content):
    """Reference tables, order rows and the ERP lines of the K-rep workbook (formulas read as cached values)."""
    book = load_workbook(BytesIO(content), data_only=True)
    for name in ("4.참조", ORDER_SHEET, "1.파일입력"):
        if name not in book.sheetnames:
            raise BusinessError(f"케이렙업로드_종합 파일에 「{name}」 시트가 없습니다")
    ref = book["4.참조"]
    sales, names, customers = [], [], OrderedDict()
    for r in range(3, ref.max_row + 1):
        raw, code, price = cell(ref.cell(r, 3).value), cell(ref.cell(r, 4).value), number(ref.cell(r, 5).value)
        if raw and code:
            sales.append({"raw": raw, "code": code, "price": price})
        raw, own = cell(ref.cell(r, 13).value), cell(ref.cell(r, 14).value)
        if raw and own:
            names.append({"raw": raw, "name": own})
        company, erp = cell(ref.cell(r, 8).value) or cell(ref.cell(r, 7).value), cell(ref.cell(r, 9).value)
        if company and erp:
            customers.setdefault(company, erp)
    upload = book["1.파일입력"]
    for r in range(1, 8):
        company, erp = cell(upload.cell(r, 14).value), cell(upload.cell(r, 15).value)
        if company and re.fullmatch(r"\d+", erp):
            customers.setdefault(company, erp)
    expected = []
    for r in range(9, upload.max_row + 1):
        values = [upload.cell(r, c).value for c in (5, 13, 16, 17, 19)]  # E 거래처코드, M 품목코드, P 수량, Q 단가, S 공급가액
        if all(v not in (None, "") and not str(v).startswith("#") for v in values):
            expected.append((cell(values[0]), cell(values[1]), number(values[2]), number(values[3]), number(values[4])))
    sheet = book[ORDER_SHEET]
    headers = [sheet.cell(1, c).value for c in range(1, sheet.max_column + 1)]
    orders = []
    for r in range(2, sheet.max_row + 1):
        row = [sheet.cell(r, c).value for c in range(1, len(headers) + 1)]
        if cell(row[7] if len(row) > 7 else None):  # H 품명
            orders.append(row)
    return {"sales": sales, "names": names, "customers": customers, "expected": expected, "headers": headers, "orders": orders}


def read_postal(content):
    book = load_workbook(BytesIO(content), data_only=True)
    sheet = book["우체국"] if "우체국" in book.sheetnames else book.active
    rows = []
    for r in range(2, sheet.max_row + 1):
        company, receiver, label, qty = (sheet.cell(r, c).value for c in (2, 4, 8, 9))
        if label:
            rows.append((cell(company), cell(receiver), cell(label), number(qty)))
    return rows


def derive(ref, before=None, after=None):
    """Prices, parcel names and aliases per product code, with the rows that contradict each other."""
    sales = {s["raw"]: s for s in ref["sales"]}
    own = {n["raw"]: n["name"] for n in ref["names"]}
    prices, price_conflicts = {}, {}
    for code in OrderedDict.fromkeys(s["code"] for s in ref["sales"]):
        found = sorted({s["price"] for s in ref["sales"] if s["code"] == code and s["price"] is not None})
        if len(found) == 1:
            prices[code] = found[0]
        elif found:
            price_conflicts[code] = found
    # Parcel name per code: the 자사 상품명 most raw names of that code are printed as.
    pairs = [(sales[raw]["code"], name) for raw, name in own.items() if raw in sales]
    by_code = {}
    for code, name in pairs:
        by_code.setdefault(code, Counter())[name] += 1
    parcel_names, name_conflicts = {}, {}
    for code, counts in by_code.items():
        best = max(counts.values())
        parcel_names[code] = next(n for n, c in counts.items() if c == best)
        if len(counts) > 1:
            name_conflicts[code] = sorted(counts)
    by_name = {}
    for code, name in pairs:
        by_name.setdefault(name, Counter())[code] += 1
    aliases, alias_conflicts = [], []
    for s in ref["sales"]:
        name = own.get(s["raw"])
        if name and by_name.get(name):
            usual = by_name[name].most_common(1)[0][0]
            # The label this row prints must be the code's usual label (spacing aside), and the label must
            # usually mean this code. Otherwise ERP and parcel would disagree: leave it to the mapping queue.
            if usual != s["code"] or key(name) != key(parcel_names.get(s["code"], name)):
                alias_conflicts.append({"raw": s["raw"], "code": s["code"], "parcel_name": name,
                                        "code_name": parcel_names.get(s["code"], "")})
                continue
        aliases.append(s)
    # Packed alone: a quantity above 1 in 4번 that 5번 turns into that many labels of quantity 1.
    alone = set()
    if before and after:
        by_label = {}
        for raw, name in own.items():
            if raw in sales:
                by_label.setdefault(name, sales[raw]["code"])
        split = Counter((c, r, label) for c, r, label, q in after if q == 1)
        for company, receiver, label, qty in before:
            if qty and qty > 1 and split[(company, receiver, label)] == qty and label in by_label:
                alone.add(by_label[label])
    return {
        "prices": prices,
        "price_conflicts": price_conflicts,
        "parcel_names": parcel_names,
        "name_conflicts": name_conflicts,
        "aliases": aliases,
        "alias_conflicts": alias_conflicts,
        "ship_alone": alone,
    }


def order_file(ref):
    """The 발주서 rows as their own workbook, with the 단가 the K-rep sheet looks up (Q열) added at the end."""
    sales = {s["raw"]: s for s in ref["sales"]}
    book = Workbook()
    sheet = book.active
    sheet.title = ORDER_SHEET
    sheet.append([*(h for h in ref["headers"]), "단가"])
    for row in ref["orders"]:
        price = (sales.get(cell(row[7])) or {}).get("price")
        values = [v.date() if isinstance(v, datetime) else v for v in row]
        sheet.append([*values, int(price) if price is not None and price == int(price) else price])
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def won(value):
    return f"{int(value):,}원"


def apply(db, files, admin):
    """files: {'2': bytes, '4': bytes, '5': bytes}. Returns report lines (no recipient details)."""
    ref = read_reference(files["2"])
    before = read_postal(files["4"]) if files.get("4") else None
    after = read_postal(files["5"]) if files.get("5") else None
    plan = derive(ref, before, after)
    report = []

    # 1. 거래처: ERP 거래처코드
    created, updated, kept = [], [], []
    names = list(OrderedDict.fromkeys([*ref["customers"], *(cell(r[1]) for r in ref["orders"])]))
    for name in names:
        erp = ref["customers"].get(name)
        rows = db.q("SELECT * FROM customer WHERE name=%s ORDER BY customer_code", (name,))
        if len(rows) > 1:
            kept.append(f"{name}(같은 이름 {len(rows)}개)")
            continue
        if not rows:
            code = "SRC-" + source_data.fingerprint([name])[:12]  # same code a source import would give
            invoke(db, "POST", "/customers", {"customer_code": code, "name": name, "erp_customer_code": erp,
                                              "approval_required": True}, user=admin)
            created.append(f"{name}({erp or 'ERP 코드 없음'})")
        elif erp and not rows[0]["erp_customer_code"]:
            invoke(db, "PUT", f"/customers/{rows[0]['customer_code']}", {"erp_customer_code": erp}, user=admin)
            updated.append(f"{name}={erp}")
        elif erp and rows[0]["erp_customer_code"] != erp:
            kept.append(f"{name}(기존 {rows[0]['erp_customer_code']}, 파일 {erp})")
    report.append(f"[거래처] 새로 등록 {len(created)}곳: {', '.join(created) or '-'}")
    report.append(f"- ERP 거래처코드 입력 {len(updated)}곳: {', '.join(updated) or '-'}")
    if kept:
        report.append(f"- 바꾸지 않음: {', '.join(kept)}")
    shared = Counter(ref["customers"].values())
    for erp, n in shared.items():
        if n > 1:
            report.append(f"- 확인 필요: ERP 거래처코드 {erp}를 {', '.join(c for c, e in ref['customers'].items() if e == erp)}가 함께 씀")

    # 2. 제품: 단가(「4.참조」 E), 택배 품명(N), 단독 포장(4번→5번)
    missing, price_set, name_set, alone_set = [], 0, 0, []
    for code in OrderedDict.fromkeys([*plan["prices"], *plan["parcel_names"], *plan["ship_alone"]]):
        product = db.one("SELECT * FROM product WHERE product_code=%s", (code,))
        if not product:
            missing.append(code)
            continue
        change = {}
        if code in plan["prices"] and product["default_price"] != plan["prices"][code]:
            change["default_price"] = str(plan["prices"][code])
            price_set += 1
        if code in plan["parcel_names"] and product["parcel_name"] != plan["parcel_names"][code]:
            change["parcel_name"] = plan["parcel_names"][code]
            name_set += 1
        if code in plan["ship_alone"] and not product["ship_alone"]:
            change["ship_alone"] = True
            alone_set.append(f"{code} {plan['parcel_names'].get(code, product['name'])}")
        if change:
            invoke(db, "PUT", f"/products/{code}", change, user=admin)
    report.append(f"[제품] 기본 단가 {price_set}개를 「4.참조」 단가로, 택배 품명 {name_set}개 입력, 단독 포장 {len(alone_set)}개: "
                  + (", ".join(alone_set) or "-"))
    if missing:
        report.append(f"- 제품 마스터에 없는 품목코드(건너뜀): {', '.join(missing)}")
    for code, found in plan["price_conflicts"].items():
        report.append(f"- 확인 필요: {code} 단가가 행마다 다름({', '.join(won(p) for p in found)}). 기본 단가는 바꾸지 않고 주문 줄에 행 단가를 씀")
    for code, found in plan["name_conflicts"].items():
        report.append(f"- 확인 필요: {code}의 자사 상품명이 여러 개({' / '.join(found)}). 가장 많이 쓰인 '{plan['parcel_names'][code]}'로 둠")

    # 3. 제품 별칭: 「4.참조」 거래처 상품명 → 품목코드, 위 거래처 모두에 등록
    customer_codes = [
        r["customer_code"] for r in db.q("SELECT customer_code FROM customer WHERE name = ANY(%s) ORDER BY customer_code", (names,))
    ]
    added = 0
    known = {p["product_code"] for p in db.q("SELECT product_code FROM product")}
    for customer in customer_codes:
        for s in plan["aliases"]:
            if s["code"] in known and not db.one(
                "SELECT 1 FROM product_alias WHERE customer_code=%s AND raw_name=%s", (customer, s["raw"])
            ):
                invoke(db, "POST", "/product-aliases",
                       {"customer_code": customer, "raw_name": s["raw"], "product_code": s["code"]}, user=admin)
                added += 1
    report.append(f"[제품 별칭] 거래처 {len(customer_codes)}곳 × 「4.참조」 {len(plan['aliases'])}행 중 새로 등록 {added}건")
    for c in plan["alias_conflicts"]:
        report.append(f"- 확인 필요(별칭 등록 안 함, 수주 시 매핑 대기): '{c['raw']}' → 품목코드 {c['code']}"
                      f"({c['code_name']})인데 택배 품명은 '{c['parcel_name']}'")

    # 4. 발주서 → 수주 (원본 자료 가져오기와 같은 규칙, 같은 파일은 한 번만)
    old = db.one("SELECT id FROM source_file WHERE filename=%s ORDER BY id LIMIT 1", (SOURCE_NAME,))
    if old:
        file_id = old["id"]
        report.append(f"[수주] 「2.발주서」는 이미 가져옴(원본 자료 #{file_id}). 다시 등록하지 않음")
    else:
        file_id = source_data.ingest(db, order_file(ref), SOURCE_NAME)["id"]
    records = db.q("SELECT status, issue, order_no FROM source_record WHERE file_id=%s ORDER BY id", (file_id,))
    numbers = list(OrderedDict.fromkeys(r["order_no"] for r in records if r["order_no"]))
    report.append(f"[수주] 「2.발주서」 {len(ref['orders'])}행 → 수주 {len(numbers)}건"
                  + "".join(f"; 검토 필요: {r['issue']}" for r in records if not r["order_no"]))

    # 5. 확정 → 출고지시 (3번: ERP 등록 → 출고지시서 출력)
    confirmed, held = 0, []
    for no in numbers:
        if db.one("SELECT status FROM order_hdr WHERE order_no=%s", (no,))["status"] == "RECEIVED":
            try:
                invoke(db, "POST", f"/orders/{no}/confirm", user=admin)
                confirmed += 1
            except BusinessError as exc:
                held.append(f"{no}: {exc}")
    dates = sorted({str(r["ship_due_date"]) for r in db.q("SELECT ship_due_date FROM order_hdr WHERE order_no = ANY(%s)", (numbers,))})
    ship_orders = []
    for day in dates:
        try:
            ship_orders += invoke(db, "POST", "/ship-orders/generate", {"ship_date": day}, user=admin)["shipOrders"]
        except BusinessError as exc:
            held.append(f"{day} 출고지시: {exc}")
    report.append(f"[출고] 확정 {confirmed}건, 출고지시 {len(ship_orders)}건 생성({', '.join(dates)})"
                  + "".join(f"; 보류: {h}" for h in held))

    # 6. 대조: 우체국 양식(5번)과 ERP 판매입력(「1.파일입력」)
    ours = set(numbers)
    labels = [r for d in dates for r in parcels.build(db, d) if set(r["order_nos"]) <= ours]
    if after is not None:
        mine = Counter((key(r["customer_name"]), key(r["receiver_name"]), key(r["label"]), Decimal(r["quantity"])) for r in labels)
        theirs = Counter((key(c), key(n), key(label), q) for c, n, label, q in after)
        same = mine == theirs
        report.append(f"[대조] 우체국 송장출력: MES {len(labels)}행 / 5번 {len(after)}행 — "
                      + ("업체·수취인·품명·수량 모두 일치" if same else "다름"))
        if not same:
            report += [f"- MES에만: {k[2]} ×{k[3]} ({n}행)" for k, n in (mine - theirs).items()]
            report += [f"- 5번에만: {k[2]} ×{k[3]} ({n}행)" for k, n in (theirs - mine).items()]
    lines = db.q(
        """SELECT c.erp_customer_code, p.erp_item_code, d.quantity, COALESCE(d.unit_price, p.default_price) AS price
           FROM order_dtl d JOIN order_hdr o USING(order_no) JOIN customer c USING(customer_code)
           JOIN product p ON p.product_code=d.product_code WHERE d.order_no = ANY(%s)""",
        (numbers,),
    )
    mine = Counter((l["erp_customer_code"] or "", l["erp_item_code"] or "", l["quantity"].normalize(), l["price"].normalize(),
                    (l["quantity"] * l["price"]).normalize()) for l in lines if l["price"] is not None)
    theirs = Counter(tuple(v.normalize() if isinstance(v, Decimal) else v for v in e) for e in ref["expected"])
    total = sum(e[4] for e in ref["expected"])
    report.append(f"[대조] ERP 판매입력: MES 수주 {sum(mine.values())}줄 / 「1.파일입력」 {len(ref['expected'])}줄({won(total)}) — "
                  + ("거래처코드·품목코드·수량·단가·공급가액 모두 일치" if mine == theirs else "다름"))
    if mine != theirs:
        report += [f"- MES에만: {k}" for k in (mine - theirs)]
        report += [f"- 「1.파일입력」에만: {k}" for k in (theirs - mine)]
    report.append("[다음 단계] 출고 관리에서 출고일로 조회해 우체국 송장출력 양식을 받고, 운송장번호를 채워 다시 올리면 송장이 연결됨. "
                  "실출고 등록 → 거래명세서 발행 → 일 마감 ERP 파일 생성 뒤 ERP 판매입력 Excel을 받음")
    return report

